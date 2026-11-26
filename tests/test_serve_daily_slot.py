"""serve.py _watch_once 일일 슬롯 — 백업 성공 뒤에만 취소기록 정리·근태 수집, 실패 시 재시도.

이 순서가 회귀하면 (1) 백업 없이 취소 기록이 영구 삭제되거나(삭제분이 어느 백업에도
없음) (2) 백업이 실패한 날이 '했음'으로 마킹돼 하루를 통째로 거른다. 서브프로세스·백업·
업데이트 확인은 전부 가짜로 바꾼다 — 실제 git·도구·서버 실행 없음, 포트 무사용.
"""

from __future__ import annotations

from datetime import date

import pytest

import serve


class _AliveProc:
    def poll(self):
        return None


class _Out:
    def __init__(self, stdout: str = "", returncode: int = 0):
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


@pytest.fixture
def slot(monkeypatch):
    """가짜 환경에서 _watch_once 를 돌리고 호출 순서를 기록한다."""
    events: list[str] = []
    state = {"backup": serve.BACKUP_OK, "purge_raises": False}

    def fake_backup():
        events.append("backup")
        return state["backup"]

    def fake_run(cmd, *args, **kwargs):
        script = next((c for c in cmd if str(c).startswith("tools/")), str(cmd))
        events.append(script)
        if script == "tools/purge_canceled_records.py" and state["purge_raises"]:
            raise OSError("synthetic purge failure")
        return _Out("ok")

    def forbidden(*args, **kwargs):
        raise AssertionError("이 시험에서 호출되면 안 되는 경로")

    monkeypatch.setattr(serve, "backup_db", fake_backup)
    monkeypatch.setattr(serve.subprocess, "run", fake_run)
    monkeypatch.setattr(serve, "_leave_notice", lambda w, today: None)
    monkeypatch.setattr(serve, "AUTO", False)
    monkeypatch.setattr(serve, "has_update", forbidden)
    monkeypatch.setattr(serve, "free_port", forbidden)
    monkeypatch.setattr(serve, "start_server", forbidden)
    monkeypatch.setattr(serve, "log", lambda message: None)
    w = serve._Watch(_AliveProc())
    return w, events, state


PURGE = "tools/purge_canceled_records.py"
COLLECT = "tools/collect_attendance_approvals.py"


def test_successful_backup_runs_purge_then_collect_once(slot):
    w, events, _state = slot
    serve._watch_once(w)
    assert events == ["backup", PURGE, COLLECT]
    assert w.last_daily_backup == date.today()
    # 같은 날 두 번째 주기 — 백업·정리·수집 어느 것도 다시 돌지 않는다.
    serve._watch_once(w)
    assert events == ["backup", PURGE, COLLECT]


@pytest.mark.parametrize("result", [serve.BACKUP_FAILED, serve.BACKUP_CORRUPT])
def test_failed_backup_blocks_purge_and_retries_next_cycle(slot, result):
    w, events, state = slot
    state["backup"] = result
    serve._watch_once(w)
    assert events == ["backup"]                 # 정리·수집은 백업 실패 시 돌지 않는다
    assert w.last_daily_backup is None          # 날짜를 남기지 않는다 → 재시도

    state["backup"] = serve.BACKUP_OK
    serve._watch_once(w)
    assert events == ["backup", "backup", PURGE, COLLECT]
    assert w.last_daily_backup == date.today()


def test_purge_failure_does_not_block_collect_or_reopen_slot(slot):
    w, events, state = slot
    state["purge_raises"] = True
    serve._watch_once(w)
    assert events == ["backup", PURGE, COLLECT]
    assert w.last_daily_backup == date.today()  # 정리 실패가 백업 재실행을 부르지 않는다
    serve._watch_once(w)
    assert events == ["backup", PURGE, COLLECT]


def test_new_day_reopens_the_slot(slot):
    w, events, _state = slot
    w.last_daily_backup = date(2000, 1, 1)
    serve._watch_once(w)
    assert events == ["backup", PURGE, COLLECT]
