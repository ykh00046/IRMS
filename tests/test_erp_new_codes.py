"""ERP 새 품목(GET /item-codes/erp-new · 무시/되돌리기)과 장부 unknown_codes 재계산.

재고 파일에 나온 원재료 코드 중 마스터·자재 어디에도 없는 것만 목록에 오르고,
등록(자재 코드 지정)·무시하면 빠지는지 본다. unknown_codes 는 수동 마스터 행을
'ERP 에 있음'으로 보지 않고, 재고 파일에 나오면 빠지는지 본다.
"""

import importlib
import sqlite3
import uuid

import pytest
from openpyxl import Workbook

HEADERS_ROW = (
    "창고", "구분", "품목코드", "품목명", "대분류", "중분류", "규격",
    "Lot.No", "기초", "입고", "출고", "재고", "검사대기", "단위",
)
SRC = "test-erp-new"


def _client():
    import src.config as cfg
    import src.main as mainmod

    importlib.reload(cfg)
    importlib.reload(mainmod)
    from fastapi.testclient import TestClient

    return TestClient(mainmod.app)


def _login(client):
    res = client.post("/api/auth/management-login", json={"username": "admin", "password": "admin"})
    assert res.status_code == 200, res.text
    tok = client.cookies.get("csrftoken")
    return {"x-csrftoken": tok} if tok else {}


def _code():
    # 실제 운영 코드와 겹치지 않게 AW + 영문 섞인 6자
    return "AWZ" + uuid.uuid4().hex[:5].upper()


def _write_erp(path, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(list(HEADERS_ROW))
    for code, name, lot, stock in rows:
        ws.append(["원료창고", "원재료", code, name, "", "", "", lot, 0, 0, 0, stock, 0, "kg"])
    wb.save(path)
    wb.close()


@pytest.fixture(autouse=True)
def _erp_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("IRMS_ERP_EXCEL_DIR", str(tmp_path))
    import src.services.erp_lot_service as svc

    svc.reset_cache()
    yield tmp_path
    svc.reset_cache()


@pytest.fixture
def made():
    """테스트가 만든 코드를 모아 끝나고 지운다(파일 DB 가 실행 간 남는다)."""
    codes: list[str] = []
    yield codes
    from src.db import get_connection

    try:
        with get_connection() as conn:
            for c in codes:
                conn.execute("DELETE FROM item_code_master WHERE code = ?", (c,))
                conn.execute("DELETE FROM materials WHERE code = ?", (c,))
                conn.execute("DELETE FROM erp_new_code_ignores WHERE code = ?", (c,))
            conn.execute("DELETE FROM recipe_usage_daily WHERE source = ?", (SRC,))
            conn.execute("DELETE FROM recipe_usage_imports WHERE source = ?", (SRC,))
            conn.commit()
    except sqlite3.OperationalError:
        pass


def test_requires_manager():
    client = _client()
    assert client.get("/api/item-codes/erp-new").status_code in (401, 403)


def test_lists_only_unknown_raw_codes_and_drops_them_once_handled(_erp_dir, made):
    new, in_master, held, ignored = _code(), _code(), _code(), _code()
    made += [new, in_master, held, ignored]
    _write_erp(_erp_dir / "ERP_2026-12-10.xlsx", [
        (new, "NEW ITEM", "L1", 5), (new, "NEW ITEM", "L2", 2.5),
        (in_master, "IN MASTER", "L1", 1),
        (held, "HELD", "L1", 1),
        (ignored, "CONSUMABLE", "L1", 1),
        ("BC0001", "SEMI", "L1", 1),  # 원재료 계열이 아니면 대상 아님
    ])
    client = _client()
    h = _login(client)
    from src.db import get_connection

    with get_connection() as conn:
        conn.execute(
            "INSERT INTO item_code_master (code, name, kind, source, imported_at) "
            "VALUES (?, 'X', 'material', 'code.xlsx', '2026-07-01T00:00:00Z')", (in_master,))
        conn.execute(
            "INSERT INTO materials (name, unit_type, unit, color_group, is_active, code) "
            "VALUES (?, 'weight', 'g', 'none', 1, ?)", (f"held-{held}", held))
        conn.commit()

    res = client.post("/api/item-codes/erp-new/ignore", json={"code": ignored.lower(), "name": "CONSUMABLE"}, headers=h)
    assert res.status_code == 200, res.text

    body = client.get("/api/item-codes/erp-new").json()
    assert body["file_name"] == "ERP_2026-12-10.xlsx" and body["read_ok"]
    mine = [i for i in body["items"] if i["code"] in made]
    assert mine == [{"code": new, "name": "NEW ITEM", "lots": 2, "stock": 7.5}]
    # 마스터에는 있지만 자재가 없는 코드는 따로 나온다(재고 품목명 그대로). 자재가 가진 코드·무시한 코드는 없다.
    assert [i for i in body["unregistered"] if i["code"] in made] == [
        {"code": in_master, "name": "IN MASTER", "lots": 1, "stock": 1.0}]
    assert ignored in {r["code"] for r in body["ignored"]}

    # 화면 빠른 지정 바와 같은 경로로 등록하면 빠진다.
    res = client.post("/api/materials", json={"name": f"new-{new}", "code": new}, headers=h)
    assert res.status_code == 200, res.text
    assert new not in {i["code"] for i in client.get("/api/item-codes/erp-new").json()["items"]}
    res = client.post("/api/materials", json={"name": f"im-{in_master}", "code": in_master}, headers=h)
    assert res.status_code == 200, res.text
    assert in_master not in {i["code"] for i in client.get("/api/item-codes/erp-new").json()["unregistered"]}

    # 되돌리면 다시 나온다.
    assert client.delete(f"/api/item-codes/erp-new/ignore/{ignored}", headers=h).status_code == 200
    assert ignored in {i["code"] for i in client.get("/api/item-codes/erp-new").json()["items"]}
    assert client.delete(f"/api/item-codes/erp-new/ignore/{ignored}", headers=h).status_code == 404


def test_no_erp_file_is_quiet():
    client = _client()
    _login(client)
    body = client.get("/api/item-codes/erp-new").json()
    assert body["found"] is False and body["items"] == []


def test_ignore_rejects_bad_code():
    client = _client()
    h = _login(client)
    assert client.post("/api/item-codes/erp-new/ignore", json={"code": "x"}, headers=h).status_code == 400


def test_unknown_codes_follow_erp_not_manual_master(_erp_dir, made):
    """수동 마스터 행은 'ERP 에 있음'이 아니다. 재고 파일에 나오거나 ERP 마스터 행이 있으면 빠진다.
    받을 때 계산해 둔 값이 아니라 조회 시점 기준이다."""
    manual, later = _code(), _code()
    made += [manual, later]
    from src.db import get_connection
    from src.services import recipe_usage_service as rus

    with get_connection() as conn:
        conn.execute(
            "INSERT INTO item_code_master (code, name, kind, source, imported_at) "
            "VALUES (?, 'M', 'material', 'manual', '2026-12-01T00:00:00Z')", (manual,))
        conn.commit()
        rows = [
            {"day": "2026-12-09", "material": "M", "item_code": manual, "used_g": 1.0},
            {"day": "2026-12-09", "material": "L", "item_code": later, "used_g": 2.0},
        ]
        got = rus.replace_snapshot(conn, source=SRC, first_day="2026-12-09", through="2026-12-09",
                                   computed_at=None, rows=rows, client_ip=None)
        assert got["unknown_codes"] == sorted([manual, later])

        # 그 뒤 later 가 재고 파일에 나온다 → 상태 조회에서 빠진다(수신 다시 없어도).
        _write_erp(_erp_dir / "ERP_2026-12-10.xlsx", [(later, "L", "L1", 1)])
        assert rus.import_status(conn, source=SRC)["unknown_codes"] == [manual]
