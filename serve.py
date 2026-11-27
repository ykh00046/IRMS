"""IRMS 단일 창 실행 + 자동 업데이트 감시자.

한 콘솔에서 uvicorn 서버를 띄우고(서버 로그가 이 창에 그대로 출력됨), 주기적으로
origin/main 을 확인해 새 커밋이 있으면 DB 백업 → git pull → pip install → 서버
재시작한다. 창 하나로 서버 실행 + 자동 업데이트를 모두 처리한다.

실행:  .venv\\Scripts\\python.exe serve.py   (보통 run_auto.bat 이 대신 실행)
설정(환경변수): 프로젝트 루트 .env 를 먼저 로드한다(src/config.py 와 동일 우선순위 —
실제 환경변수가 .env 보다 우선). 따라서 IRMS_DATA_DIR·IRMS_PORT·IRMS_BACKUP_* 를 .env
로만 지정해도 serve.py(부모)와 서버(자식)가 같은 값을 본다.
    IRMS_PORT              서버 포트 (기본 9000)
    IRMS_AUTO_INTERVAL     업데이트 확인 주기(초, 기본 600 = 10분)
    IRMS_AUTO_UPDATE       0 이면 업데이트 감시 없이 서버만 실행
    IRMS_BACKUP_KEEP_DAYS  백업 보존 일수 (기본 30 — 오래된 백업 자동 삭제, 최근 5개는 항상 보존)
    IRMS_BACKUP_MIRROR     백업 2차 사본 폴더 (예: D:\\irms-backup — 미설정 시 로컬 backups/ 만)

자동 업데이트 상태는 <IRMS_DATA_DIR>/update-status.json 에 기록된다({ok,last_error,at}) —
콘솔을 못 봐도 마지막 업데이트 성패를 파일로 확인할 수 있다. git pull 이 로컬 변경으로
막히면 stash 로 안전 보관 후 재시도하고, 그래도 실패하면 매 주기 CRITICAL 경고를 낸다.

백업: 업데이트 반영 직전 + 매일 1회(감시 루프) 자동 백업. SQLite 온라인 백업
API 사용(서버 가동 중에도 일관된 사본). 복구: 서버 중지 → backups/ 의 원하는
irms_*.db 를 data/irms.db 로 복사 → 서버 시작.

참고: serve.py 자체가 업데이트되면 재시작 후 반영된다(무한 로딩 방지를 위해
실행 중에는 옛 serve.py 로 계속 감시). 서버(src/*) 변경은 매 재시작마다 반영.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load_env() -> None:
    """프로젝트 루트 .env 를 로드 — src/config.py 와 동일 우선순위.

    python-dotenv 의 기본 override=False 라 **이미 설정된 os.environ 값(실제 환경변수)이
    .env 보다 우선**한다(config.py:5~8 과 동일 규칙). 이걸로 IRMS_DATA_DIR·IRMS_PORT·
    IRMS_BACKUP_* 를 .env 로만 줘도 serve.py(부모)가 서버 자식과 같은 값을 읽어,
    "백업 대상 DB 경로/포트가 실제 서버와 어긋나는" 정합성 사고를 막는다.

    아직 의존성 설치 전(부트스트랩 직전)이라 python-dotenv 가 없으면 조용히 건너뛴다
    (그 경우 os.environ 만 사용 — 종전 동작과 동일).
    """
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(ROOT / ".env")


load_env()

BACKUPS_DIR = ROOT / "backups"
PORT = os.environ.get("IRMS_PORT", "9000")
INTERVAL = max(30, int(os.environ.get("IRMS_AUTO_INTERVAL", "600")))
AUTO = os.environ.get("IRMS_AUTO_UPDATE", "1") != "0"
BACKUP_KEEP_DAYS = max(1, int(os.environ.get("IRMS_BACKUP_KEEP_DAYS", "30")))
BACKUP_KEEP_MIN = 5  # 보존일수와 무관하게 항상 남길 최근 백업 수
BACKUP_MIRROR = os.environ.get("IRMS_BACKUP_MIRROR", "").strip()
PIP_TIMEOUT = max(60, int(os.environ.get("IRMS_PIP_TIMEOUT", "900")))  # 의존성 설치 상한(초)
# 오늘 휴무 카톡 공지 시(時)대 — src/config.py 의 같은 변수와 같은 값을 읽는다.
LEAVE_NOTICE_HOUR = int(os.environ.get("IRMS_LEAVE_NOTICE_HOUR", "8"))

_VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
PYTHON = str(_VENV_PY) if _VENV_PY.exists() else sys.executable


def _requirements_file() -> str:
    """운영은 검증된 고정 버전(requirements-lock.txt) 우선 — 무통제 업그레이드 방지.

    lock 갱신은 개발 PC에서: pip install -r requirements.txt 로 올린 뒤 전체
    테스트/smoke 통과 확인 → pip freeze > requirements-lock.txt 커밋.
    """
    lock = ROOT / "requirements-lock.txt"
    return "requirements-lock.txt" if lock.exists() else "requirements.txt"


# 출력이 파일/파이프로 리다이렉트되면 콘솔 코드페이지(cp949)로 떨어져
# 특수문자(—, · 등)에서 UnicodeEncodeError 로 죽을 수 있다 — UTF-8 로 고정.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def log(message: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {message}", flush=True)


def set_console_title(text: str) -> None:
    """콘솔 창 제목 — .bat 의 title 명령 대신 여기서 설정한다.

    cmd 는 .bat 파일 바이트를 OEM 코드페이지(cp949)로 읽으므로 UTF-8 로 저장된
    한글 title/echo 가 깨진다. 파이썬은 SetConsoleTitleW·WriteConsoleW 로 유니코드를
    콘솔 API 에 직접 넘겨 코드페이지와 무관하게 정상 표시된다(실측 확인).
    """
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.kernel32.SetConsoleTitleW(text)
    except Exception as exc:  # noqa: BLE001 — 제목은 부가 기능, 실패해도 서버는 뜬다
        log(f"콘솔 제목 설정 실패(무시): {exc}")


def _git(*args: str, capture: bool = False, timeout: int = 120) -> subprocess.CompletedProcess:
    """git 실행 — 절대 사람 입력을 기다리지 않게 하고 시간 제한을 둔다.

    자격증명(PAT)이 만료되면 git 이 자격증명 창을 띄우거나 프롬프트를 기다리는데,
    그러면 감시 루프가 그 자리에서 영구 정지한다 — 서버(자식)는 계속 돌아 화면은
    멀쩡하지만 그 순간부터 자동 업데이트도 일일 백업도 다시는 실행되지 않는다.
    GIT_TERMINAL_PROMPT=0 + GCM_INTERACTIVE=never 로 즉시 실패시키고, timeout 으로
    그래도 매달리는 경우를 끊는다.
    """
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        "GIT_ASKPASS": "",
    }
    return subprocess.run(
        ["git", *args], cwd=ROOT, text=True,
        capture_output=capture, env=env, timeout=timeout,
    )


def ensure_runtime() -> str:
    if not _VENV_PY.exists():
        log("가상환경이 없어 생성하고 requirements.txt 를 설치합니다...")
        subprocess.run([sys.executable, "tools/bootstrap_irms.py"], cwd=ROOT, check=True)
    else:
        req = _requirements_file()
        log(f"가상환경 의존성 확인 중... ({req})")
        subprocess.run(
            [str(_VENV_PY), "-m", "pip", "install", "-r", req, "--quiet"],
            cwd=ROOT,
            check=True,
        )
    return str(_VENV_PY)


def has_update() -> bool:
    """origin/main 이 로컬 HEAD 보다 앞서 있으면 True."""
    try:
        _git("fetch", "origin", "main")
        local = _git("rev-parse", "HEAD", capture=True).stdout.strip()
        remote = _git("rev-parse", "origin/main", capture=True).stdout.strip()
        if not (local and remote) or local == remote:
            return False
        # 해시가 다르다고 곧 '받을 것이 있다'는 아니다. 운영 PC 에 로컬 커밋만 있고 원격은
        # 그대로면 git pull 은 아무것도 하지 않는데, 종전 판정(local != remote)은 매 주기
        # 참이 되어 10분마다 DB 백업·pip·재시작을 되풀이했다. 원격 커밋이 이미 로컬 이력에
        # 들어 있으면(종료 코드 0) 업데이트가 아니다. 1 이면 원격에 새 커밋이 있다.
        # 그 밖의 코드(판정 자체가 실패)는 종전대로 '다르면 업데이트'로 둔다.
        contained = _git("merge-base", "--is-ancestor", "origin/main", "HEAD", capture=True)
        return contained.returncode != 0
    except subprocess.TimeoutExpired as exc:
        # git 이 응답하지 않음(자격증명 대기 등) — 상태 파일에 남겨 '멈춘 줄 몰랐다'를 막는다.
        log(f"[중요] 업데이트 확인이 시간 초과됐습니다: {exc}")
        write_update_status(False, f"git_fetch_timeout: {exc}")
        return False
    except Exception as exc:  # noqa: BLE001
        # 예전에는 로그 한 줄만 남기고 update-status.json 은 마지막 성공값(ok:true)을
        # 그대로 유지했다 — 자동 업데이트가 며칠째 죽어 있어도 상태 파일은 정상이라고
        # 말했다. 실패를 반드시 파일에 남긴다.
        log(f"[중요] 업데이트 확인 실패: {exc}")
        write_update_status(False, f"git_fetch_failed: {exc}")
        return False


def _data_dir() -> Path:
    """운영 데이터 폴더 — IRMS_DATA_DIR 환경변수를 따른다(상대경로는 ROOT 기준)."""
    raw = os.environ.get("IRMS_DATA_DIR", "").strip()
    return (Path(raw) if Path(raw).is_absolute() else ROOT / raw) if raw else ROOT / "data"


def _db_path() -> Path:
    """운영 DB 경로 — IRMS_DATA_DIR 환경변수를 따른다(상대경로는 ROOT 기준)."""
    return _data_dir() / "irms.db"


# 자동 업데이트 상태 파일(운영자가 콘솔을 못 봐도 마지막 성패를 파일로 점검).
UPDATE_STATUS_FILE = "update-status.json"


def write_update_status(ok: bool, last_error: str | None = None) -> None:
    """자동 업데이트 상태를 <IRMS_DATA_DIR>/update-status.json 에 기록.

    {ok, last_error, at} — 콘솔 로그를 놓쳐도 자동 업데이트가 살아있는지/멈췄는지
    파일 하나로 확인할 수 있다. 기록 실패는 부가 기능이므로 무시(운영 중단 없음).
    """
    payload = {
        "ok": bool(ok),
        "last_error": last_error,
        "at": datetime.now().isoformat(timespec="seconds"),
    }
    try:
        target = _data_dir()
        target.mkdir(parents=True, exist_ok=True)
        (target / UPDATE_STATUS_FILE).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 — 상태 파일 기록 실패는 치명적 아님
        log(f"업데이트 상태 파일 기록 실패(무시): {exc}")


def _loud(lines: list[str]) -> None:
    """여러 줄 경고 블록 — 콘솔에서 눈에 띄게(ASCII 배너 + 각 줄 접두)."""
    bar = "!" * 68
    log(bar)
    for line in lines:
        log(f"!! {line}")
    log(bar)


# backup_db() 결과 코드 — apply_update 의 게이트 판정에 쓴다.
BACKUP_OK = "ok"
BACKUP_CORRUPT = "corrupt"
BACKUP_FAILED = "failed"
BACKUP_SKIPPED_MISSING = "skipped_missing"


def backup_db() -> str:
    """SQLite 온라인 백업 — 서버 가동 중에도 트랜잭션 일관된 사본을 만든다.

    반환값(apply_update 게이트용):
      BACKUP_OK              생성·검증 통과(미러/보존 처리 완료)
      BACKUP_CORRUPT         생성됐으나 검증 실패 → .corrupt 격리
      BACKUP_FAILED          온라인·복사 폴백 모두 실패(사본 없음)
      BACKUP_SKIPPED_MISSING DB 파일이 없어 백업 대상 없음(경로 오설정 가능)
    """
    db = _db_path()
    if not db.exists():
        # 조용히 return 하지 않는다 — IRMS_DATA_DIR 오설정 시 "매일 백업하는 줄 알았는데
        # 한 건도 없던" 무음 사고를 막기 위해 경고로 남긴다.
        log(f"[경고] 백업 대상 DB 가 없습니다: {db} — IRMS_DATA_DIR 설정을 확인하세요(오설정이면 백업이 계속 스킵됨).")
        return BACKUP_SKIPPED_MISSING
    BACKUPS_DIR.mkdir(exist_ok=True)
    dest = BACKUPS_DIR / f"irms_{datetime.now():%Y%m%d_%H%M%S}.db"
    try:
        src = sqlite3.connect(str(db))
        dst = sqlite3.connect(str(dest))
        try:
            with dst:
                src.backup(dst)
        finally:
            src.close()
            dst.close()
        log(f"DB 백업: {dest.name}")
    except Exception as exc:  # noqa: BLE001
        # 온라인 백업 실패 시 단순 복사 폴백(없는 것보단 낫다).
        # ⚠ 운영 DB 는 WAL 모드라 마지막 체크포인트 이후 커밋은 -wal 에만 있다. 그냥
        # 복사하면 그 사본은 '무결하지만 최근 데이터가 빠진' 파일이 되고, 검증(무결성 검사)은
        # 통과해 정상 백업처럼 보관된다. 복사 전에 체크포인트를 시도해 본체로 밀어 넣는다.
        try:
            try:
                ck = sqlite3.connect(str(db))
                try:
                    ck.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                finally:
                    ck.close()
            except Exception as exc_ck:  # noqa: BLE001
                log(f"[경고] 체크포인트 실패 — 복사본에 최근 기록이 빠질 수 있습니다: {exc_ck}")
            shutil.copy2(db, dest)
            log(f"DB 백업(복사 폴백): {dest.name} — 온라인 백업 실패: {exc}")
        except Exception as exc2:  # noqa: BLE001
            log(f"DB 백업 실패(계속 진행): {exc2}")
            # 실패 잔해를 남기지 않는다 — sqlite3.connect(dest) 가 이미 빈 파일을 만들었을 수
            # 있고, 그게 정상 파일명으로 남으면 나중에 '가장 최근 백업'으로 집힌다.
            try:
                dest.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
            return BACKUP_FAILED
    # 생성 직후 검증 — 통과 시 미러·정상 prune 대상, 실패 시 .corrupt 로 격리.
    result = BACKUP_OK
    if _verify_backup(dest):
        _mirror_backup(dest)
    else:
        result = BACKUP_CORRUPT
        corrupt = dest.with_name(dest.name + ".corrupt")
        try:
            dest.rename(corrupt)
        except Exception as exc:  # noqa: BLE001
            log(f"손상 백업 격리 실패({dest.name}): {exc}")
        log(f"[경고] 백업 검증 실패 — 오늘 백업을 신뢰하지 마세요: {corrupt.name}")
    prune_backups()
    return result


# 검증 대상 핵심 테이블 — 하나라도 없으면 불완전 사본으로 판정 (전부 schema/migrations 확인 완료)
_VERIFY_TABLES = ("recipes", "recipe_items", "blend_records", "blend_details", "workers", "audit_logs")


def _verify_backup(dest: Path) -> bool:
    """백업 사본 무결성 검증 — 읽기 전용(mode=ro)으로 열어 원본·사본 모두 무수정.

    판정: PRAGMA integrity_check == 'ok' AND 핵심 테이블 전부 존재·COUNT 조회 가능.
    실패 사본은 호출부(backup_db)가 .corrupt 로 격리한다.
    """
    try:
        conn = sqlite3.connect(f"file:{dest.as_posix()}?mode=ro", uri=True)
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                return False
            counts = {}
            for table in _VERIFY_TABLES:
                row = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if row is None:
                    log(f"백업 검증: 핵심 테이블 누락 — {table}")
                    return False
                counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            log(f"백업 검증 OK: {dest.name} (blend_records={counts['blend_records']}, recipes={counts['recipes']})")
            return True
        finally:
            conn.close()
            # 읽기 전용(mode=ro)으로 열어도 SQLite 가 WAL DB 옆에 -shm/-wal 을 만든다.
            # 그대로 두면 백업 폴더에 매일 짝 파일이 쌓이고(보존 정리는 *.db 만 지운다),
            # 나중에 복구할 때 같은 이름 파일 3개를 보고 무엇을 복사할지 헷갈리게 된다.
            for suffix in ("-wal", "-shm"):
                try:
                    dest.with_name(dest.name + suffix).unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
    except Exception as exc:  # noqa: BLE001
        log(f"백업 검증 중 오류: {exc}")
        return False


def _mirror_backup(dest: Path) -> None:
    """IRMS_BACKUP_MIRROR 가 설정돼 있으면 2차 사본을 복사(실패해도 계속)."""
    if not BACKUP_MIRROR:
        return
    try:
        mirror = Path(BACKUP_MIRROR)
        mirror.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dest, mirror / dest.name)
        log(f"백업 2차 사본: {mirror / dest.name}")
    except Exception as exc:  # noqa: BLE001
        log(f"백업 2차 사본 실패(계속 진행): {exc}")


def prune_backups() -> None:
    """보존일수를 넘긴 백업 삭제 — 단 최근 BACKUP_KEEP_MIN 개는 항상 보존.

    검증 실패로 격리된 `.corrupt` 사본은 원인 분석용으로 최근 2개만 보존한다.
    """
    if not BACKUPS_DIR.exists():
        return
    files = sorted(BACKUPS_DIR.glob("irms_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    cutoff = (datetime.now() - timedelta(days=BACKUP_KEEP_DAYS)).timestamp()
    removed = 0
    for old in files[BACKUP_KEEP_MIN:]:
        if old.stat().st_mtime < cutoff:
            try:
                old.unlink()
                removed += 1
            except Exception as exc:  # noqa: BLE001
                log(f"백업 정리 실패({old.name}): {exc}")
    # 격리 사본은 보존일수와 무관하게 최근 2개만 유지 — 검증 실패 원인 분석용.
    corrupt = sorted(BACKUPS_DIR.glob("irms_*.db.corrupt"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in corrupt[2:]:
        try:
            old.unlink()
            removed += 1
        except Exception as exc:  # noqa: BLE001
            log(f"손상 백업 정리 실패({old.name}): {exc}")
    # 검증이 남긴 짝 파일(-wal/-shm) 정리 — 대응 .db 가 없으면 지운다.
    for stray in list(BACKUPS_DIR.glob("irms_*.db-wal")) + list(BACKUPS_DIR.glob("irms_*.db-shm")):
        base = stray.with_name(stray.name.rsplit("-", 1)[0])
        if not base.exists():
            try:
                stray.unlink()
                removed += 1
            except Exception:  # noqa: BLE001
                pass
    # 2차 사본(미러)도 같은 보존 규칙을 적용한다. 예전에는 복사만 하고 정리하지 않아,
    # 문서 권장대로 미러를 설정할수록 그 드라이브가 조용히 가득 차 결국 복사가 실패했다.
    if BACKUP_MIRROR:
        try:
            mdir = Path(BACKUP_MIRROR)
            if mdir.exists():
                mfiles = sorted(mdir.glob("irms_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
                for old in mfiles[BACKUP_KEEP_MIN:]:
                    if old.stat().st_mtime < cutoff:
                        old.unlink()
                        removed += 1
        except Exception as exc:  # noqa: BLE001
            log(f"백업 2차 사본 정리 실패(계속 진행): {exc}")
    if removed:
        log(f"백업 정리: {removed}개 삭제 (보존 {BACKUP_KEEP_DAYS}일, 최소 {BACKUP_KEEP_MIN}개 유지)")


def free_port() -> None:
    """PORT 를 점유한 프로세스를 정리 — 비정상 종료 잔존 서버로 인한 크래시 루프 방지."""
    try:
        out = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                f"Get-NetTCPConnection -LocalPort {PORT} -State Listen -ErrorAction SilentlyContinue "
                "| Select-Object -ExpandProperty OwningProcess -Unique",
            ],
            capture_output=True, text=True, timeout=20,
        ).stdout.split()
        me = os.getpid()
        for pid in out:
            if pid.isdigit() and int(pid) not in (me, 0):
                subprocess.run(["taskkill", "/PID", pid, "/F"], capture_output=True)
                log(f"포트 {PORT} 점유 프로세스 종료: PID {pid}")
    except Exception as exc:  # noqa: BLE001
        log(f"포트 정리 실패(계속 진행): {exc}")


def _git_output(cp: subprocess.CompletedProcess) -> str:
    """CompletedProcess 의 stdout+stderr 를 합쳐 정리(로그용)."""
    return ((cp.stdout or "") + (cp.stderr or "")).strip()


def _is_local_changes_failure(output: str) -> bool:
    """git pull 실패가 '로컬(추적/미추적) 파일 변경'으로 인한 것인지 판정.

    이 경우에 한해 stash 로 안전 보관 후 재시도한다(다른 사유 — 충돌·네트워크·
    자격증명 — 는 자동 복구 대상 아님).
    """
    markers = (
        "your local changes to the following files would be overwritten",
        "please commit your changes or stash them",
        "commit your changes or stash",
        "would be overwritten by merge",
        "would be overwritten by checkout",
        "the following untracked working tree files would be overwritten",
    )
    low = output.lower()
    return any(m in low for m in markers)


def _recover_and_retry_pull(failed: subprocess.CompletedProcess) -> bool:
    """git pull 실패 복구 — 로컬 변경이 원인이면 stash 후 1회 재시도.

    반환: 복구(재시도 pull 성공) 시 True, 아니면 False.
    - 로컬 변경이 원인이 아니면(네트워크·충돌 등) 복구하지 않고 CRITICAL.
    - stash 는 재시도 성공 여부와 무관하게 **절대 drop 하지 않는다**(운영자 데이터 보존).
    - 실패가 지속되면 apply_update 가 매 주기 다시 호출되므로 CRITICAL 이 매 주기 반복된다.
    """
    output = _git_output(failed)
    _loud([
        "git pull 실패 — 자동 업데이트가 진행되지 못했습니다.",
        "git 출력:",
        *(output.splitlines() or ["(출력 없음)"]),
    ])
    if not _is_local_changes_failure(output):
        _loud([
            "[CRITICAL] 자동 업데이트가 멈춰 있습니다.",
            "로컬 변경이 원인이 아니라 자동 복구 대상이 아닙니다(네트워크·자격증명·충돌 확인 필요).",
            "옛 버전으로 계속 서비스합니다.",
        ])
        write_update_status(False, f"git_pull_failed: {output[:500]}")
        return False

    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    stash_name = f"serve-auto-{stamp}"
    log(f"로컬 변경이 pull 을 막고 있습니다 → 안전 보관(stash) 후 재시도: {stash_name}")
    stash = _git("stash", "push", "--include-untracked", "-m", stash_name, capture=True)
    if stash.returncode != 0:
        _loud([
            "[CRITICAL] 자동 업데이트가 멈춰 있습니다.",
            f"stash 실패로 자동 복구 불가: {_git_output(stash)[:300]}",
            "운영자가 직접 작업트리를 정리해야 합니다. 옛 버전으로 계속 서비스합니다.",
        ])
        write_update_status(False, "git_stash_failed")
        return False

    retry = _git("pull", "origin", "main", capture=True)
    if retry.returncode == 0:
        # 성공 — stash 는 남겨둔다(drop 금지). 운영자가 나중에 apply 로 복원할 수 있게.
        log(f"stash 후 pull 성공 — 보관한 로컬 변경은 stash '{stash_name}' 로 남겨둡니다(자동 삭제 안 함).")
        log("확인: git stash list   /   복원: git stash apply stash@{0}")
        write_update_status(True, f"recovered_via_stash: {stash_name}")
        return True

    _loud([
        "[CRITICAL] 자동 업데이트가 멈춰 있습니다.",
        "로컬 변경을 stash 로 치웠는데도 pull 이 실패했습니다(충돌·네트워크 가능).",
        f"보관된 변경: stash '{stash_name}' (git stash list 로 확인, 자동 삭제 안 함).",
        f"git 출력: {_git_output(retry)[:300]}",
        "옛 버전으로 계속 서비스합니다.",
    ])
    write_update_status(False, f"git_pull_failed_after_stash: {stash_name}")
    return False


def apply_update() -> bool:
    """DB 백업 → git pull → pip install. 전부 성공하면 True.

    실패 시 False 를 돌려주고 호출부가 재시작을 건너뛴다(기존 서버는 메모리의
    옛 코드로 계속 동작하므로 무중단). 다음 주기에 자동 재시도된다.

    - 백업 게이트: 신뢰할 백업을 못 만들었으면(BACKUP_FAILED/BACKUP_CORRUPT) 갱신을
      **보류**한다("그날 신뢰할 백업 없이 코드만 갱신"되는 위험 차단).
    - git pull 이 로컬 변경으로 막히면 _recover_and_retry_pull 로 stash 후 재시도.
    """
    log("새 업데이트 발견 → 반영 중 (DB 백업 → git pull → pip install)...")
    backup = backup_db()
    if backup in (BACKUP_FAILED, BACKUP_CORRUPT):
        reason = "백업 생성 실패" if backup == BACKUP_FAILED else "백업 검증 실패(.corrupt 격리)"
        _loud([
            "자동 업데이트 보류 — 신뢰할 백업을 만들지 못했습니다.",
            f"사유: {reason}. 코드 갱신 없이 기존(옛) 서버로 계속 운영합니다.",
            "backups\\ 폴더와 IRMS_DATA_DIR 을 점검해 원인을 제거하세요.",
        ])
        write_update_status(False, f"backup_{backup}")
        return False
    # BACKUP_OK 또는 BACKUP_SKIPPED_MISSING(경고는 backup_db 가 이미 출력) → 진행

    # git·pip 는 네트워크를 타므로 매달릴 수 있다. 여기서 새는 예외는 감시 루프를
    # 빠져나가 finally 에서 서버까지 같이 내린다 — 업데이트 실패가 서비스 중단이
    # 되어선 안 되므로, 실패는 전부 '이번 주기 보류'로 흡수한다.
    try:
        pull = _git("pull", "origin", "main", capture=True)
    except subprocess.TimeoutExpired as exc:
        log(f"git pull 시간 초과 — 이번 주기는 보류합니다: {exc}")
        write_update_status(False, f"git_pull_timeout: {exc}")
        return False
    except Exception as exc:  # noqa: BLE001
        log(f"git pull 실패 — 이번 주기는 보류합니다: {exc}")
        write_update_status(False, f"git_pull_error: {exc}")
        return False

    try:
        if pull.returncode != 0 and not _recover_and_retry_pull(pull):
            return False
    except Exception as exc:  # noqa: BLE001
        log(f"git 복구 시도 실패 — 이번 주기는 보류합니다: {exc}")
        write_update_status(False, f"git_recover_error: {exc}")
        return False

    # pip 에도 시간 제한 — 없으면 인덱스가 응답하지 않을 때 감시 루프가 그 자리에서
    # 영구 정지한다(서버는 계속 돌아 화면은 멀쩡한데 백업·업데이트만 영영 멈춘다).
    try:
        pip = subprocess.run(
            [PYTHON, "-m", "pip", "install", "-r", _requirements_file(), "--quiet"],
            cwd=ROOT,
            timeout=PIP_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        log(f"pip install 시간 초과({PIP_TIMEOUT}초) — 서버 재시작을 건너뜁니다.")
        write_update_status(False, "pip_install_timeout")
        return False
    except Exception as exc:  # noqa: BLE001
        log(f"pip install 실행 실패 — 서버 재시작을 건너뜁니다: {exc}")
        write_update_status(False, f"pip_install_error: {exc}")
        return False
    if pip.returncode != 0:
        log("pip install 실패 — 서버 재시작을 건너뜁니다(다음 주기에 재시도).")
        write_update_status(False, "pip_install_failed")
        return False
    log("업데이트 반영 완료.")
    write_update_status(True, None)
    return True


def start_server() -> subprocess.Popen:
    log(f"서버 시작 (http://0.0.0.0:{PORT}) — 아래는 서버 로그입니다.")
    # stdout/stderr 를 상속 → uvicorn 로그가 이 콘솔에 그대로 출력(창 1개).
    return subprocess.Popen(
        [PYTHON, "-m", "uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", str(PORT)],
        cwd=ROOT,
    )


def wait_until_healthy(proc: subprocess.Popen, timeout: int = 40) -> bool:
    """새로 띄운 서버가 실제로 응답하는지 확인한다.

    예전에는 업데이트 후 그냥 재시작하고 끝이었다. 부팅을 깨뜨리는 커밋이 올라오면
    새 서버가 즉시 죽는데, 그 사실을 다음 감시 주기(기본 10분) 전까지 아무도 몰랐고
    update-status.json 은 pull·pip 이 성공했으므로 ok:true 라고 말했다. 현장은
    '사이트가 안 열려요'만 보이고 비개발자 운영자가 할 수 있는 일이 없었다.
    """
    import urllib.error
    import urllib.request

    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{PORT}/health"
    while time.time() < deadline:
        if proc.poll() is not None:      # 자식이 이미 죽었으면 더 기다릴 것 없음
            return False
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(2)
    return False


def stop_server(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def _ensure_runtime_self_healing() -> str:
    """의존성 설치 — 실패하면 원격 최신을 당겨(pull) 한 번 더 시도한다.

    lock 파일에 잘못된 핀(예: 이 파이썬에서 설치 불가한 버전)이 커밋되면
    ensure_runtime() 이 죽어 서버가 아예 뜨지 못하고, git pull 단계까지
    도달하지 못해 **원격에 수정본이 올라와도 자동 복구되지 않는다**
    (2026-07-14 numpy==2.5.0 / Python 3.11 로 운영 중단). 그래서 설치 실패 시
    먼저 최신 코드를 당겨보고 재시도한다.
    """
    try:
        return ensure_runtime()
    except subprocess.CalledProcessError:
        log("의존성 설치 실패 — 원격 최신을 받아 재시도합니다 (수정본이 올라왔을 수 있음).")
        if _git("pull", "origin", "main").returncode != 0:
            log("git pull 도 실패했습니다. 네트워크·자격증명 또는 requirements-lock.txt 를 확인하세요.")
            raise
        return ensure_runtime()  # 재시도도 실패하면 그대로 예외(기동 중단 — fail-loud)


def warn_if_not_production() -> None:
    """운영 기동인데 IRMS_ENV 가 production 이 아니면 눈에 띄는 경고(동작 변경 없음).

    누락/오설정 시 개발 모드로 조용히 떨어져 HSTS·Secure 쿠키·strict SameSite 가 꺼지고
    세션 시크릿이 랜덤, 데모 시드가 기본 ON 이 되는 위험을 콘솔에서 인지시키기 위함.
    """
    env = os.environ.get("IRMS_ENV", "").strip().lower()
    if env == "production":
        return
    _loud([
        "개발 모드로 기동 중 — 운영 보안 기능이 꺼져 있습니다.",
        f"IRMS_ENV = {env or '(미설정)'} (production 아님).",
        "HSTS·Secure 쿠키·strict SameSite 비활성 · 세션 시크릿 랜덤 · 데모 시드 기본 ON.",
        "운영 PC 라면 .env 의 IRMS_ENV=production 이 실제로 들어갔는지 확인하세요.",
    ])


def warn_if_no_backup_mirror() -> None:
    """백업 2차 사본이 없으면 경고 — 백업은 잘 만들면서 한 디스크에만 두는 상태 방지.

    백업 생성·검증·보존은 잘 갖춰져 있는데 기본 저장 위치가 저장소 폴더라, 미러를
    지정하지 않으면 원본 DB 와 백업이 같은 디스크에 나란히 있게 된다. 그 디스크가
    죽으면 둘 다 사라진다 — 전환 후엔 그게 전 생산기록 소실이다.
    """
    if BACKUP_MIRROR:
        return
    _loud([
        "백업 2차 사본(IRMS_BACKUP_MIRROR)이 지정되지 않았습니다.",
        f"백업이 {BACKUPS_DIR} 한 곳에만 쌓입니다 — DB 와 같은 디스크일 가능성이 큽니다.",
        "이 디스크가 고장 나면 원본과 백업을 함께 잃습니다.",
        "조치: .env 에 IRMS_BACKUP_MIRROR 을 사내 NAS/파일서버 경로로 지정하세요.",
    ])


class _Watch:
    """감시 루프의 가변 상태 — 한 주기(_watch_once)가 갱신한다."""

    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc = proc
        self.last_daily_backup: date | None = None
        self.last_leave_notice: date | None = None
        self.consecutive_restarts = 0


def _restart_after_death(w: _Watch) -> None:
    """서버 프로세스가 죽어 있을 때 재기동하고 결과를 표면화한다."""
    w.consecutive_restarts += 1
    log(f"서버가 종료되어 다시 시작합니다. (연속 {w.consecutive_restarts}회)")
    free_port()
    w.proc = start_server()
    if wait_until_healthy(w.proc):
        w.consecutive_restarts = 0
        return
    if w.consecutive_restarts >= 3:
        # 계속 죽는데 조용하면 아무도 모른다 — 콘솔과 상태 파일 양쪽에 남긴다.
        _loud([
            f"서버가 {w.consecutive_restarts}회 연속으로 기동하지 못했습니다.",
            "코드나 DB에 문제가 있을 수 있습니다. 개발자에게 알려주세요.",
        ])
        write_update_status(False, f"crash_loop:{w.consecutive_restarts}")


def _leave_notice(w: _Watch, today: date) -> None:
    """오늘 휴무 카톡 공지(docs/attendance-approvals.md §7) — 평일 지정 시대, 하루 한 번.

    도구가 종료 코드로 답한다: 0 = 오늘 몫 끝(보냄·쉬는 사람 없음·주말·설정 없음),
    3 = 아직 시각 아님, 그 밖 = 실패(다음 주기에 다시). 끝낸 날짜는 도구가 DB 에도 남겨
    serve.py 가 재시작돼도 두 번 나가지 않는다. 시각 전에는 부르지도 않는다(밤새 헛기동 방지).
    """
    if w.last_leave_notice == today or datetime.now().hour < LEAVE_NOTICE_HOUR:
        return
    try:
        out = subprocess.run(
            [PYTHON, "tools/notify_today_leave.py", "--window"],
            cwd=ROOT, capture_output=True, text=True, timeout=600,
        )
    except Exception as exc:  # noqa: BLE001 — 공지 실패가 감시를 멈추면 안 된다
        log(f"휴무 공지 실패(다음 주기 재시도): {exc}")
        return
    msg = (out.stdout or out.stderr or "").strip().splitlines()
    if msg:
        log(msg[-1])
    if out.returncode == 0:
        w.last_leave_notice = today


def _watch_once(w: _Watch) -> None:
    """감시 한 주기: 생존 확인 → 일일 백업 → 휴무 공지 → 업데이트 반영."""
    if w.proc.poll() is not None:
        _restart_after_death(w)
        return

    today = date.today()
    if w.last_daily_backup != today:
        # 실패하면 날짜를 남기지 않아 다음 주기에 다시 시도한다 — 예전에는 하루 한 번
        # 시도하고 결과를 버려서, 디스크가 찬 날 백업이 없는 채로 하루가 지나갔다.
        if backup_db() not in (BACKUP_FAILED, BACKUP_CORRUPT):
            w.last_daily_backup = today
            # 취소 보존기한 경과분 정리 — 반드시 백업 '성공 후'(삭제분이 백업에 남게).
            try:
                out = subprocess.run(
                    [PYTHON, "tools/purge_canceled_records.py"],
                    cwd=ROOT, capture_output=True, text=True, timeout=120,
                )
                msg = (out.stdout or out.stderr or "").strip().splitlines()
                if msg:
                    log(f"취소 기록 정리: {msg[-1]}")
            except Exception as exc:  # noqa: BLE001 — 정리 실패가 감시를 멈추면 안 된다
                log(f"취소 기록 정리 실패(무시): {exc}")

            # 근태허가원 포털 수집 — 같은 '오늘 한 번' 슬롯. --daily 가 DB 의 마지막
            # 성공 회차를 보고 건너뛰므로, serve.py 가 재시작돼 이 슬롯이 다시 열려도
            # 포털을 두 번 두드리지 않는다. 설정이 없으면 스스로 '설정 안 됨'으로 끝난다.
            try:
                out = subprocess.run(
                    [PYTHON, "tools/collect_attendance_approvals.py", "--daily"],
                    cwd=ROOT, capture_output=True, text=True, timeout=600,
                )
                msg = (out.stdout or out.stderr or "").strip().splitlines()
                if msg:
                    log(msg[-1])
            except Exception as exc:  # noqa: BLE001 — 수집 실패가 감시를 멈추면 안 된다
                log(f"근태허가원 수집 실패(무시): {exc}")

    _leave_notice(w, today)

    if not (AUTO and has_update()):
        return

    # pull/pip 가 전부 성공했을 때만 재시작 — 실패하면 기존 서버가
    # (메모리에 올라간 옛 코드로) 계속 돌아 무중단.
    if not apply_update():
        return
    stop_server(w.proc)
    w.proc = start_server()
    # 새 코드로 실제 기동했는지 확인 — 안 뜨면 상태 파일과 콘솔에 크게 남긴다.
    if wait_until_healthy(w.proc):
        write_update_status(True)
        return
    _loud([
        "[중대] 업데이트 후 서버가 기동하지 않습니다.",
        "방금 올라온 변경이 부팅을 깨뜨렸을 수 있습니다.",
        "조치: 이 창을 닫지 말고 개발자에게 알려주세요.",
    ])
    write_update_status(False, "boot_failed_after_update")


def main() -> None:
    global PYTHON
    set_console_title(f"IRMS 서버 + 자동 업데이트 (포트 {PORT})")
    warn_if_not_production()
    warn_if_no_backup_mirror()
    PYTHON = _ensure_runtime_self_healing()
    log(
        f"IRMS 실행 (자동 업데이트 {'ON' if AUTO else 'OFF'}, "
        f"{INTERVAL}초 주기, 포트 {PORT}, 백업 보존 {BACKUP_KEEP_DAYS}일"
        f"{' + 미러 ' + BACKUP_MIRROR if BACKUP_MIRROR else ''}). 종료: Ctrl+C"
    )
    free_port()  # 비정상 종료로 남은 옛 서버가 포트를 물고 있으면 정리
    w = _Watch(start_server())
    try:
        while True:
            # 예전엔 time.sleep(INTERVAL) 로 통째로 자서 서버가 죽어도 최대 10분을
            # 방치했다. 자식이 끝나면 즉시 깨어난다(정상이면 주기를 채우고 빠져나옴).
            try:
                w.proc.wait(timeout=INTERVAL)
            except subprocess.TimeoutExpired:
                pass

            # 이 안에서 무슨 예외가 나든 감시 루프는 살아 있어야 한다. 예전에는
            # KeyboardInterrupt 만 잡아서, git·pip·디스크에서 예외 하나가 새면
            # finally 의 stop_server 로 흘러가 **감시자가 서버까지 끄고 종료**했다.
            # 배합 기록이 유일한 생산기록인 시스템에서 가장 나쁜 결말이다.
            try:
                _watch_once(w)
            except Exception as exc:  # noqa: BLE001
                log(f"[중요] 감시 주기 중 오류 — 무시하고 계속합니다: {exc!r}")
                try:
                    write_update_status(False, f"watch_error: {exc}")
                except Exception:  # noqa: BLE001 — 상태 기록 실패로 루프를 깨진 않는다
                    pass
    except KeyboardInterrupt:
        log("종료 요청 — 서버 정리 중...")
    finally:
        stop_server(w.proc)
        log("종료되었습니다.")


if __name__ == "__main__":
    main()
