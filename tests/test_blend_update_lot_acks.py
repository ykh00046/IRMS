"""PUT /api/blend/records/{id} 정정 경로 — 기존 시험이 닿지 않던 불변식.

기존 시험(test_blend·test_blend_edit_keeps_theory·test_blend_save_integrity·test_lot_audit)이
이월 강제·LOT 필수·편차·실제량 결손·총량 플래그·감사 before/after 기본형을 확인한다.
여기서는 그 밖의 세 가지를 확인한다.
  1) 대사 기록(blend_lot_acks) replace — 정정으로 LOT 이 바뀌면 옛 대사 행이 유령으로 남지 않는다.
  2) 감사 terse 행에 비율·이론량이 담겨, 서버 재산출로 바뀐 DHR 인쇄값이 before/after 에 드러난다.
  3) 이미 반응기가 기록된 기록에서 반응기를 비우는 정정은 400 이고 기록은 그대로다.
전부 합성 제품·자재명으로 테스트 DB(.tmp-tests/pytest-data)에서만 돈다.
"""

from __future__ import annotations

import json
import uuid

from tests.test_blend import (
    _g2_recipe_and_record,
    _import_recipe,
    _lot_acks,
    _mgmt_client,
    _seed_own_product,
)


def _final_record_with_lot(client, csrf, product, worker, lot, suffix):
    """product(자가 반제품)를 원료로 쓰는 수동 기록 1건 → (id, body)."""
    body = {
        "product_name": f"FINAL{suffix}", "worker": worker, "work_date": "2026-07-02",
        "total_amount": 50,
        "details": [{"material_name": product, "ratio": 100, "theory_amount": 50,
                     "actual_amount": 50, "material_lot": lot}],
    }
    res = client.post("/api/blend/records", json=body, headers=csrf())
    assert res.status_code == 200, res.text
    return res.json()["id"], body


def _put_with_lot(client, csrf, record_id, body, lot):
    edit = dict(body)
    edit["details"] = [dict(body["details"][0], material_lot=lot)]
    return client.put(f"/api/blend/records/{record_id}", json=edit, headers=csrf())


def test_update_to_registered_lot_removes_the_old_ack_row():
    client, csrf = _mgmt_client()
    suffix = uuid.uuid4().hex[:4]
    product = f"OWNU{suffix}"
    _pid, registered_lot = _seed_own_product(client, csrf, product, "정정작업")
    record_id, body = _final_record_with_lot(client, csrf, product, "정정작업", "없는LOT1", suffix)
    assert [a["material_lot"] for a in _lot_acks(record_id)] == ["없는LOT1"]

    res = _put_with_lot(client, csrf, record_id, body, registered_lot)
    assert res.status_code == 200, res.text
    # 등록된 LOT 으로 고쳤으니 대사할 것이 없다 — 옛 행이 유령으로 남으면 안 된다.
    assert _lot_acks(record_id) == []


def test_update_to_another_unregistered_lot_keeps_exactly_one_current_row():
    client, csrf = _mgmt_client()
    suffix = uuid.uuid4().hex[:4]
    product = f"OWNU{suffix}"
    _seed_own_product(client, csrf, product, "정정작업")
    record_id, body = _final_record_with_lot(client, csrf, product, "정정작업", "없는LOT1", suffix)

    res = _put_with_lot(client, csrf, record_id, body, "없는LOT2")
    assert res.status_code == 200, res.text
    acks = _lot_acks(record_id)
    assert [(a["material_name"], a["material_lot"]) for a in acks] == [(product, "없는LOT2")]


def test_update_leaves_other_records_acks_alone():
    client, csrf = _mgmt_client()
    suffix = uuid.uuid4().hex[:4]
    product = f"OWNU{suffix}"
    _pid, registered_lot = _seed_own_product(client, csrf, product, "정정작업")
    first_id, first_body = _final_record_with_lot(client, csrf, product, "정정작업", "없는LOT1", suffix)
    other_id, _ = _final_record_with_lot(client, csrf, product, "정정작업", "없는LOT9", suffix + "B")

    res = _put_with_lot(client, csrf, first_id, first_body, registered_lot)
    assert res.status_code == 200, res.text
    assert [a["material_lot"] for a in _lot_acks(other_id)] == ["없는LOT9"]


def _last_update_audit(record_id):
    from src.db import get_connection
    with get_connection() as conn:
        row = conn.execute(
            "SELECT details_json FROM audit_logs WHERE action = 'blend_record_update' "
            "AND target_id = ? ORDER BY id DESC LIMIT 1",
            (str(record_id),),
        ).fetchone()
    assert row is not None
    return json.loads(row["details_json"])


def test_audit_terse_rows_carry_ratio_and_rederived_theory():
    """총량을 바꾼 정정은 이론량이 재산출된다 — 감사 before/after 행이 그 차이를 담아야 한다."""
    client, csrf = _mgmt_client()
    rid, prod, worker, rec = _g2_recipe_and_record(client, csrf)   # 원료A 60 / 원료B 40, 총 100
    res = client.put(f"/api/blend/records/{rec['id']}", json={
        "recipe_id": rid, "product_name": prod, "worker": worker, "work_date": "2026-07-20",
        "total_amount": 200,
        "details": [
            {"material_name": "원료A", "actual_amount": 120, "material_lot": "LA"},
            {"material_name": "원료B", "actual_amount": 80, "material_lot": "LB"},
        ],
    }, headers=csrf())
    assert res.status_code == 200, res.text

    audit = _last_update_audit(rec["id"])
    before = {r[0]: r for r in audit["before"]["rows"]}
    after = {r[0]: r for r in audit["after_summary"]["rows"]}
    # terse 행: [자재명, 실제량, LOT, 이월, 수동, 비율, 이론량]
    assert len(before["원료A"]) == 7 and len(after["원료A"]) == 7
    assert (before["원료A"][6], before["원료B"][6]) == (60.0, 40.0)
    assert (after["원료A"][6], after["원료B"][6]) == (120.0, 80.0)
    assert (after["원료A"][1], after["원료B"][1]) == (120.0, 80.0)
    # 비율은 레시피 개정본 값 그대로 — 총량만 바뀌었다.
    assert before["원료A"][5] is not None
    assert after["원료A"][5] == before["원료A"][5]
    assert audit["after_summary"]["total_amount"] == 200
    # 저장된 기록도 감사 내용과 일치한다.
    saved = {d["material_name"]: d for d in client.get(f"/api/blend/records/{rec['id']}").json()["details"]}
    assert (saved["원료A"]["theory_amount"], saved["원료B"]["theory_amount"]) == (120.0, 80.0)


def test_lot_only_fix_audit_rows_show_only_the_lot_change():
    client, csrf = _mgmt_client()
    rid, prod, worker, rec = _g2_recipe_and_record(client, csrf)
    res = client.put(f"/api/blend/records/{rec['id']}", json={
        "recipe_id": rid, "product_name": prod, "worker": worker, "work_date": "2026-07-20",
        "total_amount": 100,
        "details": [
            {"material_name": "원료A", "actual_amount": 60, "material_lot": "LA-FIX"},
            {"material_name": "원료B", "actual_amount": 40, "material_lot": "LB"},
        ],
    }, headers=csrf())
    assert res.status_code == 200, res.text
    audit = _last_update_audit(rec["id"])
    before, after = audit["before"]["rows"], audit["after_summary"]["rows"]
    diffs = [
        (b[0], i) for b, a in zip(before, after) for i in range(7) if b[i] != a[i]
    ]
    assert diffs == [("원료A", 2)]                  # LOT 칸만 바뀌었다
    assert "total_amount" not in audit["after_summary"]


def test_update_cannot_blank_a_recorded_reactor():
    client, csrf = _mgmt_client()
    suffix = uuid.uuid4().hex[:4]
    prod = f"RCT{suffix}"
    worker = "반응기정정" + suffix
    rid = _import_recipe(client, csrf, prod, [("원료A", 60), ("원료B", 40)], use_reactor=True)
    client.post("/api/workers", json={"name": worker}, headers=csrf())
    client.post("/api/blend/session/login", json={"worker": worker}, headers=csrf())
    body = {
        "recipe_id": rid, "product_name": prod, "worker": worker, "work_date": "2026-07-20",
        "total_amount": 100, "reactor": 2,
        "details": [
            {"material_name": "원료A", "actual_amount": 60, "material_lot": "LA"},
            {"material_name": "원료B", "actual_amount": 40, "material_lot": "LB"},
        ],
    }
    created = client.post("/api/blend/records", json=body, headers=csrf())
    assert created.status_code == 200, created.text
    record_id = created.json()["id"]
    assert created.json()["reactor"] == 2

    res = client.put(f"/api/blend/records/{record_id}", json=dict(body, reactor=None), headers=csrf())
    assert res.status_code == 400, res.text
    assert "반응기" in res.json()["detail"]
    assert client.get(f"/api/blend/records/{record_id}").json()["reactor"] == 2
