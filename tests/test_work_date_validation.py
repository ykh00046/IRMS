"""작업일(work_date) 형식 검증 — 저장되거나 LOT 채번에 쓰이는 작업일은 ISO 실제 날짜만.

예전에는 길이(8~10자)만 봐서 2026-13-45 가 저장되고 LOT 이 그 숫자로 채번됐고,
20260705 는 그대로 저장돼 문자열 비교 기간 조회에서 빠졌다. 공용 타입 WorkDate 를
쓰는 모델 4개(단건 생성·수정, 연속, 일괄 항목, 배치 폐기)를 모델 단위와 엔드포인트
단위로 확인한다. 변환(20260705 → 2026-07-05)은 하지 않고 거부한다.
전부 합성 제품명으로 테스트 DB 에서만 돈다.
"""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from src.routers.models import (
    BlendBatchDiscardBody,
    BlendBulkEntryBody,
    BlendContinuousBody,
    BlendCreateBody,
)
from tests.test_blend import _import_recipe, _mgmt_client

VALID_DATES = [
    "2024-02-29",  # 윤일
    "2026-01-01",  # 연초
    "2026-12-31",  # 연말
    "2026-02-28",  # 평년 2월 말
    "2026-03-01",  # 월 경계
    "2026-04-30",  # 30일 달 말일
    "2026-07-31",  # 31일 달 말일
]

INVALID_DATES = [
    "2026-13-45",   # 달력에 없는 월·일
    "2026-02-29",   # 평년의 2월 29일
    "2026-04-31",   # 30일 달의 31일
    "2026-00-10",   # 0월
    "2026-07-00",   # 0일
    "0000-01-01",   # 0년
    "20260705",     # ISO 아님(구분자 없음) — 변환하지 않고 거부
    "2026/07/05",
    "2026.07.05",
    "2026-7-5",
    "26-07-05",
    "07-05-2026",
    "2026-07-05T00:00",
    "",
    " ",
    "          ",
    " 2026-07-05",
    "2026-07-05 ",
    "２０２６-07-05",  # 전각 숫자
]

WRONG_TYPES = [None, 20260705, 2026.0705, ["2026-07-05"], {"d": "2026-07-05"}, True]


def _build(model, work_date):
    base = {
        BlendCreateBody: {"product_name": "P", "worker": "W", "total_amount": 100},
        BlendContinuousBody: {"recipe_id": 1, "product_name": "P", "total_amount": 100},
        BlendBulkEntryBody: {"total_amount": 100},
        BlendBatchDiscardBody: {"product_name": "P", "reason": "r", "source": "manual"},
    }[model]
    return model(**base, work_date=work_date)


MODELS = [BlendCreateBody, BlendContinuousBody, BlendBulkEntryBody, BlendBatchDiscardBody]


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.__name__)
@pytest.mark.parametrize("value", VALID_DATES)
def test_models_accept_real_iso_dates_unchanged(model, value):
    assert _build(model, value).work_date == value


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.__name__)
@pytest.mark.parametrize("value", INVALID_DATES)
def test_models_reject_non_calendar_and_non_iso(model, value):
    with pytest.raises(ValidationError) as exc:
        _build(model, value)
    errors = exc.value.errors()
    assert [e["loc"] for e in errors] == [("work_date",)]
    assert "작업일" in errors[0]["msg"]


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.__name__)
@pytest.mark.parametrize("value", WRONG_TYPES, ids=repr)
def test_models_reject_wrong_types(model, value):
    with pytest.raises(ValidationError) as exc:
        _build(model, value)
    assert [e["loc"][0] for e in exc.value.errors()] == ["work_date"] * len(exc.value.errors())


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.__name__)
def test_models_require_work_date(model):
    base = _build(model, "2026-07-05").model_dump(exclude={"work_date"})
    with pytest.raises(ValidationError):
        model(**base)


# ── 엔드포인트 ─────────────────────────────────────────────────────────────────


def _session(client, csrf, worker):
    client.post("/api/workers", json={"name": worker}, headers=csrf())
    client.post("/api/blend/session/login", json={"worker": worker}, headers=csrf())


def _record_body(prod, worker, work_date, total=100):
    return {
        "product_name": prod, "worker": worker, "work_date": work_date,
        "total_amount": total,
        "details": [{"material_name": "원료1", "ratio": 100, "theory_amount": total,
                     "actual_amount": total, "material_lot": "L1"}],
    }


def _rows(table, prod):
    from src.db import get_connection
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM {table} WHERE product_name = ? ORDER BY id", (prod,),
        ).fetchall()]


def _detail_text(res):
    return str(res.json().get("detail"))


@pytest.mark.parametrize("bad", ["2026-13-45", "20260705", "", "2025-02-29"])
def test_single_create_rejects_bad_work_date_and_stores_nothing(bad):
    client, csrf = _mgmt_client()
    prod = "WDC" + uuid.uuid4().hex[:5].upper()
    worker = "작업일" + uuid.uuid4().hex[:5]
    _session(client, csrf, worker)
    res = client.post("/api/blend/records", json=_record_body(prod, worker, bad), headers=csrf())
    assert res.status_code == 422, res.text
    assert "작업일" in _detail_text(res)
    assert _rows("blend_records", prod) == []


def test_single_create_valid_dates_number_lots_as_before():
    client, csrf = _mgmt_client()
    prod = "WDC" + uuid.uuid4().hex[:5].upper()
    worker = "작업일" + uuid.uuid4().hex[:5]
    _session(client, csrf, worker)
    lots = []
    for d in ["2024-02-29", "2024-02-29", "2026-12-31", "2027-01-01"]:
        res = client.post("/api/blend/records", json=_record_body(prod, worker, d), headers=csrf())
        assert res.status_code == 200, res.text
        lots.append(res.json()["product_lot"])
    assert lots == [f"{prod}24022901", f"{prod}24022902", f"{prod}26123101", f"{prod}27010101"]
    assert [r["work_date"] for r in _rows("blend_records", prod)] == [
        "2024-02-29", "2024-02-29", "2026-12-31", "2027-01-01",
    ]


def test_update_rejects_bad_work_date_and_keeps_record():
    client, csrf = _mgmt_client()
    prod = "WDU" + uuid.uuid4().hex[:5].upper()
    worker = "작업일" + uuid.uuid4().hex[:5]
    _session(client, csrf, worker)
    created = client.post("/api/blend/records", json=_record_body(prod, worker, "2026-07-05"), headers=csrf())
    assert created.status_code == 200, created.text
    rid = created.json()["id"]
    for bad in ["2026-13-45", "20260705", " "]:
        res = client.request("PUT", f"/api/blend/records/{rid}",
                             json=_record_body(prod, worker, bad), headers=csrf())
        assert res.status_code == 422, res.text
        assert "작업일" in _detail_text(res)
    rows = _rows("blend_records", prod)
    assert [(r["work_date"], r["product_lot"]) for r in rows] == [("2026-07-05", f"{prod}26070501")]
    ok = client.request("PUT", f"/api/blend/records/{rid}",
                        json=_record_body(prod, worker, "2026-07-06"), headers=csrf())
    assert ok.status_code == 200, ok.text
    assert _rows("blend_records", prod)[0]["work_date"] == "2026-07-06"


@pytest.mark.parametrize("bad", ["2026-13-45", "20260705", ""])
def test_continuous_rejects_bad_work_date_and_stores_nothing(bad):
    client, csrf = _mgmt_client()
    prod = "WDK" + uuid.uuid4().hex[:5].upper()
    worker = "작업일" + uuid.uuid4().hex[:5]
    rid = _import_recipe(client, csrf, prod, [("원료A", 60), ("원료B", 40)])
    _session(client, csrf, worker)
    res = client.post("/api/blend/records/continuous", json={
        "recipe_id": rid, "product_name": prod, "work_date": bad, "total_amount": 100,
        "lots": [[
            {"material_name": "원료A", "actual_amount": 60, "material_lot": "LA"},
            {"material_name": "원료B", "actual_amount": 40, "material_lot": "LB"},
        ]],
    }, headers=csrf())
    assert res.status_code == 422, res.text
    assert "작업일" in _detail_text(res)
    assert _rows("blend_records", prod) == []


@pytest.mark.parametrize("bad", ["2026-13-45", "20260705", " "])
def test_batch_discard_rejects_bad_work_date_and_stores_nothing(bad):
    client, csrf = _mgmt_client()
    prod = "WDD" + uuid.uuid4().hex[:5].upper()
    worker = "작업일" + uuid.uuid4().hex[:5]
    _session(client, csrf, worker)
    body = {"product_name": prod, "work_date": bad, "total_amount": 100,
            "reason": "합성 시험", "source": "manual", "details": []}
    res = client.post("/api/blend/batch-discards", json=body, headers=csrf())
    assert res.status_code == 422, res.text
    assert "작업일" in _detail_text(res)
    assert _rows("blend_batch_discards", prod) == []
    body["work_date"] = "2024-02-29"
    ok = client.post("/api/blend/batch-discards", json=body, headers=csrf())
    assert ok.status_code == 200, ok.text
    assert [r["work_date"] for r in _rows("blend_batch_discards", prod)] == ["2024-02-29"]


def _bulk_setup():
    client, csrf = _mgmt_client()
    prod = "WDB" + uuid.uuid4().hex[:5].upper()
    worker = "작업일" + uuid.uuid4().hex[:5]
    rid = _import_recipe(client, csrf, prod, [("원료A", 60), ("원료B", 40)])
    _session(client, csrf, worker)
    return client, csrf, rid, prod, worker


def test_bulk_valid_boundary_dates_number_lots_as_before():
    client, csrf, rid, prod, worker = _bulk_setup()
    res = client.post("/api/blend/records/bulk", json={
        "recipe_id": rid, "worker": worker, "entries": [
            {"work_date": "2024-02-29", "total_amount": 100},
            {"work_date": "2026-12-31", "total_amount": 100},
            {"work_date": "2027-01-01", "total_amount": 100},
            {"work_date": "2026-12-31", "total_amount": 100},
        ],
    }, headers=csrf())
    assert res.status_code == 200, res.text
    assert res.json()["product_lots"] == [
        f"{prod}24022901", f"{prod}26123101", f"{prod}27010101", f"{prod}26123102",
    ]


@pytest.mark.parametrize("bad", ["2025-02-29", "2026/07/05", " ", None, 20260705])
def test_bulk_one_bad_entry_rejects_whole_request(bad):
    client, csrf, rid, prod, worker = _bulk_setup()
    res = client.post("/api/blend/records/bulk", json={
        "recipe_id": rid, "worker": worker, "entries": [
            {"work_date": "2026-07-05", "total_amount": 100},
            {"work_date": bad, "total_amount": 100},
        ],
    }, headers=csrf())
    assert res.status_code == 422, res.text
    locs = [tuple(e["loc"]) for e in res.json()["detail"]]
    assert locs == [("body", "entries", 1, "work_date")]
    assert _rows("blend_records", prod) == []
