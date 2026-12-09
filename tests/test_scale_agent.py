"""저울 에이전트(A&D 프레임 파서·PRINT 이벤트) + 배합 허용 편차(±0.05g) 검증."""

from __future__ import annotations

import json

import pytest

from scale_agent import agent as scale_agent_module
from scale_agent.agent import (
    EventBus,
    Scale,
    load_config,
    parse_frame,
    resolve_comm,
    scale_entries,
)
from src.services import blend_service


@pytest.fixture(autouse=True)
def _no_real_log(monkeypatch):
    """테스트의 log() 호출이 운용 로그(%APPDATA%\\IRMS-Scale\\agent.log)에 쓰이지 않게
    기본 차단한다 (실제로 '수신: 20.0 g' 테스트 잔재가 운용 로그에 섞인 사례).
    로그 내용을 검증하는 테스트는 각자 monkeypatch 로 다시 덮는다.
    """
    monkeypatch.setattr(scale_agent_module, "log", lambda m: None)


# ── A&D 프레임 파서 ──────────────────────────────────────────────
def test_parse_stable_frame():
    frame = parse_frame("ST,+0004775.7   g")
    assert frame == {
        "header": "ST", "stable": True, "overload": False,
        "value": 4775.7, "unit": "g",
    }


def test_parse_unstable_and_overload():
    us = parse_frame("US,-0000012.3   g")
    assert us["stable"] is False and us["value"] == -12.3
    ol = parse_frame("OL,+9999999.9   g")
    assert ol["overload"] is True


def test_parse_bytes_and_smart_range():
    # GX-10202M 스마트레인지: 0.01g 해상도 값도 그대로
    frame = parse_frame(b"ST,+0000058.01  g\r\n")
    assert frame["value"] == 58.01 and frame["stable"] is True


def test_parse_garbage_returns_none():
    assert parse_frame("") is None
    assert parse_frame("hello world") is None
    assert parse_frame("ST+00123") is None  # 콤마 없음
    assert parse_frame("XX,+0000001.0   g") is None  # 알 수 없는 헤더


# ── Mettler MT-SICS (XP10002S 등) ───────────────────────────────
def test_sics_stable_and_dynamic():
    stable = parse_frame("S S     105.00 g", protocol="mt-sics")
    assert stable == {"header": "ST", "stable": True, "overload": False, "value": 105.0, "unit": "g"}
    dynamic = parse_frame("S D 104.87 g", protocol="mt-sics")
    assert dynamic["stable"] is False and dynamic["value"] == 104.87


def test_sics_overload_and_invalid():
    ol = parse_frame("S +", protocol="mt-sics")
    assert ol["overload"] is True
    assert parse_frame("S I", protocol="mt-sics") is None  # 처리불가 → 무시
    assert parse_frame("ES", protocol="mt-sics") is None   # 문법 오류 응답
    assert parse_frame("ST,+0004775.7   g", protocol="mt-sics") is None  # A&D 프레임 혼입


def test_sics_print_template_lines():
    """PRINT(전송) 키 인쇄 템플릿 출력도 안정값으로 해석(수신 전용 모드)."""
    # 현장 XP10002S 실측 포맷: 순번 + N + 값 + 단위
    field = parse_frame(b" 1    N    -4544.27 g   \r\n", protocol="mt-sics")
    assert field["stable"] is True and field["value"] == -4544.27
    net = parse_frame("N      105.00 g", protocol="mt-sics")
    assert net["stable"] is True and net["value"] == 105.0
    bare = parse_frame("   4775.7 g", protocol="mt-sics")
    assert bare["stable"] is True and bare["value"] == 4775.7
    kg = parse_frame("1.2345 kg", protocol="mt-sics")
    assert kg["value"] == 1234.5 and kg["unit"] == "g"
    # 오탐 방지: ES/문자열/단위 없는 숫자는 여전히 무시
    assert parse_frame("ES", protocol="mt-sics") is None
    assert parse_frame("105.00", protocol="mt-sics") is None
    assert parse_frame("G 105.00 g", protocol="mt-sics") is None   # 총중량 줄 제외
    assert parse_frame("1 T 12.00 g", protocol="mt-sics") is None  # 용기 줄 제외


# ── 단위 환산 누락 회귀 (2026-08-04) ─────────────────────────────
# 저울을 kg/mg 로 설정한 채 PRINT 하면 소비자(blend.js/blend_continuous.js)는 unit 을
# 안 보고 값만 g 로 쓴다. _parse_and(기본 프로토콜)와 _parse_sics 안정 프레임 분기가
# 변환을 건너뛰어 kg 4.7757 이 4775.7g 이 아닌 4.7757g 으로 1/1000 과소 기록됐다.
# _parse_cas_eb 규칙(kg×1000, mg÷1000, 알 수 없는 단위 거부)과 정확히 같아야 한다.
def test_and_kg_frame_converts_to_grams():
    """A&D(기본 프로토콜) kg 프레임 → g 환산. 회귀: 변환 누락으로 1/1000 과소 기록."""
    frame = parse_frame("ST,+0004.7757   kg")
    assert frame == {
        "header": "ST", "stable": True, "overload": False,
        "value": 4775.7, "unit": "g",
    }


def test_and_mg_frame_converts_to_grams():
    """A&D mg 프레임 → g 환산(÷1000)."""
    frame = parse_frame("ST,+004775700   mg")
    assert frame["value"] == 4775.7
    assert frame["unit"] == "g"
    assert frame["stable"] is True


def test_and_unknown_unit_rejected():
    """A&D lb 등 무게가 아닌 단위는 g 로 받지 않는다(None) — 과소 기록 방지."""
    assert parse_frame("ST,+00010.00   lb") is None


def test_and_gram_frame_unchanged():
    """A&D g 프레임은 환산 없이 값 그대로(기존 동작 보존)."""
    frame = parse_frame("ST,+0004775.7   g")
    assert frame == {
        "header": "ST", "stable": True, "overload": False,
        "value": 4775.7, "unit": "g",
    }


def test_sics_stable_kg_frame_converts_to_grams():
    """MT-SICS 'S S' 안정 프레임 kg → g 환산. 회귀: 이 분기가 tokens[3] 을 변환 없이 내보냈다."""
    frame = parse_frame("S S     4.7757 kg", protocol="mt-sics")
    assert frame == {
        "header": "ST", "stable": True, "overload": False,
        "value": 4775.7, "unit": "g",
    }


def test_sics_stable_mg_frame_converts_to_grams():
    """MT-SICS 'S S' 안정 프레임 mg → g 환산(÷1000)."""
    frame = parse_frame("S S     4775700 mg", protocol="mt-sics")
    assert frame["value"] == 4775.7
    assert frame["unit"] == "g"
    assert frame["stable"] is True


def test_sics_stable_unknown_unit_rejected():
    """MT-SICS 'S S' 안정 프레임의 알 수 없는 단위는 None(lb 를 g 로 받지 않음)."""
    assert parse_frame("S S     10.00 lb", protocol="mt-sics") is None


def test_sics_stable_gram_frame_unchanged():
    """MT-SICS 'S S' 안정 프레임 g 는 환산 없이 값 그대로(기존 동작 보존)."""
    frame = parse_frame("S S     105.00 g", protocol="mt-sics")
    assert frame == {"header": "ST", "stable": True, "overload": False, "value": 105.0, "unit": "g"}


def test_protocol_presets():
    and_comm = resolve_comm({"protocol": "and"})
    assert (and_comm["baudrate"], and_comm["bytesize"], and_comm["parity"]) == (2400, 7, "E")
    assert and_comm["query"] == b"Q\r\n"
    sics_comm = resolve_comm({"protocol": "mt-sics"})
    assert (sics_comm["baudrate"], sics_comm["bytesize"], sics_comm["parity"]) == (9600, 8, "N")
    assert sics_comm["query"] == b"SI\r\n"
    cas_comm = resolve_comm({"protocol": "cas"})
    assert (cas_comm["baudrate"], cas_comm["bytesize"], cas_comm["parity"]) == (9600, 8, "N")
    assert cas_comm["query"] == b""  # PRINT 푸시 위주 — 능동 질의 없음
    # 명시 오버라이드가 프리셋보다 우선(저울이 2400 이면)
    custom = resolve_comm({"protocol": "cas", "baudrate": 2400})
    assert custom["baudrate"] == 2400


# ── CAS(카스) CBX/CBL 저울 ──────────────────────────────────────
def test_cas_stable_and_unstable():
    st = parse_frame("ST,+00123.45 g", protocol="cas")
    assert st == {"header": "ST", "stable": True, "overload": False, "value": 123.45, "unit": "g"}
    us = parse_frame("US,-0012.3 g", protocol="cas")
    assert us["stable"] is False and us["value"] == -12.3


def test_cas_with_weight_type_field():
    """GS(총중량)/NT(순중량) 중간 필드가 있는 계열도 값만 뽑는다."""
    gs = parse_frame("ST,GS,+00123.45 g", protocol="cas")
    assert gs["stable"] is True and gs["value"] == 123.45
    nt = parse_frame("US,NT,+0005.00 g", protocol="cas")
    assert nt["stable"] is False and nt["value"] == 5.0


def test_cas_overload_kg_and_padding():
    ol = parse_frame("OL,+9999999 g", protocol="cas")
    assert ol["overload"] is True and ol["value"] == 0.0
    kg = parse_frame("ST,+0001.234 kg", protocol="cas")
    assert kg["value"] == 1234.0 and kg["unit"] == "g"
    # 부호와 값 사이 공백 패딩 허용
    padded = parse_frame("ST,+  123.45 g", protocol="cas")
    assert padded["value"] == 123.45
    # 단위가 별도 콤마 필드인 계열도 처리
    comma_unit = parse_frame("ST,GS,+00123.45,g", protocol="cas")
    assert comma_unit["value"] == 123.45 and comma_unit["unit"] == "g"


def test_cas_garbage_returns_none():
    assert parse_frame("XX,+00123.45 g", protocol="cas") is None  # 알 수 없는 헤더
    assert parse_frame("ST", protocol="cas") is None              # 값 없음
    assert parse_frame("hello", protocol="cas") is None
    assert parse_frame("ST,GS", protocol="cas") is None           # 값 필드 없음


def test_cas_eb_type_shimadzu():
    """시마즈 EB type — CBX-22KH 실물 계열. 1문자 안정표시(S/U) + 값 + 단위."""
    st = parse_frame("S  123.45g", protocol="cas")
    assert st == {"header": "ST", "stable": True, "overload": False, "value": 123.45, "unit": "g"}
    us = parse_frame("U  123.45g", protocol="cas")
    assert us["stable"] is False and us["value"] == 123.45
    neg = parse_frame(b"S-186.65g\r\n", protocol="cas")
    assert neg["stable"] is True and neg["value"] == -186.65
    kg = parse_frame("S  1.2345kg", protocol="cas")
    assert kg["value"] == 1234.5 and kg["unit"] == "g"
    # 과부하(값 자리에 OL)
    ol = parse_frame("S    OL g", protocol="cas")
    assert ol["overload"] is True
    # 쓰레기 거부: 값 없음/무게 아님(PCS 등)
    assert parse_frame("S", protocol="cas") is None
    assert parse_frame("SI", protocol="cas") is None
    assert parse_frame("S  12PCS", protocol="cas") is None


def test_cas_eb_headless_shimadzu():
    """안정표시 없는 EB 프레임 — CBX-22KH 실물(2026-07-16 실측: '     13.0g ').

    안정 여부를 알 수 없으므로 stable 로 취급(PRINT/Auto Print 는 안정 시 출력이 기본).
    """
    real = parse_frame(b"      13.0g \r", protocol="cas")
    assert real == {"header": "ST", "stable": True, "overload": False, "value": 13.0, "unit": "g"}
    zero = parse_frame("      0.0g ", protocol="cas")
    assert zero["value"] == 0.0 and zero["stable"] is True
    neg = parse_frame("-186.65g", protocol="cas")
    assert neg["value"] == -186.65
    kg = parse_frame("  1.2345kg", protocol="cas")
    assert kg["value"] == 1234.5 and kg["unit"] == "g"
    ol = parse_frame("   OL g", protocol="cas")
    assert ol["overload"] is True
    # 단위 없는 임의 숫자·무게 아님(PCS)은 거부 — 오탐 방지
    assert parse_frame("13.0", protocol="cas") is None
    assert parse_frame("12PCS", protocol="cas") is None


# ── PRINT 푸시 이벤트 분배 (다중 저울 공용 EventBus) ─────────────
def _scale(name="GX", protocol="and"):
    bus = EventBus()
    return Scale({"name": name, "protocol": protocol}, bus, set()), bus


def test_print_push_becomes_event():
    s, bus = _scale()
    s._handle_frame(parse_frame("ST,+0004775.7   g"))
    s._handle_frame(parse_frame("ST,+0000181.0   g"))
    items, last = bus.after(0)
    assert [e["value"] for e in items] == [4775.7, 181.0]
    assert [e["source"] for e in items] == ["GX", "GX"]
    assert last == 2
    # after 커서 이후만
    items2, _ = bus.after(1)
    assert [e["value"] for e in items2] == [181.0]


def test_event_dedupe_same_value_within_window():
    """같은 저울·같은 값이 2초 안에 반복되면 중복 전송으로 무시."""
    now = [100.0]
    bus = EventBus(clock=lambda: now[0])
    s = Scale({"name": "XP", "protocol": "mt-sics"}, bus, set())
    frame = parse_frame(" 1 N 105.00 g", protocol="mt-sics")
    s._handle_frame(dict(frame))
    now[0] += 1.0
    s._handle_frame(dict(frame))       # 1초 뒤 같은 값 → 무시
    now[0] += 1.5
    s._handle_frame(dict(frame))       # 이전 무시 시점 기준 1.5초 → 여전히 무시(연속 스트림 억제)
    now[0] += 3.0
    s._handle_frame(dict(frame))       # 3초 경과 → 새 계량으로 인정
    items, last = bus.after(0)
    assert [e["value"] for e in items] == [105.0, 105.0]
    assert last == 2
    # 다른 값은 즉시 통과
    other = parse_frame(" 2 N 58.01 g", protocol="mt-sics")
    s._handle_frame(other)
    items2, _ = bus.after(0)
    assert [e["value"] for e in items2][-1] == 58.01


def test_two_scales_share_one_event_stream():
    """A&D + Mettler 두 저울의 PRINT 가 한 스트림으로 합쳐진다(전환 불필요)."""
    bus = EventBus()
    gx = Scale({"name": "GX", "protocol": "and"}, bus, set())
    xp = Scale({"name": "XP", "protocol": "mt-sics"}, bus, set())
    gx._handle_frame(parse_frame("ST,+0004775.7   g"))
    xp._handle_frame(parse_frame("S S     105.00 g", protocol="mt-sics"))
    items, last = bus.after(0)
    assert [(e["source"], e["value"]) for e in items] == [("GX", 4775.7), ("XP", 105.0)]
    assert last == 2


def test_unstable_or_overload_not_evented():
    s, bus = _scale()
    s._handle_frame(parse_frame("US,+0000012.3   g"))  # 측정 중
    s._handle_frame(parse_frame("OL,+9999999.9   g"))  # 과부하
    assert bus.after(0) == ([], 0)


def test_q_response_consumed_not_evented():
    """질의(/weight) 응답은 이벤트로 새지 않는다(이중 입력 방지)."""
    s, bus = _scale()
    s._expect_q = True
    frame = parse_frame("ST,+0000058.0   g")
    s._handle_frame(frame)
    assert bus.after(0) == ([], 0)           # 이벤트 아님
    assert s._q_result == frame              # 질의 응답으로 전달
    assert s._q_waiter.is_set()


def test_scale_entries_multi_and_legacy():
    multi = scale_entries({"scales": [
        {"protocol": "and", "port": "COM4"},
        {"name": "XP10002S", "protocol": "mt-sics", "port": "COM3", "yield_to": ["COMBINATION.exe"]},
    ]})
    assert [e["name"] for e in multi] == ["and", "XP10002S"]
    # 구 단일(평평한) 설정도 저울 1대로 해석 (하위 호환)
    legacy = scale_entries({"protocol": "and", "port": "COM4", "yield_to": []})
    assert len(legacy) == 1 and legacy[0]["port"] == "COM4"


# ── 허용 편차 검증(서버) ─────────────────────────────────────────
def _detail(name, theory, actual):
    return {"material_name": name, "theory_amount": theory, "actual_amount": actual}


def test_tolerance_within_005_passes():
    details = [
        _detail("A", 100.0, 100.05),   # 정확히 +0.05 → 허용
        _detail("B", 100.0, 99.95),    # -0.05 → 허용
        _detail("C", 100.0, 100.0),
    ]
    assert blend_service.weighing_tolerance_violations(details) == []


def test_tolerance_exceeded_flags_material():
    details = [
        _detail("A", 100.0, 100.06),   # +0.06 → 초과
        _detail("B", 100.0, 100.0),
        _detail("C", 50.0, 49.9),      # -0.10 → 초과
    ]
    assert blend_service.weighing_tolerance_violations(details) == ["A", "C"]


def test_tolerance_total_variance_unlimited():
    # 자재별로는 전부 ±0.05 이내 — 합계 편차(+0.20g)는 제한하지 않는다
    details = [_detail(f"M{i}", 100.0, 100.05) for i in range(4)]
    assert blend_service.weighing_tolerance_violations(details) == []


def test_tolerance_skips_missing_actual():
    details = [_detail("A", 100.0, None), _detail("B", None, 5.0)]
    assert blend_service.weighing_tolerance_violations(details) == []


# ── CAS 수신 전용 자동 전환 (질의 없는 저울 probe 오탐 방지) ────────
class _FakeSerial:
    """serial.Serial 대역 — 생성 호출 횟수/포트만 기록. deny 회수만큼 access-denied."""
    opens: list = []
    deny_remaining = 0

    def __init__(self, **kwargs):
        _FakeSerial.opens.append(kwargs)
        if _FakeSerial.deny_remaining > 0:
            _FakeSerial.deny_remaining -= 1
            raise PermissionError("could not open port 'COM3': Access is denied.")

    def close(self):
        pass


def _quiet_reader(scale):
    """리더 스레드만 끝내고 저울은 '살아 있는' 상태로 둔다 — 테스트가 connect 를 직접 부른다.

    (정지 표식을 켠 채 두면 connect 는 '꺼진 저울'로 보고 포트를 열지 않는다, 2026-12-08.)
    """
    scale._stop.set()
    scale._reader.join(timeout=2)
    scale._stop.clear()


def _make_cas_scale(monkeypatch, deny=0):
    import scale_agent.agent as agent
    fake = type("S", (), {"Serial": _FakeSerial})
    monkeypatch.setattr(agent, "serial", fake)
    scale = Scale({"protocol": "cas", "port": "COM3", "name": "카스"}, EventBus(), set())
    _quiet_reader(scale)
    _FakeSerial.opens = []          # 정지 후 카운터 리셋(생성 시 리더의 잔여 호출 배제)
    _FakeSerial.deny_remaining = deny
    return scale


def test_cas_fixed_port_uses_passive_single_open(monkeypatch):
    """CAS(질의 없음)+고정 포트 → 수신 전용으로 '한 번만' 연다(probe 반복 open/close 없음)."""
    scale = _make_cas_scale(monkeypatch)
    port = scale.connect()
    assert port == "COM3"
    assert len(_FakeSerial.opens) == 1  # 15조합 probe 가 아니라 단 1회 오픈
    assert scale._serial is not None


def test_cas_passive_retries_on_access_denied(monkeypatch):
    """access-denied 는 직전 핸들 해제 지연일 수 있어 짧게 재시도 후 붙는다."""
    scale = _make_cas_scale(monkeypatch, deny=2)  # 2회 거부 후 성공
    port = scale.connect()
    assert port == "COM3"
    assert len(_FakeSerial.opens) == 3  # 2회 실패 + 1회 성공


def test_cas_passive_gives_up_after_persistent_denial(monkeypatch):
    """계속 거부되면(실제 점유) None 반환 — 리더 루프가 나중에 자동 재시도."""
    scale = _make_cas_scale(monkeypatch, deny=99)
    assert scale.connect() is None
    assert scale._serial is None


# ── config.json 인코딩 ──────────────────────────────────────────
def _write_config(tmp_path, monkeypatch, text: str, encoding: str):
    path = tmp_path / "config.json"
    path.write_text(text, encoding=encoding)
    monkeypatch.setattr(scale_agent_module, "config_path", lambda: path)
    return path


CONFIG_TEXT = json.dumps(
    {"http_port": 8787, "scales": [{"name": "CAS-CBX", "protocol": "cas", "port": "COM3"}]}
)


def test_load_config_accepts_bom(tmp_path, monkeypatch):
    """메모장이 붙인 BOM(utf-8-sig)이 있어도 설정이 살아있어야 한다.

    BOM 때문에 파싱이 깨지면 조용히 기본값(protocol='and', port=None)으로 떨어져
    "cas 로 바꿨는데 로그엔 [and]" 사고가 난다(2026-07-13 현장).
    """
    _write_config(tmp_path, monkeypatch, CONFIG_TEXT, "utf-8-sig")
    entries = scale_entries(load_config())
    assert [e["protocol"] for e in entries] == ["cas"]
    assert [e["port"] for e in entries] == ["COM3"]


def test_load_config_plain_utf8(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, CONFIG_TEXT, "utf-8")
    entries = scale_entries(load_config())
    assert entries[0]["protocol"] == "cas"


# ── 수신 리더: CR/LF 딜리미터 ────────────────────────────────────
class _CRSerial:
    """CR 만 보내는 저울(시마즈 EB 기본 딜리미터) 모사."""

    def __init__(self, payload: bytes):
        self._data = payload
        self.in_waiting = len(payload)

    def read(self, n: int) -> bytes:
        chunk, self._data = self._data[:n], self._data[n:]
        self.in_waiting = len(self._data)
        return chunk


def _cas_scale_for_read():
    bus = EventBus()
    return Scale({"name": "CAS-CBX", "protocol": "cas", "port": "COM3"}, bus, set()), bus


def test_reader_splits_on_cr_only():
    """CR 만 오는 저울에서도 줄이 완성돼 PRINT 값이 이벤트로 올라간다.

    pyserial readline() 은 LF 만 자르므로 예전엔 값이 넘어오지 않았다(2026-07-13 현장).
    """
    scale, bus = _cas_scale_for_read()
    ser = _CRSerial(b"S  123.45g\rS  -18.60g\r")
    for line in scale._read_lines(ser):
        scale._consume_line(line)
    items, _ = bus.after(0)
    assert [e["value"] for e in items] == [123.45, -18.6]


def test_reader_splits_on_crlf_and_lf():
    scale, bus = _cas_scale_for_read()
    ser = _CRSerial(b"S  10.00g\r\nS  20.00g\n")
    for line in scale._read_lines(ser):
        scale._consume_line(line)
    items, _ = bus.after(0)
    assert [e["value"] for e in items] == [10.0, 20.0]


def test_unstable_frame_is_logged_and_not_pushed(monkeypatch):
    """불안정(U) 프레임은 이벤트로 올리지 않되, 조용히 버리지 않고 로그에 남긴다."""
    logged: list[str] = []
    monkeypatch.setattr(scale_agent_module, "log", lambda m: logged.append(m))
    scale, bus = _cas_scale_for_read()
    scale._consume_line(b"U  123.45g")
    items, _ = bus.after(0)
    assert items == []
    assert any("사용하지 않음" in m for m in logged)


# ── 리포트 출력 무시 + 단일 인스턴스 (2026-08-01 운용 로그 회귀) ──────────
def test_adjustment_report_ignored_without_warning(monkeypatch):
    """저울 자동 교정 리포트(METTLER 헤더·날짜·SNR)는 '해석 불가' 경고를 만들지 않는다.

    2026-08-01 09:02 실측: 교정 리포트 6줄이 전부 '수신(해석 불가)'로 남아
    진짜 포맷 문제와 구분되지 않았다. 키워드 줄이 5초 창을 열어 키워드 없는
    후속 줄(날짜, SNR 값)까지 함께 삼킨다.
    """
    logged: list[str] = []
    monkeypatch.setattr(scale_agent_module, "log", lambda m: logged.append(m))
    s, bus = _scale(name="XP", protocol="mt-sics")
    for line in (
        b"- Internal adjustment --",
        b"1.Aug 2026          9:00",
        b"METTLER TOLEDO",
        b"Balance Type   XP10002SV",
        b"WeighBridge SNR:",
        b"              B212787422",
    ):
        s._consume_line(line)
    assert not any("해석 불가" in m for m in logged)
    assert sum("리포트 출력" in m for m in logged) == 1  # 블록당 안내 1회
    items, _ = bus.after(0)
    assert items == []  # 리포트는 이벤트가 아니다


def test_genuine_garbage_still_logged(monkeypatch):
    """리포트 창 밖의 진짜 미지 포맷은 계속 원본이 로그에 남아야 한다(파서 보강 근거)."""
    logged: list[str] = []
    monkeypatch.setattr(scale_agent_module, "log", lambda m: logged.append(m))
    s, _ = _scale(name="XP", protocol="mt-sics")
    s._consume_line(b"@@UNKNOWN 12 34")
    assert any("해석 불가" in m for m in logged)


def test_accepted_push_is_logged(monkeypatch):
    """PRINT 푸시가 채택되면 값이 로그에 남는다 — 중복(dedupe)은 로그도 없다."""
    logged: list[str] = []
    monkeypatch.setattr(scale_agent_module, "log", lambda m: logged.append(m))
    now = [100.0]
    bus = EventBus(clock=lambda: now[0])
    s = Scale({"name": "XP", "protocol": "mt-sics"}, bus, set())
    frame = parse_frame(" 1 N 105.00 g", protocol="mt-sics")
    s._handle_frame(dict(frame))
    s._handle_frame(dict(frame))  # DEDUPE_SECONDS 안 → push 거절 → 로그 없음
    assert sum("수신: 105.0" in m for m in logged) == 1


def test_single_instance_lock_blocks_second_acquire():
    """같은 이름의 mutex 를 두 번 잡으면 두 번째는 None (중복 기동 차단)."""
    import sys as _sys

    if _sys.platform != "win32":
        assert scale_agent_module.acquire_single_instance_lock() is not None
        return
    import ctypes

    first = scale_agent_module.acquire_single_instance_lock()
    assert first is not None
    try:
        assert scale_agent_module.acquire_single_instance_lock() is None
    finally:
        ctypes.windll.kernel32.CloseHandle(first)



# ── "간혹 안 된다, 껐다 켜면 된다" 검토(2026-12-08) ─────────────────
def test_connect_after_close_does_not_hold_port(monkeypatch):
    """끄기(close) 뒤 끝난 연결 시도가 포트를 쥔 채 남으면, 다시 켜도 '사용 중'으로 못 붙었다."""
    scale = _make_cas_scale(monkeypatch)
    scale.close()
    assert scale.connect() is None
    assert scale._serial is None
    assert _FakeSerial.opens == []


def test_connect_is_serialized_and_idempotent(monkeypatch):
    """이미 붙어 있으면 다시 열지 않는다(리더 재연결과 '다시 연결'이 겹쳐도 한 번만 연다)."""
    scale = _make_cas_scale(monkeypatch)
    assert scale.connect() == "COM3"
    assert scale.connect() == "COM3"
    assert len(_FakeSerial.opens) == 1


def test_reader_loop_survives_unexpected_error(monkeypatch):
    """리더 루프 안의 예외가 스레드를 끝내면 앱을 다시 켤 때까지 저울이 죽는다."""
    import scale_agent.agent as agent
    calls = []

    def boom(self):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("unexpected")
        self._stop.set()

    monkeypatch.setattr(agent.Scale, "_reader_step", boom)
    monkeypatch.setattr(agent.time, "sleep", lambda s: None)
    scale = Scale({"protocol": "cas", "port": "COM3", "name": "카스"}, EventBus(), set())
    scale._reader.join(timeout=2)
    assert len(calls) == 2, "첫 예외 뒤에도 루프가 계속 돌아야 한다"


def test_port_missing_twice_drops_connection(monkeypatch):
    """USB 변환기를 뽑았다 꽂아 낡은 연결만 남으면 읽기 오류 없이 영영 조용했다."""
    import scale_agent.agent as agent
    scale = _make_cas_scale(monkeypatch)
    assert scale.connect() == "COM3"
    monkeypatch.setattr(agent, "list_ports", type("L", (), {"comports": staticmethod(lambda: [])}))
    scale._last_presence_check = 0
    scale._check_port_present()
    assert scale.port == "COM3", "한 번 없다고 바로 놓지 않는다(목록 일시 누락 대비)"
    scale._last_presence_check = 0
    scale._check_port_present()
    assert scale.port is None and scale._serial is None


def test_port_present_keeps_connection(monkeypatch):
    import scale_agent.agent as agent
    scale = _make_cas_scale(monkeypatch)
    scale.connect()
    dev = type("P", (), {"device": "COM3"})()
    monkeypatch.setattr(agent, "list_ports", type("L", (), {"comports": staticmethod(lambda: [dev])}))
    for _ in range(3):
        scale._last_presence_check = 0
        scale._check_port_present()
    assert scale.port == "COM3"



def _missing_twice(scale):
    for _ in range(2):
        scale._last_presence_check = 0
        scale._check_port_present()


def test_unlisted_port_that_reopens_turns_presence_check_off(monkeypatch):
    """장치 목록에 안 잡히는 변환기 드라이버면 20초마다 멀쩡한 연결을 놓았다.
    놓은 포트가 그대로 다시 열리는데도 목록에 없으면 그 저울은 확인을 끈다."""
    import scale_agent.agent as agent
    scale = _make_cas_scale(monkeypatch)
    scale.connect()
    monkeypatch.setattr(agent, "list_ports", type("L", (), {"comports": staticmethod(lambda: [])}))
    _missing_twice(scale)
    assert scale.port is None
    assert scale.connect() == "COM3"
    assert scale._presence_check_off
    _missing_twice(scale)
    assert scale.port == "COM3", "확인을 끈 뒤엔 더 놓지 않는다"
    assert scale.recent_drops() == 1


def test_port_that_comes_back_listed_keeps_presence_check(monkeypatch):
    """진짜로 뽑았다 꽂은 경우(다시 목록에 나타남)는 확인을 계속한다."""
    import scale_agent.agent as agent
    scale = _make_cas_scale(monkeypatch)
    scale.connect()
    listed = []
    dev = type("P", (), {"device": "COM3"})()
    monkeypatch.setattr(agent, "list_ports", type("L", (), {"comports": staticmethod(lambda: list(listed))}))
    _missing_twice(scale)
    listed.append(dev)
    assert scale.connect() == "COM3"
    assert not scale._presence_check_off


def test_recent_drops_counts_only_window():
    scale = Scale.__new__(Scale)
    from collections import deque
    scale.drop_times = deque([50.0, 500.0, 650.0, 690.0], maxlen=20)
    assert scale.recent_drops(600, now=700.0) == 3


def test_events_carry_time_boot_and_status():
    """배합 화면이 재시작(boot)·오래된 PRINT(at)·연결 상태(ok)를 /events 하나로 안다."""
    import io as _io
    from scale_agent.agent import build_handler

    bus = EventBus(clock=lambda: 1000.0)
    bus.push({"stable": True, "value": 12.5, "unit": "g"}, "cas")
    other = EventBus()
    assert bus.boot and other.boot and bus.boot != other.boot
    scale = type("S", (), {"port": "COM3", "name": "cas", "yielding": False, "_rx_total": 3, "_rx_last": 0.0})()
    handler_cls = build_handler([scale], bus)
    sent = {}

    class H(handler_cls):
        def __init__(self, path):
            self.path = path

        def _send(self, status, payload):
            sent["status"], sent["payload"] = status, payload

    H("/events?after=0").do_GET()
    payload = sent["payload"]
    assert payload["ok"] is True and payload["boot"] == bus.boot
    assert payload["items"][0]["at"] == 1000.0
    H("/health").do_GET()
    assert sent["payload"]["boot"] == bus.boot


def test_exclusive_server_refuses_second_listener():
    """같은 포트에 서버 둘이 뜨면 브라우저가 둘 중 아무 데로 붙어 '될 때도 안 될 때도' 있다."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from scale_agent.agent import ExclusiveHTTPServer

    first = ExclusiveHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    try:
        port = first.server_address[1]
        with pytest.raises(OSError):
            ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
        with pytest.raises(OSError):
            ExclusiveHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    finally:
        first.server_close()


def test_flat_config_keeps_passive_flag(tmp_path, monkeypatch):
    """단일 설정 형식의 "passive": true 가 '모르는 항목'으로 버려지던 결함(2026-12-08)."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"protocol": "mt-sics", "port": "COM5", "passive": True}), encoding="utf-8")
    monkeypatch.setattr(scale_agent_module, "config_path", lambda: path)
    logged = []
    monkeypatch.setattr(scale_agent_module, "log", lambda m: logged.append(m))
    entry = scale_entries(load_config())[0]
    assert entry["passive"] is True
    assert not any("모르는 항목" in m for m in logged)


def test_probe_failure_log_not_repeated(monkeypatch):
    """질의형 저울이 꺼져 있으면 3초마다 같은 실패 줄이 쌓였다 — 바뀔 때만 남긴다."""
    logged = []
    monkeypatch.setattr(scale_agent_module, "log", lambda m: logged.append(m))
    scale = Scale({"protocol": "and", "port": "COM9", "name": "GX"}, EventBus(), set())
    _quiet_reader(scale)
    for _ in range(3):
        scale._log_fail("[GX] COM9 열림, 그러나 응답 없음")
    assert len(logged) == 1
    scale._log_fail("[GX] COM9 열기 실패 — 다른 프로그램이 포트 사용 중입니다.")
    assert len(logged) == 2
