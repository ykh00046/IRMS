"""POST /api/blend/records/bulk — 일괄 생성의 LOT 채번·원자성·작업일 형식.

일괄 생성은 같은 오류를 여러 기록에 한꺼번에 심는다. 기존 시험은 정상 2건 생성과
무세션 401(test_route_coverage), LOT 없는 상세 저장(test_blend)만 확인한다.
여기서는
  1) 같은 날짜 여러 항목의 순번이 01, 02 … 로 이어지고, 날짜가 다르면 01 부터 다시 시작
  2) 이미 같은 날 기록이 있으면 그 다음 순번부터
  3) 도중 한 항목에서 실패하면 앞 항목까지 전부 되돌려진다(부분 커밋 없음)
  4) 이론량 = 레시피 비율 × 항목 총량
  5) 작업일 형식 — 달력에 없는 날짜·ISO 아닌 표기
를 확인한다. 전부 합성 제품명으로 테스트 DB 에서만 돈다.
"""

from __future__ import annotations

import uuid

import pytest

from src.services import blend_service
from tests.test_blend import _import_recipe, _mgmt_client


def _setup(client, csrf, weights=(60, 40)):
    suffix = uuid.uuid4().hex[:5].upper()
    prod = f"BLK{suffix}"
    worker = "일괄" + suffix
    rid = _import_recipe(client, csrf, prod, [("원료A", weights[0]), ("원료B", weights[1])])
    client.post("/api/workers", json={"name": worker}, headers=csrf())
    client.post("/api/blend/session/login", json={"worker": worker}, headers=csrf())
    return rid, prod, worker


def _bulk(client, csrf, rid, worker, entries):
    return client.post("/api/blend/records/bulk", json={
        "recipe_id": rid, "worker": worker, "entries": entries,
    }, headers=csrf())


def _rows_for(prod):
    from src.db import get_connection
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, product_lot, work_date, total_amount FROM blend_records "
            "WHERE product_name = ? ORDER BY id", (prod,),
        ).fetchall()]


def test_bulk_numbers_lots_per_date_in_order():
    client, csrf = _mgmt_client()
    rid, prod, worker = _setup(client, csrf)
    res = _bulk(client, csrf, rid, worker, [
        {"work_date": "2026-07-05", "total_amount": 100},
        {"work_date": "2026-07-05", "total_amount": 200},
        {"work_date": "2026-07-06", "total_amount": 100},
        {"work_date": "2026-07-05", "total_amount": 300},
    ])
    assert res.status_code == 200, res.text
    assert res.json()["created"] == 4
    assert res.json()["product_lots"] == [
        f"{prod}26070501", f"{prod}26070502", f"{prod}26070601", f"{prod}26070503",
    ]
    assert len({r["product_lot"] for r in _rows_for(prod)}) == 4


def test_bulk_continues_after_existing_same_day_record():
    client, csrf = _mgmt_client()
    rid, prod, worker = _setup(client, csrf)
    first = _bulk(client, csrf, rid, worker, [{"work_date": "2026-07-05", "total_amount": 100}])
    assert first.status_code == 200, first.text
    res = _bulk(client, csrf, rid, worker, [
        {"work_date": "2026-07-05", "total_amount": 100},
        {"work_date": "2026-07-05", "total_amount": 100},
    ])
    assert res.status_code == 200, res.text
    assert res.json()["product_lots"] == [f"{prod}26070502", f"{prod}26070503"]


def test_bulk_theory_follows_recipe_ratio_per_entry():
    client, csrf = _mgmt_client()
    rid, prod, worker = _setup(client, csrf, weights=(60, 40))
    res = _bulk(client, csrf, rid, worker, [
        {"work_date": "2026-07-05", "total_amount": 250},
        {"work_date": "2026-07-06", "total_amount": 1000},
    ])
    assert res.status_code == 200, res.text
    ids = res.json()["ids"]
    got = []
    for record_id in ids:
        rec = client.get(f"/api/blend/records/{record_id}").json()
        got.append({d["material_name"]: (d["theory_amount"], d["actual_amount"]) for d in rec["details"]})
        assert rec["is_bulk_regenerated"] in (1, True)
    assert got == [
        {"원료A": (150.0, 150.0), "원료B": (100.0, 100.0)},
        {"원료A": (600.0, 600.0), "원료B": (400.0, 400.0)},
    ]


def test_bulk_failure_midway_rolls_back_every_entry(monkeypatch):
    """세 항목 중 두 번째 저장에서 예외 → 첫 항목도 남지 않는다(부분 커밋 금지)."""
    client, csrf = _mgmt_client()
    rid, prod, worker = _setup(client, csrf)
    real = blend_service.create_blend_record
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("synthetic failure on 2nd entry")
        return real(*args, **kwargs)

    monkeypatch.setattr(blend_service, "create_blend_record", flaky)
    # 미처리 예외는 앱이 irms.errors 로거(전역)에 파일 핸들러를 붙여 기록한다. 그 핸들러가
    # 남으면 뒤에 도는 test_hardening 의 errors.log 시험이 엉뚱한 경로로 기록하게 되므로
    # 이 시험이 붙인 핸들러는 끝나고 떼어 원래 상태로 돌린다.
    import logging

    import src.main as mainmod

    err_logger = logging.getLogger("irms.errors")
    handlers_before = list(err_logger.handlers)
    propagate_before, level_before = err_logger.propagate, err_logger.level
    cached_before = mainmod._error_logger
    try:
        with pytest.raises(RuntimeError):
            _bulk(client, csrf, rid, worker, [
                {"work_date": "2026-07-05", "total_amount": 100},
                {"work_date": "2026-07-05", "total_amount": 100},
                {"work_date": "2026-07-06", "total_amount": 100},
            ])
    finally:
        for handler in list(err_logger.handlers):
            if handler not in handlers_before:
                err_logger.removeHandler(handler)
                handler.close()
        err_logger.propagate, err_logger.level = propagate_before, level_before
        mainmod._error_logger = cached_before
    monkeypatch.setattr(blend_service, "create_blend_record", real)
    assert _rows_for(prod) == []
    # 되돌린 뒤 다시 만들면 순번은 01 부터 — 버려진 번호가 남지 않는다.
    res = _bulk(client, csrf, rid, worker, [{"work_date": "2026-07-05", "total_amount": 100}])
    assert res.status_code == 200, res.text
    assert res.json()["product_lots"] == [f"{prod}26070501"]


def test_bulk_unknown_recipe_creates_nothing():
    client, csrf = _mgmt_client()
    _rid, prod, worker = _setup(client, csrf)
    res = _bulk(client, csrf, 99999999, worker, [{"work_date": "2026-07-05", "total_amount": 100}])
    assert res.status_code == 404, res.text
    assert _rows_for(prod) == []


def test_bulk_empty_entries_is_400():
    client, csrf = _mgmt_client()
    rid, _prod, worker = _setup(client, csrf)
    assert _bulk(client, csrf, rid, worker, []).status_code == 400


@pytest.mark.xfail(
    strict=True,
    reason="BUG: work_date 는 길이(8~10자)만 검사한다 — 달력에 없는 날짜(2026-13-45)도 "
    "저장되고 LOT 이 {제품}261345NN 으로 채번된다. src/routers/models.py:419",
)
def test_bulk_rejects_impossible_calendar_date():
    client, csrf = _mgmt_client()
    rid, prod, worker = _setup(client, csrf)
    res = _bulk(client, csrf, rid, worker, [{"work_date": "2026-13-45", "total_amount": 100}])
    assert res.status_code in (400, 422), res.text
    assert _rows_for(prod) == []


@pytest.mark.xfail(
    strict=True,
    reason="BUG: ISO 가 아닌 작업일(20260705)이 그대로 저장된다. 기간 조회는 "
    "work_date 를 'YYYY-MM-DD' 문자열로 비교하므로(blend_service.py:848 등) 이 기록은 "
    "7월 조회에서 빠진다. src/routers/models.py:419",
)
def test_bulk_non_iso_work_date_is_rejected_or_normalised():
    client, csrf = _mgmt_client()
    rid, prod, worker = _setup(client, csrf)
    res = _bulk(client, csrf, rid, worker, [{"work_date": "20260705", "total_amount": 100}])
    if res.status_code == 200:
        assert [r["work_date"] for r in _rows_for(prod)] == ["2026-07-05"]
    else:
        assert res.status_code in (400, 422), res.text
        assert _rows_for(prod) == []
