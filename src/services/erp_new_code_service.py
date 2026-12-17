"""ERP 새 품목 — ERP 재고 파일에 나왔는데 BRM 이 모르는 원재료 코드.

자재 관리(품목코드 탭)와 책임자 배너가 읽는다(2026-12-11 사용자 요청: "품목코드에 없는
새 품목이 들어오면 등록하게 알려주고 쉽게 등록하게").

'모른다' = 품목 마스터(item_code_master, 출처 무관)에도 없고 어느 자재(materials.code)도
갖고 있지 않은 코드. 재고 파일에는 레시피에 안 쓰는 소모품도 많지만 그런 코드는 마스터
임포트(7월)로 이미 마스터에 있어 여기 걸리지 않는다. 그 뒤에 ERP 에 새로 생긴 품목만 남는다.
등록은 화면의 빠른 지정 바가 한다(자재 생성·코드 지정 + 마스터 수동 행) — 등록되면 목록에서 빠진다.
레시피에 안 쓰는 코드는 [무시](erp_new_code_ignores)로 뺀다. 되돌릴 수 있다.

이름으로 코드를 추측하지 않는다(Recipe-Intake 에서 이름 일치 자동 지정은 오답이 많아 거절됨).
코드와 ERP 품목명을 재고 파일에서 그대로 가져오고, 등록은 사람이 누를 때만 한다.
"""

import sqlite3
from typing import Any

from . import erp_lot_service


def _upper_set(connection: sqlite3.Connection, sql: str) -> set[str]:
    try:
        return {
            str(row[0]).strip().upper()
            for row in connection.execute(sql)
            if row[0] is not None and str(row[0]).strip()
        }
    except sqlite3.OperationalError:
        return set()


def ignored_rows(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    try:
        rows = connection.execute(
            "SELECT code, name, ignored_at, ignored_by FROM erp_new_code_ignores ORDER BY code"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [dict(r) for r in rows]


def list_new_codes(connection: sqlite3.Connection) -> dict[str, Any]:
    """{found, file_name, file_date, items:[{code,name,lots,stock}], unregistered:[...], ignored:[...]}.

    items = 마스터·자재 어디에도 없는 코드(새 품목 · 배너가 세는 것).
    unregistered = 마스터에는 있지만 어느 자재도 갖지 않은 코드(2026-12-17, AC0089 사례).
    재고에 있는 품목을 이름을 손으로 치지 않고 골라 등록하게 하려고 같이 내보낸다. 소모품이
    섞여 수가 많으므로 화면은 접어서 보여 주고 배너는 세지 않는다.

    파일이 없거나 읽기 실패면 items 는 빈 목록(fail-open — 배너가 헛경보를 내지 않는다)."""
    summary = erp_lot_service.latest_file_summary()
    ignored = ignored_rows(connection)
    out: dict[str, Any] = {
        "found": summary["found"],
        "file_name": summary["file_name"],
        "file_date": summary["file_date"],
        "read_ok": False,
        "items": [],
        "unregistered": [],
        "ignored": ignored,
    }
    data = erp_lot_service.load_lots()
    if data is None:
        return out
    out["read_ok"] = True
    in_master = _upper_set(connection, "SELECT code FROM item_code_master")
    handled = (
        _upper_set(connection, "SELECT code FROM materials")
        | {str(r["code"]).upper() for r in ignored}
    )
    items = []
    unregistered = []
    for code, entry in data["lots"].items():
        key = code.strip().upper()
        if not key.startswith(erp_lot_service.RAW_MATERIAL_CODE_PREFIXES) or key in handled:
            continue
        lots = entry.get("lots") or {}
        (unregistered if key in in_master else items).append({
            "code": key,
            "name": entry.get("name") or "",
            "lots": len(lots),
            "stock": round(sum(float(v.get("stock") or 0) for v in lots.values()), 3),
        })
    out["items"] = sorted(items, key=lambda i: i["code"])
    out["unregistered"] = sorted(unregistered, key=lambda i: i["code"])
    return out


def erp_known_codes(connection: sqlite3.Connection) -> set[str]:
    """ERP 가 아는 코드(대문자) — ERP 에서 가져온 마스터 행 + 최신 ERP 재고 파일의 코드.

    화면에서 수동으로 넣은 마스터 행(source='manual')은 뺀다. 입고 전 신규 원재료처럼
    BRM 에는 등록했지만 ERP 에는 아직 없는 코드를 'ERP 에 있음'으로 보지 않기 위해서다.
    재고 대시보드가 이 구분으로 '재고에서 차감 안 됨'을 알린다."""
    codes = _upper_set(
        connection,
        "SELECT code FROM item_code_master WHERE COALESCE(source, '') <> 'manual'",
    )
    data = erp_lot_service.load_lots()
    if data is not None:
        codes |= {c.strip().upper() for c in data["lots"]}
    return codes
