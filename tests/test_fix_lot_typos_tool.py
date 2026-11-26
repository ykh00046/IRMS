"""tools/fix_material_lot_typos.py — 자재 LOT 오타 판정·적용 로직 검증(오프라인).

이 도구는 운영 서버의 PUT /api/blend/records/{id} 로 LOT 을 대량 정정한다. 판정이
틀리면 정상 LOT 이력을 '고쳐' 지우므로, 서버를 부르지 않는 순수 함수(typo_kind·scan)와
가짜 Api 를 넣은 apply_group·main(점검 모드)만 시험한다. 네트워크 무접촉 — Api 는
전부 가짜로 바꾸고, 혹시 새더라도 블랙홀 주소(127.0.0.1:1)로 향하게 한다.
LOT 값은 전부 합성 값이다.
"""

from __future__ import annotations

import sys

import pytest

import tools.fix_material_lot_typos as fx


def _cache(product: str, material: str, lots: list[str], *, start_id: int = 1) -> dict:
    """같은 (제품, 자재)의 시간순 LOT 열 → scan 입력 캐시."""
    cache = {}
    for i, lot in enumerate(lots):
        rid = start_id + i
        cache[str(rid)] = {
            "product_lot": f"{product}2607{i + 1:02d}01",
            "product_name": product,
            "work_date": f"2026-07-{i + 1:02d}",
            "status": "completed",
            "details": [{"material_name": material, "material_lot": lot}],
        }
    return cache


# ── typo_kind: 오타 꼴 판정 ──────────────────────────────────────────────
@pytest.mark.parametrize(
    "correct, typo, kind",
    [
        ("0029567994", "29567994", "drop-zero"),
        ("03166002", "0366002", "drop-digit"),
        ("2024040601", "20241040601", "add-digit"),
        ("99509175L0", "99509175", "cut-tail"),
        ("5K75", "5k75", "case"),
        ("0029567994", "0029567794", "typo-1"),
    ],
)
def test_typo_kind_recognises_each_documented_shape(correct, typo, kind):
    assert fx.typo_kind(correct, typo) == kind


@pytest.mark.parametrize(
    "correct, other",
    [
        ("LOT-A1", "XYZ999"),          # 전혀 다른 LOT — 실제 교체
        ("12345678", "12345678"),      # 같은 값
        ("0012", "0099"),              # 두 글자 다름
        ("ABCD1234", "ABCD"),          # 끝 네 글자 이상 잘림은 오타로 보지 않는다
    ],
)
def test_typo_kind_rejects_non_typo_pairs(correct, other):
    assert fx.typo_kind(correct, other) is None


# ── scan: blip 탐지와 제외 규칙 ─────────────────────────────────────────
def test_scan_flags_a_blip_between_identical_lots():
    good, bad = "0029567994", "29567994"
    groups = fx.scan(_cache("SYNP", "MatN", [good, good, good, bad, good, good]))
    assert len(groups) == 1
    g = groups[0]
    assert (g["material"], g["typo"], g["correct"], g["kind"]) == ("MatN", bad, good, "drop-zero")
    assert g["record_ids"] == [4]               # 오타가 든 기록만 정정 대상
    assert g["tier"] == "high"
    assert g["typo_uses"] == 1 and g["correct_uses"] == 5


def test_scan_ignores_a_real_lot_change():
    # A → B 로 바뀐 뒤 돌아오지 않는다 = 실제 교체. 한 글자 차이여도 후보가 아니다.
    groups = fx.scan(_cache("SYNP", "MatN", ["0029567994"] * 3 + ["0029567995"] * 3))
    assert groups == []


def test_scan_ignores_alternation_of_two_unrelated_lots():
    # 두 LOT 을 번갈아 쓴 경우 — 오타 꼴이 아니므로 어느 쪽도 고치지 않는다.
    groups = fx.scan(_cache("SYNP", "MatN", ["LOT-A1", "XYZ999", "LOT-A1", "XYZ999", "LOT-A1"]))
    assert groups == []


def test_scan_ignores_alternation_of_two_similar_lots_used_often():
    # 한 글자 차이 두 LOT 을 비슷한 빈도로 번갈아 쓰면 실제 두 LOT 으로 본다(빈도 규칙).
    a, b = "0029567994", "0029567995"
    groups = fx.scan(_cache("SYNP", "MatN", [a, b, a, b, a, b, a]))
    assert groups == []


def test_scan_drops_a_candidate_used_ten_times_or_more():
    good, bad = "03166002", "0366002"
    lots = [good] * 40 + [bad] * 10 + [good] * 40
    assert fx.scan(_cache("SYNP", "MatN", lots)) == []


def test_scan_marks_repeated_typo_as_mid_tier():
    good, bad = "03166002", "0366002"
    lots = [good] * 12 + [bad] * 3 + [good] * 12
    groups = fx.scan(_cache("SYNP", "MatN", lots))
    assert len(groups) == 1
    assert groups[0]["tier"] == "mid"
    assert len(groups[0]["record_ids"]) == 3


def test_scan_skips_blank_lots_and_keeps_materials_apart():
    cache = _cache("SYNP", "MatN", ["0029567994", "", "0029567994"])
    # 다른 자재에 같은 꼴의 값이 있어도 섞이지 않는다.
    cache.update(_cache("SYNP", "MatQ", ["29567994"], start_id=100))
    assert fx.scan(cache) == []


# ── apply_group: 가짜 Api 로 정정 본문 확인 ─────────────────────────────
class _FakeApi:
    def __init__(self, records: dict[int, dict], after: dict[int, dict] | None = None):
        self.records = records
        self.after = after or {}
        self.calls: list[tuple] = []

    def get(self, path, **params):
        self.calls.append(("GET", path, params))
        if path == "/api/blend/records":
            return {"items": [{"id": rid} for rid in self.records]}
        rid = int(path.rsplit("/", 1)[1])
        if any(c[0] == "PUT" and c[1].endswith(f"/{rid}") for c in self.calls):
            return self.after.get(rid, self.records[rid])
        return self.records[rid]

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        return {}


def _detail(name, lot, ratio=50.0, theory=50.0, actual=50.0):
    return {"material_name": name, "material_lot": lot, "ratio": ratio,
            "theory_amount": theory, "actual_amount": actual, "sequence_order": 1}


def _record(details):
    return {"recipe_id": 7, "product_name": "SYNP", "worker": "W", "work_date": "2026-07-04",
            "work_time": None, "total_amount": 100.0, "scale": None, "note": None,
            "reactor": None, "details": details}


def test_apply_group_changes_only_the_typo_lot_of_that_material():
    rec = _record([_detail("MatN", "29567994"), _detail("MatQ", "29567994")])
    api = _FakeApi({4: rec})
    group = {"material": "MatN", "typo": "29567994", "correct": "0029567994", "record_ids": [4]}
    problems = fx.apply_group(api, group)
    puts = [c for c in api.calls if c[0] == "PUT"]
    assert len(puts) == 1 and puts[0][1] == "/api/blend/records/4"
    body = puts[0][2]
    lots = {d["material_name"]: d["material_lot"] for d in body["details"]}
    assert lots == {"MatN": "0029567994", "MatQ": "29567994"}   # 다른 자재는 그대로
    # 총량·작업일·제품명은 기록 값 그대로 보낸다(이론량 재산출을 피하는 근거).
    assert (body["total_amount"], body["work_date"], body["product_name"]) == (100.0, "2026-07-04", "SYNP")
    # 실제량·이론량도 그대로 보낸다.
    assert [d["actual_amount"] for d in body["details"]] == [50.0, 50.0]
    assert problems == []


def test_apply_group_skips_record_that_is_already_fixed():
    api = _FakeApi({4: _record([_detail("MatN", "0029567994")])})
    group = {"material": "MatN", "typo": "29567994", "correct": "0029567994", "record_ids": [4]}
    problems = fx.apply_group(api, group)
    assert not [c for c in api.calls if c[0] == "PUT"]
    assert problems == [(4, "이미 바뀌어 있음")]


def test_apply_group_reports_any_non_lot_change_after_put():
    rec = _record([_detail("MatN", "29567994")])
    changed = _record([_detail("MatN", "0029567994", theory=51.0)])
    api = _FakeApi({4: rec}, after={4: changed})
    group = {"material": "MatN", "typo": "29567994", "correct": "0029567994", "record_ids": [4]}
    problems = fx.apply_group(api, group)
    assert len(problems) == 1
    assert problems[0][0] == 4 and "theory_amount" in problems[0][1]


def test_main_without_apply_never_writes(tmp_path, monkeypatch):
    """점검 모드(--apply 없음)는 PUT/POST 를 한 번도 부르지 않는다."""
    good, bad = "0029567994", "29567994"
    lots = [good, good, bad, good]
    records = {}
    for i, lot in enumerate(lots, 1):
        records[i] = dict(_record([_detail("MatN", lot)]), product_lot=f"SYNP26070{i}01",
                          work_date=f"2026-07-0{i}", status="completed")
    fake = _FakeApi(records)
    monkeypatch.setattr(fx, "Api", lambda base: fake)
    monkeypatch.setattr(sys, "argv", [
        "fix_material_lot_typos.py", "--api", "http://127.0.0.1:1",
        "--cache", str(tmp_path / "cache.json"),
    ])
    assert fx.main() == 0
    assert all(c[0] == "GET" for c in fake.calls)
    assert (tmp_path / "cache.json").exists()   # 캐시는 지정한 임시 경로에만 쓴다
