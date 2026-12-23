"""serve.py 운영 함수 단위 테스트 — 일일 백업·보존 정리·lock 파일 선택.

Plan: docs/archive/2026-pdca/01-plan/roadmap-2026H2.md Phase 1 (P1-1, P1-3).
free_port 는 시스템 프로세스를 죽이므로 여기서 실행하지 않는다(존재만 확인).
"""

from __future__ import annotations

import importlib.util
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_serve():
    spec = importlib.util.spec_from_file_location("serve_mod", ROOT / "serve.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["serve_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def _seed_core_tables(db_path: Path) -> None:
    """_VERIFY_TABLES 를 갖춘 유효 원본 DB — 검증 통과를 위해."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE recipes (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE recipe_items (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE blend_records (id INTEGER PRIMARY KEY, v TEXT)")
        conn.execute("CREATE TABLE blend_details (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE workers (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE audit_logs (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO blend_records (id, v) VALUES (1, 'hello')")
        conn.commit()
    finally:
        conn.close()


def test_backup_db_creates_consistent_copy(tmp_path, monkeypatch):
    serve = _load_serve()
    # ROOT/BACKUPS_DIR/DATA_DIR 를 임시 경로로 바꿔 실제 저장소를 건드리지 않는다
    monkeypatch.setattr(serve, "BACKUPS_DIR", tmp_path / "backups")
    monkeypatch.setattr(serve, "BACKUP_MIRROR", "")
    monkeypatch.setenv("IRMS_DATA_DIR", str(tmp_path / "data"))
    _seed_core_tables(tmp_path / "data" / "irms.db")

    serve.backup_db()

    backups = list((tmp_path / "backups").glob("irms_*.db"))
    assert len(backups) == 1
    check = sqlite3.connect(backups[0])
    assert check.execute("SELECT v FROM blend_records").fetchone()[0] == "hello"
    check.close()


def test_backup_mirror_copy(tmp_path, monkeypatch):
    serve = _load_serve()
    monkeypatch.setattr(serve, "BACKUPS_DIR", tmp_path / "backups")
    mirror = tmp_path / "mirror-drive"
    monkeypatch.setattr(serve, "BACKUP_MIRROR", str(mirror))
    monkeypatch.setenv("IRMS_DATA_DIR", str(tmp_path / "data"))
    _seed_core_tables(tmp_path / "data" / "irms.db")

    serve.backup_db()

    assert len(list(mirror.glob("irms_*.db"))) == 1  # 2차 사본 생성


def test_prune_backups_keeps_recent_and_minimum(tmp_path, monkeypatch):
    serve = _load_serve()
    monkeypatch.setattr(serve, "BACKUPS_DIR", tmp_path / "backups")
    monkeypatch.setattr(serve, "BACKUP_KEEP_DAYS", 30)
    monkeypatch.setattr(serve, "BACKUP_KEEP_MIN", 3)
    backups = tmp_path / "backups"
    backups.mkdir()

    old_ts = time.time() - 60 * 60 * 24 * 60  # 60일 전
    for i in range(6):  # 오래된 백업 6개
        f = backups / f"irms_old{i}.db"
        f.write_bytes(b"x")
        os.utime(f, (old_ts, old_ts))
    fresh = backups / "irms_fresh.db"  # 오늘 백업 1개
    fresh.write_bytes(b"x")

    serve.prune_backups()

    remaining = sorted(p.name for p in backups.glob("irms_*.db"))
    # 오늘 것 + 최소 보존(최신 3개에 포함된 오래된 2개) = 3개
    assert fresh.name in remaining
    assert len(remaining) == 3


def test_requirements_file_prefers_lock(tmp_path, monkeypatch):
    serve = _load_serve()
    monkeypatch.setattr(serve, "ROOT", tmp_path)
    assert serve._requirements_file() == "requirements.txt"  # lock 없으면 기본
    (tmp_path / "requirements-lock.txt").write_text("fastapi==0.136.3\n")
    assert serve._requirements_file() == "requirements-lock.txt"


def test_free_port_exists():
    serve = _load_serve()
    assert callable(serve.free_port)


# ── 의존성 설치 실패 시 자기 복구 (2026-07-14 운영 중단 재발 방지) ──
def test_ensure_runtime_pulls_and_retries_when_install_fails(monkeypatch):
    """lock 이 깨져 pip 이 죽으면, 원격 최신을 당겨 한 번 더 시도한다.

    이 자기 복구가 없으면 잘못된 핀이 커밋되는 순간 서버는 pip 단계에서 죽고
    git pull 까지 도달하지 못해, 원격에 수정본이 있어도 영원히 못 뜬다.
    """
    import subprocess as sp

    serve = _load_serve()
    calls = {"install": 0, "pull": 0}

    def fake_ensure_runtime():
        calls["install"] += 1
        if calls["install"] == 1:  # 첫 시도 = 깨진 lock 으로 실패
            raise sp.CalledProcessError(1, ["pip", "install"])
        return "python.exe"       # pull 이후 재시도는 성공

    def fake_git(*args, capture=False):
        if args and args[0] == "pull":
            calls["pull"] += 1
        return sp.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(serve, "ensure_runtime", fake_ensure_runtime)
    monkeypatch.setattr(serve, "_git", fake_git)

    assert serve._ensure_runtime_self_healing() == "python.exe"
    assert calls["pull"] == 1      # 최신을 당겼고
    assert calls["install"] == 2   # 재시도했다


def test_ensure_runtime_fails_loud_when_pull_also_fails(monkeypatch):
    """pull 도 실패하면 조용히 넘어가지 않고 그대로 기동 중단(fail-loud)."""
    import subprocess as sp

    serve = _load_serve()

    def fake_ensure_runtime():
        raise sp.CalledProcessError(1, ["pip", "install"])

    def fake_git(*args, capture=False):
        return sp.CompletedProcess(args=args, returncode=1, stdout="", stderr="")

    monkeypatch.setattr(serve, "ensure_runtime", fake_ensure_runtime)
    monkeypatch.setattr(serve, "_git", fake_git)

    import pytest

    with pytest.raises(sp.CalledProcessError):
        serve._ensure_runtime_self_healing()


def _leave_notice_setup(monkeypatch, *, hour: int, returncode: int):
    """휴무 공지 슬롯(§7) — 시각을 고정하고 도구 실행을 가짜로 바꾼다."""
    from datetime import date, datetime
    from types import SimpleNamespace

    serve = _load_serve()
    calls: list[list[str]] = []

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 30, hour, 10)

    def fake_run(args, **_kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=returncode, stdout="휴무 공지: 큐 등록 id=1", stderr="")

    monkeypatch.setattr(serve, "datetime", _Clock)
    monkeypatch.setattr(serve.subprocess, "run", fake_run)
    monkeypatch.setattr(serve, "LEAVE_NOTICE_HOUR", 8)
    monkeypatch.setattr(serve, "log", lambda _msg: None)
    w = SimpleNamespace(last_leave_notice=None)
    return serve, w, calls, date(2026, 9, 30)


def test_leave_notice_is_not_called_before_the_hour(monkeypatch):
    serve, w, calls, today = _leave_notice_setup(monkeypatch, hour=7, returncode=0)
    serve._leave_notice(w, today)
    assert calls == [] and w.last_leave_notice is None


def test_leave_notice_done_marks_the_day(monkeypatch):
    serve, w, calls, today = _leave_notice_setup(monkeypatch, hour=8, returncode=0)
    serve._leave_notice(w, today)
    serve._leave_notice(w, today)
    assert len(calls) == 1
    assert calls[0][-2:] == ["tools/notify_today_leave.py", "--window"]
    assert w.last_leave_notice == today


def test_leave_notice_failure_retries_next_cycle(monkeypatch):
    serve, w, calls, today = _leave_notice_setup(monkeypatch, hour=8, returncode=1)
    serve._leave_notice(w, today)
    serve._leave_notice(w, today)
    assert len(calls) == 2 and w.last_leave_notice is None
