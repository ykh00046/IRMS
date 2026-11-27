"""2026-11-26 코드 검토(VERIFIED.md IRMS 절)에서 확인된 결함의 회귀 시험.

  2-11 serve.has_update — 로컬이 앞서 있기만 하면 업데이트가 아니다(10분마다 백업·재시작 방지).
  2-3  PUT /api/blend/records/{id} — 취소한 기록은 전체 수정을 거절한다(409).
  2-2  관리자 Google Sheets 전체 백업 — 최신 10,000건에서 자르지 않는다.
  2-6  미해소 LOT 대사 — 상한에 걸릴 때 새 건이 아니라 오래된 건이 잘린다.
  2-7  근태 이상 목록 — 그달 파일이 없으면 file_missing 으로 구분한다.
전부 합성 이름으로 테스트 DB에서만 돌고, git·네트워크·Google Sheets 는 부르지 않는다.
"""

from __future__ import annotations

import importlib
import importlib.util
import subprocess
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

from tests.test_blend import _mgmt_client, _seed_own_product

ROOT = Path(__file__).resolve().parents[1]


# ── 2-11 serve.has_update ───────────────────────────────────────────────────


def _load_serve():
    spec = importlib.util.spec_from_file_location("serve_review_fix_mod", ROOT / "serve.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["serve_review_fix_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def _fake_git(local, remote, remote_in_local_rc):
    """rev-parse 는 주어진 해시를, merge-base --is-ancestor origin/main HEAD 는 주어진 종료 코드를 준다."""
    calls = []

    def fake(*args, capture=False, **_kw):
        calls.append(args)
        if args[:1] == ("fetch",):
            return subprocess.CompletedProcess(["git"], 0, "", "")
        if args == ("rev-parse", "HEAD"):
            return subprocess.CompletedProcess(["git"], 0, local + "\n", "")
        if args == ("rev-parse", "origin/main"):
            return subprocess.CompletedProcess(["git"], 0, remote + "\n", "")
        if args[:2] == ("merge-base", "--is-ancestor"):
            assert args[2:] == ("origin/main", "HEAD"), args
            return subprocess.CompletedProcess(["git"], remote_in_local_rc, "", "")
        raise AssertionError(f"unexpected git call: {args}")

    return fake, calls


def test_has_update_false_when_only_local_is_ahead(monkeypatch):
    serve = _load_serve()
    fake, _calls = _fake_git("aaa111", "bbb222", remote_in_local_rc=0)
    monkeypatch.setattr(serve, "_git", fake)
    # 원격 커밋이 이미 로컬 이력에 들어 있다 — 받을 것이 없으므로 백업·재시작을 하면 안 된다.
    assert serve.has_update() is False


def test_has_update_true_when_remote_has_new_commits(monkeypatch):
    serve = _load_serve()
    fake, _calls = _fake_git("aaa111", "bbb222", remote_in_local_rc=1)
    monkeypatch.setattr(serve, "_git", fake)
    assert serve.has_update() is True


def test_has_update_false_when_equal_without_asking_ancestry(monkeypatch):
    serve = _load_serve()
    fake, calls = _fake_git("aaa111", "aaa111", remote_in_local_rc=1)
    monkeypatch.setattr(serve, "_git", fake)
    assert serve.has_update() is False
    assert not any(c[:1] == ("merge-base",) for c in calls)


def test_has_update_keeps_old_answer_when_ancestry_check_errors(monkeypatch):
    """조상 판정이 0·1 이 아닌 코드로 실패하면(손상된 저장소 등) 종전처럼 '다르면 업데이트'."""
    serve = _load_serve()
    fake, _calls = _fake_git("aaa111", "bbb222", remote_in_local_rc=128)
    monkeypatch.setattr(serve, "_git", fake)
    assert serve.has_update() is True


# ── 2-3 취소한 기록의 전체 수정 거절 ────────────────────────────────────────


def _record_row(record_id):
    from src.db import get_connection
    with get_connection() as conn:
        row = conn.execute(
            "SELECT status, updated_at, note, total_amount FROM blend_records WHERE id = ?",
            (record_id,),
        ).fetchone()
    return dict(row)


def test_update_of_canceled_record_is_rejected_and_leaves_it_untouched():
    client, csrf = _mgmt_client()
    suffix = uuid.uuid4().hex[:4]
    product = f"CNL{suffix}"
    record_id, _lot = _seed_own_product(client, csrf, product, "취소정정")
    body = {
        "product_name": product, "worker": "취소정정", "work_date": "2026-07-01",
        "total_amount": 100,
        "details": [{"material_name": "원료1", "ratio": 100, "theory_amount": 100,
                     "actual_amount": 100, "material_lot": "L1"}],
    }
    canceled = client.request("DELETE", f"/api/blend/records/{record_id}", headers=csrf())
    assert canceled.status_code == 200, canceled.text
    before = _record_row(record_id)
    assert before["status"] == "canceled"

    edit = dict(body, note="취소 뒤 정정 시도")
    res = client.put(f"/api/blend/records/{record_id}", json=edit, headers=csrf())

    assert res.status_code == 409, res.text
    # 보존 기한(updated_at 기준)과 내용이 그대로여야 한다.
    assert _record_row(record_id) == before


def test_update_of_active_record_still_works():
    client, csrf = _mgmt_client()
    suffix = uuid.uuid4().hex[:4]
    product = f"ACT{suffix}"
    record_id, _lot = _seed_own_product(client, csrf, product, "취소정정")
    body = {
        "product_name": product, "worker": "취소정정", "work_date": "2026-07-01",
        "total_amount": 100, "note": "정상 정정",
        "details": [{"material_name": "원료1", "ratio": 100, "theory_amount": 100,
                     "actual_amount": 100, "material_lot": "L1"}],
    }
    res = client.put(f"/api/blend/records/{record_id}", json=body, headers=csrf())
    assert res.status_code == 200, res.text


# ── 2-2 Google Sheets 전체 백업의 건수 상한 ─────────────────────────────────


def test_list_blend_records_without_limit_returns_everything():
    from src.db import get_connection
    from src.services import blend_service

    client, csrf = _mgmt_client()
    product = f"LIM{uuid.uuid4().hex[:4]}"
    ids = [_seed_own_product(client, csrf, product, "상한작업")[0] for _ in range(3)]

    with get_connection() as conn:
        capped = blend_service.list_blend_records(conn, product=product, limit=2)
        everything = blend_service.list_blend_records(conn, product=product, limit=None)
    assert len(capped) == 2
    assert sorted(r["id"] for r in everything) == sorted(ids)


def test_sheets_full_backup_does_not_cap_the_record_count(monkeypatch):
    from src.routers import admin_routes

    client, csrf = _mgmt_client()
    seen = {}
    real_list = admin_routes.blend_service.list_blend_records

    def spy(connection, **kwargs):
        seen.update(kwargs)
        return real_list(connection, **dict(kwargs, limit=1))

    pushed = {}

    def fake_push(records):
        pushed["count"] = len(records)
        return True, "ok"

    monkeypatch.setattr(admin_routes.blend_service, "list_blend_records", spy)
    monkeypatch.setattr(admin_routes.sheets_backup, "push_records", fake_push)

    res = client.post("/api/admin/sheets-backup", headers=csrf())

    assert res.status_code == 200, res.text
    assert "limit" in seen and seen["limit"] is None
    assert "count" in pushed  # 실제 Google Sheets 는 부르지 않았다


# ── 2-6 미해소 LOT 대사의 상한 ──────────────────────────────────────────────


def test_unresolved_lot_acks_limit_keeps_the_newest_rows():
    from src.db import get_connection
    from src.services import blend_service

    client, csrf = _mgmt_client()
    suffix = uuid.uuid4().hex[:4]
    product = f"OWNQ{suffix}"
    _seed_own_product(client, csrf, product, "대사작업")
    lots = [f"없는Q{suffix}{n}" for n in range(3)]
    for n, lot in enumerate(lots):
        res = client.post("/api/blend/records", json={
            "product_name": f"FINQ{suffix}{n}", "worker": "대사작업", "work_date": "2026-07-02",
            "total_amount": 50,
            "details": [{"material_name": product, "ratio": 100, "theory_amount": 50,
                         "actual_amount": 50, "material_lot": lot}],
        }, headers=csrf())
        assert res.status_code == 200, res.text

    with get_connection() as conn:
        audit = blend_service.unresolved_lot_acks(conn, limit=2)
        full = blend_service.unresolved_lot_acks(conn, limit=100000)

    got = [i["material_lot"] for i in audit["items"]]
    # 상한에 걸리면 가장 최근에 생긴 불일치가 남아야 한다(책임자가 봐야 하는 것은 새 건이다).
    assert lots[2] in got
    assert lots[0] not in got
    # 내보내는 순서는 종전대로 오래된 것부터다.
    full_lots = [i["material_lot"] for i in full["items"] if i["material_lot"] in lots]
    assert full_lots == lots


# ── 2-7 근태 이상 목록의 파일 없음 구분 ─────────────────────────────────────


def _attendance_client():
    import src.config as cfg
    import src.main as mainmod

    importlib.reload(cfg)
    importlib.reload(mainmod)
    from fastapi.testclient import TestClient

    client = TestClient(mainmod.app)
    client.get("/api/blend/records")
    res = client.post(
        "/api/auth/management-login", json={"username": "admin", "password": "admin"}
    )
    assert res.status_code == 200, res.text
    return client


def test_admin_anomalies_marks_a_missing_month_file():
    from src.routers import attendance_routes
    from src.services import attendance_excel as excel_service

    client = _attendance_client()
    with (
        patch.object(
            attendance_routes.excel_service, "detect_month_anomalies",
            side_effect=excel_service.MonthFileNotFound("2026-09"),
        ),
        patch.object(
            attendance_routes.excel_service, "available_months",
            return_value=["2026-07", "2026-08"],
        ),
    ):
        res = client.get("/api/attendance/admin/anomalies", params={"month": "2026-09"})
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["total"] == 0
    assert data["file_missing"] is True


def test_admin_anomalies_with_a_present_file_is_not_marked_missing():
    from src.routers import attendance_routes

    client = _attendance_client()
    with (
        patch.object(
            attendance_routes.excel_service, "detect_month_anomalies", return_value=[],
        ),
        patch.object(
            attendance_routes.excel_service, "available_months", return_value=["2026-08"],
        ),
    ):
        res = client.get("/api/attendance/admin/anomalies", params={"month": "2026-08"})
    assert res.status_code == 200, res.text
    assert res.json()["file_missing"] is False
