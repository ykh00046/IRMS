"""tools/restore_backup.py — 백업 복구 도구 검증(대피·복사·검증 순서).

복구는 사고 난 상황에서 한 번에 돌리는 파괴적 경로다. 핵심은 기존 irms.db 를
-wal/-shm 과 '함께' 대피시켜, 옛 WAL 프레임이 새로 복사한 백업 위에 재생되지 않게
하는 것(파일 상단 주석). 전부 tmp_path 의 합성 DB 로만 돈다 — 저장소의 data/·backups/
무접촉(--data-dir 와 --backup 을 항상 tmp 경로로 주고, ROOT 도 tmp 로 바꾼다).
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import pytest

import tools.restore_backup as rb


def _make_db(path: Path, marker: str, *, wal: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE recipes (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE blend_records (id INTEGER PRIMARY KEY, product_lot TEXT)")
        conn.execute("INSERT INTO blend_records (product_lot) VALUES (?)", (marker,))
        conn.commit()
    finally:
        conn.close()


def _lots(path: Path) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return [r[0] for r in conn.execute("SELECT product_lot FROM blend_records ORDER BY id")]
    finally:
        conn.close()


def _make_crashed_wal_db(target: Path, tmp_path: Path) -> None:
    """체크포인트되지 않은 행이 -wal 에만 있는 '서버가 죽은 직후' 상태를 만든다.

    연결을 연 채 본체·-wal·-shm 을 복사해 두고 닫는다(닫으면 체크포인트되므로).
    """
    work = tmp_path / "work" / "irms.db"
    _make_db(work, "OLD-MAIN", wal=True)
    conn = sqlite3.connect(str(work))
    try:
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("INSERT INTO blend_records (product_lot) VALUES ('OLD-IN-WAL')")
        conn.commit()
        target.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("", "-wal", "-shm"):
            shutil.copyfile(str(work) + suffix, str(target) + suffix)
    finally:
        conn.close()
    assert Path(str(target) + "-wal").stat().st_size > 0


def _run(monkeypatch, tmp_path, *args: str, answer: str | None = None) -> int:
    monkeypatch.setattr(rb, "ROOT", tmp_path)          # backups/ 기본 경로도 tmp 로
    monkeypatch.setattr(sys, "argv", ["restore_backup.py", *args])
    if answer is not None:
        monkeypatch.setattr("builtins.input", lambda _prompt="": answer)
    else:
        def _no_prompt(_prompt=""):
            raise AssertionError("--yes 인데 확인 프롬프트를 띄웠다")
        monkeypatch.setattr("builtins.input", _no_prompt)
    return rb.main()


def test_restore_moves_db_wal_shm_together_and_copies_backup(tmp_path, monkeypatch):
    data = tmp_path / "data"
    target = data / "irms.db"
    _make_crashed_wal_db(target, tmp_path)
    backup = tmp_path / "bk" / "irms_20260701_030000.db"
    _make_db(backup, "FROM-BACKUP")

    rc = _run(monkeypatch, tmp_path, "--backup", str(backup), "--data-dir", str(data), "--yes")
    assert rc == 0

    # 복구본은 백업 내용 그대로 — 옛 WAL 프레임이 재생되지 않았다.
    assert _lots(target) == ["FROM-BACKUP"]
    assert not Path(str(target) + "-wal").exists()

    # 옛 본체·-wal·-shm 셋이 같은 restore-before 폴더로 옮겨졌다(삭제 아님).
    kept = [p for p in data.iterdir() if p.is_dir() and p.name.startswith("restore-before-")]
    assert len(kept) == 1
    names = sorted(p.name for p in kept[0].iterdir())
    assert names == ["irms.db", "irms.db-shm", "irms.db-wal"]
    # 대피본을 함께 열면 WAL 에만 있던 행까지 살아 있다 — 데이터 손실 없음.
    assert _lots(kept[0] / "irms.db") == ["OLD-MAIN", "OLD-IN-WAL"]


def test_verify_keeps_pre_existing_wal_and_shm(tmp_path):
    """현재 DB 검증이 원래 있던 -wal/-shm 을 지우면 대피 전에 실데이터가 사라진다."""
    target = tmp_path / "data" / "irms.db"
    _make_crashed_wal_db(target, tmp_path)
    wal = Path(str(target) + "-wal")
    size = wal.stat().st_size
    ok, _summary = rb.verify(target)
    assert ok
    assert wal.exists() and wal.stat().st_size == size
    assert Path(str(target) + "-shm").exists()


def test_verify_removes_only_the_side_files_it_created(tmp_path):
    db = tmp_path / "irms_x.db"
    _make_db(db, "X", wal=True)
    assert not Path(str(db) + "-wal").exists()
    ok, summary = rb.verify(db)
    assert ok and "1건" in summary
    assert not Path(str(db) + "-wal").exists()
    assert not Path(str(db) + "-shm").exists()


@pytest.mark.parametrize("kind", ["garbage", "missing_table", "absent"])
def test_bad_backup_changes_nothing(tmp_path, monkeypatch, kind):
    data = tmp_path / "data"
    target = data / "irms.db"
    _make_db(target, "CURRENT")
    before = target.read_bytes()
    backup = tmp_path / "bk" / "irms_bad.db"
    backup.parent.mkdir(parents=True)
    if kind == "garbage":
        backup.write_bytes(b"not a sqlite file" * 100)
    elif kind == "missing_table":
        conn = sqlite3.connect(str(backup))
        conn.execute("CREATE TABLE recipes (id INTEGER PRIMARY KEY)")
        conn.commit()
        conn.close()

    rc = _run(monkeypatch, tmp_path, "--backup", str(backup), "--data-dir", str(data), "--yes")
    assert rc == 2
    assert target.read_bytes() == before
    assert not [p for p in data.iterdir() if p.name.startswith("restore-before-")]


def test_declined_prompt_changes_nothing(tmp_path, monkeypatch):
    data = tmp_path / "data"
    target = data / "irms.db"
    _make_db(target, "CURRENT")
    before = target.read_bytes()
    backup = tmp_path / "bk" / "irms_20260701_030000.db"
    _make_db(backup, "FROM-BACKUP")

    rc = _run(monkeypatch, tmp_path, "--backup", str(backup), "--data-dir", str(data), answer="n")
    assert rc == 1
    assert target.read_bytes() == before
    assert sorted(p.name for p in data.iterdir()) == ["irms.db"]


def test_restore_into_empty_data_dir(tmp_path, monkeypatch):
    data = tmp_path / "data"
    backup = tmp_path / "bk" / "irms_20260701_030000.db"
    _make_db(backup, "FROM-BACKUP")
    rc = _run(monkeypatch, tmp_path, "--backup", str(backup), "--data-dir", str(data), "--yes")
    assert rc == 0
    assert _lots(data / "irms.db") == ["FROM-BACKUP"]
    assert not [p for p in data.iterdir() if p.name.startswith("restore-before-")]


def test_latest_backup_picks_newest_and_skips_corrupt(tmp_path):
    bdir = tmp_path / "backups"
    bdir.mkdir()
    now = time.time()
    older = bdir / "irms_20260701_030000.db"
    newer = bdir / "irms_20260702_030000.db"
    corrupt = bdir / "irms_20260703_030000.db.corrupt"
    for i, p in enumerate((older, newer, corrupt)):
        p.write_bytes(b"x")
        os.utime(p, (now - 300 + i * 100, now - 300 + i * 100))
    assert rb.latest_backup(bdir) == newer
    assert rb.latest_backup(tmp_path / "none") is None


def test_default_backup_comes_from_root_backups(tmp_path, monkeypatch):
    """--backup 생략 시 ROOT/backups 의 최신 정상본으로 복구(ROOT 는 tmp)."""
    bdir = tmp_path / "backups"
    _make_db(bdir / "irms_20260701_030000.db", "OLDER")
    _make_db(bdir / "irms_20260702_030000.db", "NEWER")
    now = time.time()
    os.utime(bdir / "irms_20260701_030000.db", (now - 100, now - 100))
    data = tmp_path / "data"
    rc = _run(monkeypatch, tmp_path, "--data-dir", str(data), "--yes")
    assert rc == 0
    assert _lots(data / "irms.db") == ["NEWER"]
