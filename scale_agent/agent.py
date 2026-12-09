"""IRMS 저울 로컬 에이전트 — A&D 저울(GX-10202M 등)을 웹 화면에 연결.

⚠️ 단독 배포 금지 — 「IRMS 현장 도우미」(tray_client, IRMS-Notice)에 통합됨.
현장 배포는 현장 도우미 설치 파일(tray_client/build → Output/IRMS-Notice-Setup-*.exe)
하나로 하고, 이 모듈은 그 앱이 임포트하는 **라이브러리**(파서·Scale·EventBus·HTTP 핸들러)
+ 개발용 단독 실행체로만 유지된다. 현장 도우미는 부팅 시 구 IRMS-Scale 자동 실행
항목을 청소하므로, 이 파일의 main() 은 자동 실행을 스스로 등록하지 않는다.

현장 PC에서 실행하면 RS-232C(또는 USB-시리얼)로 저울을 읽고, 로컬 HTTP
(127.0.0.1:8787)로 현재 무게를 내어준다. 배합 화면(blend.js)이 이 주소를
호출해 실제량 칸을 자동으로 채운다. 브라우저 페이지는 서버(192.168.x)에
있어도 fetch 대상이 같은 PC 의 127.0.0.1 이므로 저울은 로컬에서 읽힌다.

- GET /health  → {"ok": true, "port": "COM3"}
- GET /weight  → {"stable": true, "value": 4775.7, "unit": "g", "header": "ST"}

A&D 표준 포맷: "ST,+0004775.7   g" (ST=안정, US=불안정, OL=과부하, QT=개수).
질의는 'Q' 명령(즉시 1건 응답). 공장 기본 통신값 2400bps/7bit/EVEN/1stop —
저울 설정(bASFnc)을 바꿨다면 config.json 에서 맞춘다.

지원 프로토콜(config 의 "protocol"): "and"(A&D) | "mt-sics"(Mettler) |
"cas"(카스 CBX/CBL 등, "ST,+00123.45 g" 또는 "ST,GS,+00123.45 g"). 카스 기본
통신값 9600/8/N/1 — 저울 RS-232C 설정이 다르면 config 에서 baudrate 등을 덮는다.

설정: %APPDATA%\\IRMS-Scale\\config.json (첫 실행 시 자동 생성)
    {"port": null, "baudrate": 2400, "bytesize": 7, "parity": "E",
     "stopbits": 1, "http_port": 8787}
    port 가 null 이면 COM 포트를 훑어 응답하는 저울을 자동 탐지한다.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import uuid
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Windows 콘솔(cp949)에서 특수문자로 죽지 않도록 출력 인코딩 방어
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):  # pragma: no cover
        pass

try:
    import serial  # pyserial
    from serial.tools import list_ports
except ImportError:  # pragma: no cover - 테스트 환경엔 pyserial 이 없어도 된다
    serial = None
    list_ports = None

APP_NAME = "IRMS-Scale"
DEFAULT_CONFIG = {
    "port": None,          # null = 자동 탐지
    "protocol": "and",     # "and"(A&D GX 등) | "mt-sics"(Mettler XP 등) | "cas"(카스 CBX 등)
    "baudrate": None,      # null = 프로토콜 기본값 사용
    "bytesize": None,
    "parity": None,
    "stopbits": None,
    "http_port": 8787,
    # 이 프로세스들이 실행 중이면 포트를 양보(자동 해제), 종료되면 자동 재연결.
    # 예: ["LabX.exe", "BalanceLink.exe"] — 같은 저울을 쓰는 기존 프로그램 exe 이름.
    "yield_to": [],
    # 질의 없이 PRINT 만 받는 수신 전용 모드. null 이면 프로토콜로 정한다(CAS+포트 지정이면 자동).
    # Mettler 를 '프린터' 출력으로 설정해 SI 질의에 답하지 않는 경우 true 로 둔다.
    # (2026-12-08: 이 키가 기본값 목록에 없어 단일 설정 형식에선 '모르는 항목'으로 버려졌다.)
    "passive": None,
}

# 프로토콜별 통신 기본값 + 질의 명령 (config 에서 개별 항목을 지정하면 그 값이 우선)
PROTOCOL_PRESETS = {
    "and": {"baudrate": 2400, "bytesize": 7, "parity": "E", "stopbits": 1, "query": b"Q\r\n"},
    "mt-sics": {"baudrate": 9600, "bytesize": 8, "parity": "N", "stopbits": 1, "query": b"SI\r\n"},
    # CAS(카스) CBX/CBL 정밀 저울 등 — PRINT 키 푸시 위주. 능동 질의는 안 보냄(빈 query).
    # 저울 설정이 2400 이면 config 의 baudrate 로 덮어쓰면 된다.
    "cas": {"baudrate": 9600, "bytesize": 8, "parity": "N", "stopbits": 1, "query": b""},
}


def resolve_comm(config: dict) -> dict:
    """프로토콜 프리셋 + config 오버라이드를 합친 실제 통신 파라미터."""
    preset = PROTOCOL_PRESETS.get(str(config.get("protocol") or "and"), PROTOCOL_PRESETS["and"])
    return {
        "baudrate": config.get("baudrate") or preset["baudrate"],
        "bytesize": config.get("bytesize") or preset["bytesize"],
        "parity": config.get("parity") or preset["parity"],
        "stopbits": config.get("stopbits") or preset["stopbits"],
        "query": preset["query"],
    }


# ── 프레임 파서 (순수 함수 — 단위 테스트 대상) ────────────────────
def _parse_and(text: str) -> dict | None:
    """A&D 표준 포맷: "ST,+0004775.7   g" (ST=안정, US=불안정, OL=과부하)."""
    if len(text) < 4 or text[2] != ",":
        return None
    header = text[:2].upper()
    if header not in ("ST", "US", "OL", "QT", "WT"):
        return None
    body = text[3:].strip()
    # 값과 단위 분리: "+0004775.7   g" / "4775.7g"
    unit = ""
    number = body
    for i in range(len(body) - 1, -1, -1):
        ch = body[i]
        if ch.isdigit() or ch in "+-.":
            number = body[: i + 1].strip()
            unit = body[i + 1:].strip()
            break
    try:
        value = float(number)
    except ValueError:
        return None
    # 단위 환산 — _parse_cas_eb 와 동일 규칙. 저울이 kg/mg 으로 설정된 채 PRINT 하면
    # 소비자(blend.js/blend_continuous.js)는 unit 을 안 보고 값만 g 로 쓰므로, 여기를
    # 안 거치면 kg 4.7757 이 4775.7g 이 아닌 4.7757g 으로 1/1000 과소 기록된다.
    unit = (unit or "g").lower()
    if unit == "kg":
        value, unit = value * 1000, "g"
    elif unit == "mg":
        value, unit = value / 1000, "g"
    if unit != "g":
        return None  # lb·PCS·% 등 무게 단위가 아니면 g 로 받지 않는다(과소 기록 방지)
    return {
        "header": header,
        "stable": header in ("ST", "QT", "WT"),
        "overload": header == "OL",
        "value": value,
        "unit": unit,
    }


def _parse_sics(text: str) -> dict | None:
    """Mettler MT-SICS 포맷: "S S     105.00 g" (S S=안정, S D=동적/불안정,
    S +/- = 과부하/부족, S I = 명령 처리 불가 — 무시).

    PRINT(전송) 키의 인쇄 템플릿 출력도 허용:
      "N      105.00 g" (순중량 줄) / "105.00 g" (값+단위만)
    """
    tokens = text.split()
    if not tokens:
        return None
    if tokens[0] == "S":
        if len(tokens) >= 2 and tokens[1] in ("+", "-"):
            return {"header": "OL", "stable": False, "overload": True, "value": 0.0, "unit": "g"}
        if len(tokens) >= 3 and tokens[1] in ("S", "D"):
            try:
                value = float(tokens[2])
            except ValueError:
                return None
            # 단위 환산 — _parse_cas_eb 와 동일 규칙. 아래 인쇄 템플릿 분기와 달리 이 안정
            # 프레임 분기는 tokens[3] 을 단위로 그대로 내보내 변환을 건너뛰었었다 — 저울이
            # kg 으로 설정되면 g 기록에 1/1000 로 과소 저장된다.
            unit = (tokens[3] if len(tokens) > 3 else "g").lower()
            if unit == "kg":
                value, unit = value * 1000, "g"
            elif unit == "mg":
                value, unit = value / 1000, "g"
            if unit != "g":
                return None  # lb 등 무게 단위가 아니면 g 로 받지 않는다(과소 기록 방지)
            return {
                "header": "ST" if tokens[1] == "S" else "US",
                "stable": tokens[1] == "S",
                "overload": False,
                "value": value,
                "unit": unit,
            }
        return None
    # 인쇄 템플릿(수신 전용 모드): 마지막이 단위, 그 앞이 값, 나머지 앞부분은
    # 순번/N(순중량) 표기만 허용. 실측 예(XP10002S): " 1    N    -4544.27 g"
    # G(총중량)/T(용기) 줄은 오탐 방지를 위해 계속 무시.
    units = ("g", "kg", "mg")
    if len(tokens) < 2 or tokens[-1] not in units:
        return None
    prefix = tokens[:-2]
    if not all(t == "N" or t.isdigit() for t in prefix):
        return None
    try:
        value = float(tokens[-2])
    except ValueError:
        return None
    unit = tokens[-1]
    if unit == "kg":
        value, unit = value * 1000, "g"
    elif unit == "mg":
        value, unit = value / 1000, "g"
    return {"header": "ST", "stable": True, "overload": False, "value": value, "unit": unit}


def _parse_cas(text: str) -> dict | None:
    """CAS(카스) RS-232C 포맷 — 두 계열을 함께 처리.

    1) 콤마 구분(구형 CAS 프로토콜):
      "ST,+00123.45 g"          상태,부호+값 단위
      "ST,GS,+00123.45 g"       상태, GS(총중량)/NT(순중량)/TR(용기) 중간 필드 포함
      "US,-0012.3 kg"           불안정, kg → g 환산
      상태: ST=안정, US=불안정, OL=과부하. GS/NT/TR·G/N/T 중간 필드는 건너뛴다.
    2) 시마즈 EB type(CBX/CUX 계열 — CBX-22KH 실물, 콤마 없음):
      "S  123.45g" / "U  123.45g" / "S-186.65g"
      1문자 안정표시(S=안정/U=불안정) + 부호(양수는 공백) + 우측정렬 값 + 단위.
    """
    if "," not in text:
        return _parse_cas_eb(text)
    segs = [p.strip() for p in text.split(",")]
    if len(segs) < 2:
        return None
    header = segs[0].upper()
    if header not in ("ST", "US", "OL"):
        return None
    if header == "OL":
        return {"header": "OL", "stable": False, "overload": True, "value": 0.0, "unit": "g"}
    # 중량 종류 표기(GS/NT/TR/G/N/T)와 빈 조각을 제외하고 값+단위만 모은다.
    type_tokens = {"GS", "NT", "TR", "G", "N", "T"}
    value_segs = [s for s in segs[1:] if s and s.upper() not in type_tokens]
    if not value_segs:
        return None
    body = " ".join(value_segs)  # "+00123.45 g" 또는 "+  123.45" "g"
    # 뒤에서부터 마지막 숫자까지가 값, 그 뒤가 단위
    unit = ""
    number = body
    for i in range(len(body) - 1, -1, -1):
        ch = body[i]
        if ch.isdigit() or ch in "+-.":
            number = body[: i + 1]
            unit = body[i + 1:].strip()
            break
    number = number.replace(" ", "")
    try:
        value = float(number)
    except ValueError:
        return None
    unit = unit or "g"
    if unit == "kg":
        value, unit = value * 1000, "g"
    elif unit == "mg":
        value, unit = value / 1000, "g"
    return {
        "header": header,
        "stable": header == "ST",
        "overload": False,
        "value": value,
        "unit": unit,
    }


def _parse_cas_eb(text: str) -> dict | None:
    """시마즈 EB type — 1문자 안정표시 + 부호 + 값 + 단위(g/kg/mg).

    CBX-22KH 실물(2026-07-16 실측)은 안정표시 없이 "     13.0g " 형태로 보낸다 —
    헤더가 S/U 가 아니면 헤더 없는 EB 프레임으로 재시도한다. 안정 여부를 알 수 없으므로
    stable 로 취급하되(PRINT/Auto Print 는 안정 시 출력이 기본 동작), 잘못 눌린 값은
    서버의 자재별 허용 편차 검사가 최종 방어선이 된다.
    """
    header = text[:1].upper()
    if header not in ("S", "U"):
        return _parse_eb_headless(text)
    body = text[1:]
    if not body.strip():
        return None
    # 과부하: 값 자리에 OL 표기(숫자 없음)
    if "OL" in body.upper() and not any(ch.isdigit() for ch in body):
        return {"header": "OL", "stable": False, "overload": True, "value": 0.0, "unit": "g"}
    unit = ""
    number = body
    for i in range(len(body) - 1, -1, -1):
        ch = body[i]
        if ch.isdigit() or ch in "+-.":
            number = body[: i + 1]
            unit = body[i + 1:].strip()
            break
    number = number.replace(" ", "")
    try:
        value = float(number)
    except ValueError:
        return None
    unit = (unit or "g").lower()
    if unit == "kg":
        value, unit = value * 1000, "g"
    elif unit == "mg":
        value, unit = value / 1000, "g"
    if unit != "g":
        return None  # 개수(PCS)·퍼센트 등 무게 아님 → 무시
    return {
        "header": "ST" if header == "S" else "US",
        "stable": header == "S",
        "overload": False,
        "value": value,
        "unit": unit,
    }


def _parse_eb_headless(text: str) -> dict | None:
    """안정표시 없는 EB 프레임("     13.0g " / "-186.65g" / "OL g") — CBX-22KH 실물 포맷.

    숫자+단위(g/kg/mg)로 끝나는 프레임만 무게로 인정한다. 콤마 포맷(A&D/CAS 구형)은
    _parse_cas 의 콤마 분기가 먼저 가로채므로 여기 도달하지 않는다.
    """
    body = text.strip()
    if not body:
        return None
    # 과부하: 값 자리에 OL 표기(숫자 없음)
    if "OL" in body.upper() and not any(ch.isdigit() for ch in body):
        return {"header": "OL", "stable": False, "overload": True, "value": 0.0, "unit": "g"}
    unit = ""
    number = body
    for i in range(len(body) - 1, -1, -1):
        ch = body[i]
        if ch.isdigit() or ch in "+-.":
            number = body[: i + 1]
            unit = body[i + 1:].strip()
            break
    number = number.replace(" ", "")
    try:
        value = float(number)
    except ValueError:
        return None
    unit = (unit or "").lower()
    if unit == "kg":
        value, unit = value * 1000, "g"
    elif unit == "mg":
        value, unit = value / 1000, "g"
    if unit != "g":
        return None  # 단위 없는 임의 숫자·개수(PCS) 등은 무게로 받지 않는다(오탐 방지)
    return {"header": "ST", "stable": True, "overload": False, "value": value, "unit": "g"}


def parse_frame(raw: str | bytes, protocol: str = "and") -> dict | None:
    """저울 한 줄 응답 해석. 해석 불가 시 None."""
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("ascii", errors="ignore")
        except Exception:  # noqa: BLE001
            return None
    text = raw.strip()
    if not text:
        return None
    if protocol == "mt-sics":
        return _parse_sics(text)
    if protocol == "cas":
        return _parse_cas(text)
    return _parse_and(text)


# ── 설정 ─────────────────────────────────────────────────────────
# 저울이 스스로 찍는 리포트 출력(자동 내부 교정, 기기 정보 헤더) 키워드.
# 실측 예(XP10002S, 2026-08-01 09:02): "- Internal adjustment --", "METTLER TOLEDO",
# "Balance Type   XP10002SV", "WeighBridge SNR:" — 무게가 아니므로 해석 실패 경고 대상이 아니다.
_REPORT_NOISE_KEYWORDS = (
    "internal adjustment",
    "mettler",
    "toledo",
    "balance type",
    "weighbridge",
    "terminal",
    "snr",
    "temperature",
)


def _is_report_noise(text: str) -> bool:
    """저울 리포트 출력 줄 판별 — 키워드 매칭 + 구분선(───) 인식."""
    t = text.strip().lower()
    if not t:
        return False
    if set(t) <= {"-", "=", " ", "."}:  # 리포트 구분선
        return True
    return any(k in t for k in _REPORT_NOISE_KEYWORDS)


def config_path() -> Path:
    base = os.getenv("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    directory = Path(base) / APP_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "config.json"


def load_config() -> dict:
    path = config_path()
    if not path.exists():
        path.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
        return dict(DEFAULT_CONFIG)
    try:
        # utf-8-sig: 메모장이 저장한 BOM(EF BB BF)을 허용한다. utf-8 로 읽으면 BOM 이
        # 남아 json 파싱이 깨지고, 조용히 기본값(protocol="and", port=None)으로 되돌아가
        # "설정을 고쳤는데 반영이 안 된다"로 나타난다(2026-07-13 현장 사고).
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError) as exc:
        # 조용히 기본값으로 떨어지지 않도록 원인을 남긴다.
        log(f"config.json 을 읽지 못해 기본 설정으로 실행합니다 — {exc}")
        return dict(DEFAULT_CONFIG)
    merged = dict(DEFAULT_CONFIG)
    known = set(DEFAULT_CONFIG) | {"scales"}
    merged.update({k: v for k, v in raw.items() if k in known})
    # 모르는 키(오타 등)는 조용히 버려진다 — "고쳤는데 반영이 안 된다"의 흔한 원인이라 로그로 알린다.
    # 예: "scale"(s 빠짐), "Protocol"(대문자) → 기본값(protocol="and")으로 실행됨.
    unknown = [k for k in raw if k not in known]
    if unknown:
        log(f"config.json 의 모르는 항목은 무시했습니다: {', '.join(unknown)} (사용 가능: {', '.join(sorted(known))})")
    return merged


def scale_entries(config: dict) -> list[dict]:
    """설정에서 저울 목록을 추출. 여러 대를 동시에 연결할 수 있다.

    - "scales": [{...}, {...}] 형식이면 그대로 (저울별 name/protocol/port/yield_to)
    - 없으면 구 단일 설정(평평한 키)을 저울 1대로 해석 (하위 호환)
    """
    entries = config.get("scales")
    if isinstance(entries, list) and entries:
        out = []
        for i, e in enumerate(entries):
            if not isinstance(e, dict):
                continue
            entry = dict(e)
            entry.setdefault("name", entry.get("protocol") or f"저울{i + 1}")
            out.append(entry)
        if out:
            return out
    single = {k: config.get(k) for k in ("port", "protocol", "baudrate", "bytesize", "parity", "stopbits", "yield_to", "passive")}
    single["name"] = str(config.get("protocol") or "저울1")
    return [single]


def log_applied_config(entries: list[dict]) -> None:
    """실제로 적용된 저울 설정을 로그에 남긴다 — 설정 파일이 반영됐는지 눈으로 확인하는 용도.

    설정을 고쳐도 (BOM·오타·구조 오류로) 조용히 기본값으로 떨어지는 일이 반복돼,
    "무엇이 적용됐는지"를 매 시작마다 찍는다.
    """
    for e in entries:
        comm = resolve_comm(e)
        log(
            f"설정 적용: 이름={e.get('name')} · 프로토콜={e.get('protocol') or 'and(기본값)'}"
            f" · 포트={e.get('port') or '자동탐지'}"
            f" · 통신={comm['baudrate']}/{comm['bytesize']}/{comm['parity']}/{comm['stopbits']}"
            f"  (설정 파일: {config_path()})"
        )


# ── 이벤트 버스: 여러 저울의 PRINT 푸시를 하나의 스트림으로 ──────
class EventBus:
    # 같은 저울이 같은 값을 이 시간(초) 안에 다시 보내면 중복 전송으로 보고 무시
    # (일부 설정은 PRINT 1회에 같은 줄을 두 번 내보내거나 짧게 반복 출력함)
    DEDUPE_SECONDS = 2.0

    def __init__(self, clock=time.time) -> None:
        self._events: deque = deque(maxlen=100)
        self._seq = 0
        self._lock = threading.Lock()
        self._clock = clock
        self._last: tuple[str, float, float] | None = None  # (source, value, at)
        # 시작할 때마다 바뀌는 표식. 다시 시작하면 이벤트 번호가 1부터 다시 매겨지는데,
        # 배합 화면은 이 표식이 바뀐 걸 보고 커서를 되돌린다(종전엔 옛 커서보다 작은
        # 번호의 PRINT 를 못 보고 지나쳤다, 2026-12-08).
        self.boot = uuid.uuid4().hex[:12]

    def push(self, frame: dict, source: str) -> bool:
        """이벤트 적재. 중복(같은 저울·같은 값·짧은 간격)으로 버려지면 False."""
        with self._lock:
            now = self._clock()
            if self._last is not None:
                last_source, last_value, last_at = self._last
                if (
                    last_source == source
                    and last_value == frame.get("value")
                    and now - last_at < self.DEDUPE_SECONDS
                ):
                    self._last = (source, last_value, now)
                    return False
            self._last = (source, float(frame.get("value") or 0.0), now)
            self._seq += 1
            # at: 받은 시각(초). 배합 화면이 연결이 끊겼던 사이의 오래된 PRINT 를
            # 늦게 넣지 않도록 거른다(같은 PC 의 시계라 비교할 수 있다).
            self._events.append({**frame, "id": self._seq, "source": source, "at": now})
            return True

    def after(self, after_id: int) -> tuple[list[dict], int]:
        with self._lock:
            return [e for e in self._events if e["id"] > after_id], self._seq


# ── 저울 통신 ─────────────────────────────────────────────────────
# 상시 수신 구조: 저울마다 리더 스레드가 포트를 계속 읽는다. 프레임은
# 두 갈래 — (a) 질의(/weight) 응답, (b) 저울 PRINT 키 푸시. 푸시된
# 안정값은 공용 EventBus 에 쌓이고, 배합 화면이 /events 를 폴링해
# 실제량 칸에 자동 입력한다. 여러 저울(A&D + Mettler 등)을 동시에
# 연결할 수 있고, 어느 저울에서 PRINT 를 눌러도 같은 흐름으로 들어간다.
class Scale:
    def __init__(self, entry: dict, bus: EventBus, taken_ports: set) -> None:
        self._config = entry
        self._bus = bus
        self._taken = taken_ports  # 다른 저울이 점유한 포트(자동탐지 중복 방지)
        self._comm = resolve_comm(entry)
        self._protocol = str(entry.get("protocol") or "and")
        self.name = str(entry.get("name") or self._protocol)
        self._write_lock = threading.Lock()
        self._serial = None  # serial.Serial | None
        self.port: str | None = None
        # 기존 프로그램(yield_to)에 포트를 양보 중인가
        self.yielding = False
        # 최초 연결 실패 시 1회 수신 감청(포맷 판독용) 수행 여부
        self._sniffed = False
        # 연결 실패 로그를 상태가 바뀔 때만 남기기 위한 플래그(3초 재연결 스팸 방지)
        self._conn_error_logged = False
        # 리더가 해석 못 한 수신 라인 로깅 횟수(세션당 상한)
        self._unparsed_logged = 0
        self._dropped_logged = 0
        self._report_noise_until = 0.0  # 리포트 출력 블록(교정 등) 억제 창 끝 시각
        self._rx_buffer = b""
        self._rx_last = 0.0
        self._rx_total = 0  # 연결 후 수신한 총 바이트 — /health 진단(0 이면 케이블/설정 문제)
        # 연결 시도는 한 번에 하나만. 리더의 3초 재연결과 '다시 연결'(트레이·설정 창)이
        # 겹치면 같은 포트를 두 번 열다 한쪽이 '사용 중'으로 실패했다.
        self._connect_lock = threading.Lock()
        self._missing_checks = 0     # 포트가 장치 목록에서 사라진 연속 확인 횟수
        self._last_fail_log = ""     # 질의형 연결 실패 로그 — 같은 문장은 3초마다 되풀이하지 않는다
        self._last_presence_check = 0.0
        # 장치 목록 확인이 이 PC 에서 믿을 만한가. 목록에 안 잡히는 USB 변환기 드라이버면
        # 멀쩡한 연결을 20초마다 놓게 된다 — 한 번 겪으면 이 저울은 확인을 끈다.
        self._presence_check_off = False
        self._missing_drop_port: str | None = None  # 목록에서 사라져 놓은 포트(재연결 때 판정)
        # 실제로 끊긴 시각들(끄기·양보 제외). 트레이가 '자주 끊김' 알림에 쓴다.
        self.drop_times: deque = deque(maxlen=20)
        # 질의 대기자
        self._expect_q = False
        self._q_result: dict | None = None
        self._q_waiter = threading.Event()
        self._stop = threading.Event()
        self._reader = threading.Thread(
            target=self._reader_loop, name=f"scale-reader-{self.name}", daemon=True
        )
        self._reader.start()
        if entry.get("yield_to"):
            threading.Thread(
                target=self._yield_watcher, name=f"scale-yield-{self.name}", daemon=True
            ).start()

    def _open(self, port: str):
        return serial.Serial(
            port=port,
            baudrate=int(self._comm["baudrate"]),
            bytesize=int(self._comm["bytesize"]),
            parity=str(self._comm["parity"]),
            stopbits=int(self._comm["stopbits"]),
            timeout=0.5,
            write_timeout=1.2,
        )

    def _comm_candidates(self) -> list[tuple[int, int, str]]:
        """시도할 (속도, 데이터비트, 패리티) 조합. config 에 명시한 항목은 고정,
        나머지는 프리셋 우선 + 흔한 값들을 자동 시도(저울 쪽 설정 상이 대비)."""
        if self._config.get("baudrate"):
            bauds = [int(self._config["baudrate"])]
        else:
            preset = int(self._comm["baudrate"])
            common = [9600, 19200, 4800, 2400, 38400]
            bauds = [preset] + [b for b in common if b != preset]
        if self._config.get("bytesize") or self._config.get("parity"):
            frames = [(int(self._comm["bytesize"]), str(self._comm["parity"]))]
        else:
            preset_frame = (int(self._comm["bytesize"]), str(self._comm["parity"]))
            frames = [preset_frame] + [
                f for f in [(8, "N"), (7, "E"), (8, "E")] if f != preset_frame
            ]
        return [(b, bits, par) for b in bauds for (bits, par) in frames]

    def _probe(
        self, port: str, baudrate: int, bytesize: int, parity: str,
        raw_sink: list | None = None,
    ) -> "serial.Serial | None":
        """지정 조합으로 열고 질의 → 유효 프레임이 오면 연결 유지, 아니면 닫음.

        raw_sink 를 주면 해석 실패한 수신 원본(bytes)을 모아준다(포맷 판독용).
        """
        ser = serial.Serial(
            port=port,
            baudrate=baudrate,
            bytesize=bytesize,
            parity=parity,
            stopbits=int(self._comm["stopbits"]),
            timeout=0.5,
            write_timeout=1.2,
        )
        try:
            # USB-시리얼 어댑터는 포트를 여는 순간 잡음 바이트가 낄 수 있어
            # (저울에 '?SI' 처럼 도착 → MT-SICS 'ES' 오류 응답) 안정화 후
            # 빈 줄로 저울 쪽 명령 버퍼를 비우고 질의를 최대 3회 재시도한다.
            time.sleep(0.2)
            ser.reset_input_buffer()
            ser.write(b"\r\n")
            time.sleep(0.15)
            ser.reset_input_buffer()
            # 질의 3회: 표준(CRLF) 2회 + CR 단독 종결 1회(터미네이터 상이 대비)
            query = self._comm["query"]
            attempts = [query, query, query.replace(b"\r\n", b"\r")]
            for attempt_query in attempts:
                ser.write(attempt_query)
                deadline = time.time() + 1.2
                while time.time() < deadline:
                    line = ser.readline()
                    if not line:
                        continue
                    if parse_frame(line, self._protocol) is not None:
                        return ser
                    if raw_sink is not None and len(raw_sink) < 8:
                        raw_sink.append((f"{baudrate}/{bytesize}{parity}", bytes(line)))
                    if line.strip().upper() in (b"ES", b"EL", b"ET"):
                        break  # 저울이 응답함(명령만 오염) → 같은 조합에서 재질의
        except Exception:  # noqa: BLE001
            pass
        try:
            ser.close()
        except Exception:  # noqa: BLE001
            pass
        return None

    def _sniff(self, port: str, seconds: float = 10.0) -> bytes:
        """수신 전용 감청 — 질의 없이 저울이 스스로 보내는 데이터를 모은다.

        (연속 전송 모드이거나, 사용자가 이 사이 PRINT 를 누르면 잡힌다.)
        프리셋 통신값으로 연다. 최초 연결 실패 시 1회만 수행.
        """
        try:
            ser = serial.Serial(
                port=port,
                baudrate=int(self._comm["baudrate"]),
                bytesize=int(self._comm["bytesize"]),
                parity=str(self._comm["parity"]),
                stopbits=int(self._comm["stopbits"]),
                timeout=1.0,
            )
        except Exception:  # noqa: BLE001
            return b""
        chunks: list[bytes] = []
        deadline = time.time() + seconds
        try:
            while time.time() < deadline and sum(len(c) for c in chunks) < 300:
                data = ser.read(64)
                if data:
                    chunks.append(data)
        except Exception:  # noqa: BLE001
            pass
        try:
            ser.close()
        except Exception:  # noqa: BLE001
            pass
        return b"".join(chunks)

    def connect(self) -> str | None:
        """연결 시도를 한 번에 하나로 묶고, 닫힌(close) 저울은 포트를 쥐지 않게 한다.

        종전엔 저울 끄기(close)와 리더의 재연결이 겹치면 close 뒤에 포트가 열린 채 남아,
        다시 켜도 '포트 사용 중'으로 붙지 않았다. 앱을 껐다 켜야만 풀렸다.
        """
        if self._stop.is_set():
            return None
        with self._connect_lock:
            if self._stop.is_set():
                return None
            if self._serial is not None:
                return self.port
            port = self._connect_unlocked()
            if port is not None and self._stop.is_set():
                self._drop_connection()
                return None
            if port is not None:
                self._missing_checks = 0
                self._last_presence_check = time.time()
                self._last_fail_log = ""
                self._judge_presence_check(port)
            return port

    def _judge_presence_check(self, port: str) -> None:
        """목록에서 사라졌다며 놓은 포트가 그대로 다시 열렸는데 여전히 목록에 없으면,
        이 PC 의 변환기 드라이버는 목록에 안 잡히는 것이다. 그 저울은 확인을 끈다."""
        dropped, self._missing_drop_port = self._missing_drop_port, None
        if dropped != port or list_ports is None:
            return
        try:
            present = {p.device for p in list_ports.comports()}
        except Exception:  # noqa: BLE001
            return
        if port not in present:
            self._presence_check_off = True
            log(f"[{self.name}] {port} 는 장치 목록에 안 잡히지만 정상으로 열립니다. "
                "이 저울은 장치 목록 확인을 끕니다.")

    def _log_fail(self, message: str) -> None:
        """질의형(A&D·Mettler) 재연결 실패 로그. 저울이 꺼져 있으면 3초마다 같은 줄이
        쌓여 agent.log 가 수백 KB 로 불었다 — 바뀔 때만 남긴다(연결되면 초기화)."""
        if message != self._last_fail_log:
            self._last_fail_log = message
            log(message)

    def _connect_unlocked(self) -> str | None:
        """설정 포트 또는 자동 탐지로 저울 연결. 성공 시 포트명.

        탐지(probe)는 self._serial 배정 전에 로컬 객체로 직접 읽으므로
        리더 스레드와 충돌하지 않는다. 양보 중에는 연결하지 않는다.
        실패 원인(포트 점유 vs 응답 없음)을 agent.log 에 구분해 남긴다.
        """
        if serial is None or self.yielding:
            return None
        fixed_port = bool(self._config.get("port"))
        # 수신 전용(passive): 질의 없이 포트만 열고 PRINT 푸시를 기다린다.
        #  - config 의 "passive": true 로 명시하거나,
        #  - 능동 질의가 없는 프로토콜(CAS 등 query="")이면서 포트를 고정 지정한 경우 자동.
        # 질의 불가 저울을 probe(여러 통신조합으로 반복 open/close)하면 같은 포트를 빠르게
        # 여닫다 Windows 가 access-denied 를 내 '사용 중' 오탐을 만든다. 수신 전용은 한 번만 연다.
        passive = bool(self._config.get("passive")) or (not self._comm.get("query") and fixed_port)
        if passive:
            if not fixed_port:
                log(f"[{self.name}] 수신 전용 모드는 config 에 port(예: COM3)를 지정해야 합니다.")
                return None
            port = self._config["port"]
            if port in self._taken:
                return None
            ser = None
            for attempt in range(3):  # access-denied 는 직전 핸들 해제 지연일 수 있어 짧게 재시도
                try:
                    ser = serial.Serial(
                        port=port,
                        baudrate=int(self._comm["baudrate"]),
                        bytesize=int(self._comm["bytesize"]),
                        parity=str(self._comm["parity"]),
                        stopbits=int(self._comm["stopbits"]),
                        timeout=0.5,
                    )
                    break
                except Exception as exc:  # noqa: BLE001
                    msg = str(exc)
                    denied = "denied" in msg.lower() or "액세스" in msg or "PermissionError" in msg
                    if denied and attempt < 2:
                        time.sleep(0.6)
                        continue
                    # 3초마다 재시도하므로 로그는 상태가 바뀔 때 1회만(스팸 방지).
                    if not self._conn_error_logged:
                        self._conn_error_logged = True
                        if denied:
                            log(f"[{self.name}] {port} 를 열 수 없습니다 — 포트가 이미 점유돼 있습니다. "
                                "① 이 앱이 두 번 실행 중은 아닌지(작업관리자에서 IRMS-Notice.exe 가 여러 개인지) "
                                "② 저울 제조사 프로그램이 켜져 있는지 ③ 안 되면 PC 를 재부팅하면 대개 풀립니다. "
                                "(연결되면 자동으로 잡습니다 — 이 메시지는 반복하지 않습니다.)")
                        else:
                            log(f"[{self.name}] {port} 열기 실패: {msg[:120]}")
                    return None
            self._serial = ser
            self.port = port
            self._taken.add(port)
            self._conn_error_logged = False  # 다음 끊김 때 다시 1회 로그
            log(f"[{self.name}] {port} 수신 전용으로 연결 — 저울에서 PRINT(전송) 키를 누르면 입력됩니다.")
            return port
        candidates = (
            [self._config["port"]]
            if fixed_port
            else [p.device for p in list_ports.comports()]
        )
        # 다른 저울이 이미 잡은 포트는 건너뜀(자동 탐지 충돌 방지)
        candidates = [p for p in candidates if p not in self._taken]
        combos = self._comm_candidates()
        for port in candidates:
            tried: list[str] = []
            raw_sink: list = []
            for baud, bits, parity in combos:
                try:
                    ser = self._probe(port, baud, bits, parity, raw_sink)
                except Exception as exc:  # noqa: BLE001 - 포트 자체를 못 연 경우
                    msg = str(exc)
                    if "denied" in msg.lower() or "액세스" in msg or "PermissionError" in msg:
                        self._log_fail(f"[{self.name}] {port} 열기 실패 — 다른 프로그램이 포트 사용 중입니다.")
                    elif fixed_port:
                        self._log_fail(f"[{self.name}] {port} 열기 실패: {msg[:120]}")
                    break  # 이 포트는 못 여니 다른 조합 시도 무의미
                if ser is not None:
                    if (baud, bits, parity) != combos[0]:
                        log(f"[{self.name}] {port} {baud}bps/{bits}bit/{parity} 로 연결됨 — config 에 "
                            f"\"baudrate\": {baud}, \"bytesize\": {bits}, \"parity\": \"{parity}\" "
                            "를 넣어두면 다음부터 바로 붙습니다.")
                    self._serial = ser
                    self.port = port
                    self._taken.add(port)
                    return port
                tried.append(f"{baud}/{bits}{parity}")
            if tried and fixed_port:
                if raw_sink:
                    # 수신은 있었으나 해석 불가 → 원본을 로그에 남겨 포맷 판독 근거로.
                    samples = " | ".join(f"({c}) {d!r}" for c, d in raw_sink[:5])
                    log(f"[{self.name}] {port} 수신 데이터가 있으나 해석하지 못했습니다. "
                        f"원본 샘플: {samples} — 이 로그를 개발자에게 전달하세요.")
                elif not self._sniffed:
                    self._sniffed = True
                    log(f"[{self.name}] {port} 응답 없음 → 10초간 수신 감청을 시작합니다. "
                        "지금 저울의 PRINT(전송) 키를 몇 번 눌러 보세요...")
                    raw = self._sniff(port)
                    if raw:
                        log(f"[{self.name}] 감청 수신: {raw[:200]!r} — 이 로그를 개발자에게 전달하세요.")
                    else:
                        log(f"[{self.name}] 감청에도 수신 없음 — 저울이 이 포트로 아무것도 보내지 않습니다. "
                            "저울 설정에서 주변기기=Host 인지 확인하세요. (시도: "
                            + ", ".join(tried) + ")")
                else:
                    self._log_fail(f"[{self.name}] {port} 열림, 그러나 응답 없음 (시도: {', '.join(tried)}). "
                                   "저울 전원·케이블을 확인하세요. 연결되면 자동으로 잡습니다.")
        return None

    # ── 기존 프로그램 공존: 프로세스 감지 → 포트 자동 양보/복귀 ──
    def _yield_watcher(self) -> None:
        names = [str(n).lower() for n in (self._config.get("yield_to") or []) if str(n).strip()]
        if not names:
            return
        import subprocess
        while not self._stop.is_set():
            try:
                out = subprocess.run(
                    ["tasklist", "/FO", "CSV", "/NH"],
                    capture_output=True, text=True, timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                ).stdout.lower()
                running = any(name in out for name in names)
            except Exception:  # noqa: BLE001
                running = False
            if running and not self.yielding:
                self.yielding = True
                self._drop_connection()
                log(f"[{self.name}] 기존 저울 프로그램 감지 → 포트 양보(연결 해제)")
            elif not running and self.yielding:
                self.yielding = False
                port = self.connect()
                log(f"[{self.name}] 기존 프로그램 종료 → 재연결{'됨: ' + port if port else ' 시도(저울 응답 없음)'}")
            # 1초 주기: 기존 프로그램이 켜지자마자 포트를 열기 전에 양보가 끝나도록.
            time.sleep(1)

    def _drop_connection(self) -> None:
        ser, self._serial = self._serial, None
        if self.port:
            self._taken.discard(self.port)
        self.port = None
        if ser is not None:
            try:
                ser.close()
            except Exception:  # noqa: BLE001
                pass

    def _handle_frame(self, frame: dict) -> None:
        """수신 프레임 분배 — 질의 응답이면 대기자에게, 아니면 PRINT 푸시 이벤트로."""
        if self._expect_q:
            self._expect_q = False
            self._q_result = frame
            self._q_waiter.set()
            return
        if frame.get("stable") and not frame.get("overload"):
            if self._bus.push(frame, self.name):
                # PRINT 푸시 채택 기록 — "값이 넘어갔는가"를 로그만으로 대사할 수 있게.
                log(f"[{self.name}] 수신: {frame.get('value')} {frame.get('unit', 'g')}")

    def _read_lines(self, ser) -> list[bytes]:
        """CR·LF·CRLF 어느 딜리미터로도 줄을 자른다.

        pyserial 의 readline() 은 LF 만 기준으로 잘라, CR 만 보내는 저울
        (시마즈 EB 기본 딜리미터 = CR)에서는 줄이 완성되지 않는다.
        직접 버퍼링해 \\r 또는 \\n 어느 쪽이든 줄 끝으로 인정한다.
        """
        chunk = ser.read(max(1, getattr(ser, "in_waiting", 0) or 1))
        now = time.time()
        if chunk:
            self._rx_buffer += chunk
            self._rx_last = now
            self._rx_total += len(chunk)
        lines: list[bytes] = []
        while True:
            idx = min(
                (i for i in (self._rx_buffer.find(b"\r"), self._rx_buffer.find(b"\n")) if i >= 0),
                default=-1,
            )
            if idx < 0:
                break
            line, self._rx_buffer = self._rx_buffer[:idx], self._rx_buffer[idx + 1:]
            if line.strip():
                lines.append(line)
        # 딜리미터가 없거나(설정 오류) 통신값이 안 맞아 CR/LF 가 안 나오는 경우 대비 —
        # 수신이 잠시 멎으면(1.5초) 버퍼에 남은 것을 한 줄로 취급해 흘려보낸다.
        # 이렇게 해야 "바이트는 오는데 로그에 아무것도 안 남는" 상태가 생기지 않는다.
        if self._rx_buffer and (now - self._rx_last) > 1.5:
            lines.append(self._rx_buffer)
            self._rx_buffer = b""
        elif len(self._rx_buffer) > 120:
            lines.append(self._rx_buffer)
            self._rx_buffer = b""
        return lines

    def _reader_loop(self) -> None:
        # 이 루프가 예외로 죽으면 앱을 다시 켤 때까지 저울이 영영 안 읽힌다. 어떤 예외도
        # 루프 밖으로 내보내지 않는다(종전엔 재연결·줄 해석 쪽 예외가 그대로 스레드를 끝냈다).
        while not self._stop.is_set():
            try:
                self._reader_step()
            except Exception as exc:  # noqa: BLE001
                log(f"[{self.name}] 수신 처리 오류, 1초 뒤 계속합니다: {exc!r}"[:240])
                time.sleep(1)

    def _reader_step(self) -> None:
        ser = self._serial
        if ser is None:
            # 끊겨 있으면 주기적으로 자동 재연결(수신 전용 저울이 나중에 켜지거나
            # 포트를 쥔 다른 프로그램이 종료되면 스스로 붙는다). 양보 중엔 시도 안 함.
            self._stop.wait(3)
            if not self._stop.is_set() and not self.yielding and self._serial is None:
                self.connect()
            return
        try:
            lines = self._read_lines(ser)
        except Exception as exc:  # noqa: BLE001 - 케이블 분리·절전 복귀 등
            if self._serial is ser:  # 끄기(close)로 닫힌 게 아니면 원인을 남긴다
                log(f"[{self.name}] {self.port} 연결 끊김({str(exc)[:100]}). 3초마다 다시 연결합니다.")
                self.drop_times.append(time.time())
                self._drop_connection()
            return
        for line in lines:
            self._consume_line(line)
        self._check_port_present()

    def _check_port_present(self) -> None:
        """USB 변환기를 뽑았다 꽂거나 절전에서 깨면, 읽기 오류 없이 낡은 연결이 남아
        아무것도 안 들어오는 경우가 있다. 10초마다 포트가 장치 목록에 있는지 보고,
        두 번 연속 없으면 연결을 놓아 재연결이 돌게 한다."""
        if list_ports is None or not self.port or self._presence_check_off:
            return
        now = time.time()
        if now - self._last_presence_check < 10:
            return
        self._last_presence_check = now
        try:
            present = {p.device for p in list_ports.comports()}
        except Exception:  # noqa: BLE001 - 목록을 못 읽으면 판단하지 않는다
            return
        if self.port in present:
            self._missing_checks = 0
            return
        self._missing_checks += 1
        if self._missing_checks >= 2:
            log(f"[{self.name}] {self.port} 가 장치 목록에서 사라졌습니다. 연결을 놓고 다시 찾습니다.")
            self._missing_checks = 0
            self._missing_drop_port = self.port
            self.drop_times.append(now)
            self._drop_connection()

    def _consume_line(self, line: bytes) -> None:
        frame = parse_frame(line, self._protocol)
        if frame is None:
            now = time.time()
            text = bytes(line).decode("ascii", errors="ignore")
            if _is_report_noise(text):
                # 자동 교정 리포트 등 저울 자체 출력 — 블록 단위로 이어지므로
                # 5초 창을 열어 키워드 없는 후속 줄(날짜, SNR 값)까지 함께 무시.
                if self._report_noise_until < now:
                    log(f"[{self.name}] 저울 리포트 출력(자동 교정 등) 감지 — 무게가 아니므로 무시합니다.")
                self._report_noise_until = now + 5.0
                return
            if now < self._report_noise_until:
                self._report_noise_until = now + 5.0
                return
            if self._unparsed_logged < 6:
                # 해석 못 한 수신(인쇄 템플릿 등) 원본을 남겨 파서 보강 근거로.
                self._unparsed_logged += 1
                log(f"[{self.name}] 수신(해석 불가): {bytes(line)!r}")
            return
        # 해석은 됐지만 버려지는 경우(불안정·과부하)도 조용히 넘기지 않는다 —
        # "PRINT 를 눌러도 값이 안 넘어온다"의 원인이 여기인 경우가 있다.
        if not self._expect_q and (not frame.get("stable") or frame.get("overload")):
            if self._dropped_logged < 6:
                self._dropped_logged += 1
                reason = "과부하" if frame.get("overload") else "불안정(U) 표시"
                log(f"[{self.name}] 수신했지만 사용하지 않음 — {reason}: {bytes(line)!r}")
        self._handle_frame(frame)

    def recent_drops(self, window_s: float = 600.0, now: float | None = None) -> int:
        """최근 window_s 초 안에 실제로 끊긴 횟수."""
        now = time.time() if now is None else now
        return sum(1 for t in list(self.drop_times) if now - t <= window_s)

    def close(self) -> None:
        """리더/양보 스레드를 멈추고 포트를 반납한다(통합 앱에서 저울 끄기 시 사용)."""
        self._stop.set()
        self._drop_connection()

    def read(self) -> dict | None:
        """현재 무게 1건(질의) — 진단용(/weight)."""
        if self.yielding:
            return None
        if self._serial is None and self.connect() is None:
            return None
        with self._write_lock:
            self._q_waiter.clear()
            self._q_result = None
            self._expect_q = True
            try:
                self._serial.write(self._comm["query"])
            except Exception:  # noqa: BLE001
                self._expect_q = False
                self._drop_connection()
                return None
        if self._q_waiter.wait(timeout=2.0):
            return self._q_result
        self._expect_q = False
        return None


# ── 로컬 HTTP 서버 ────────────────────────────────────────────────
def build_handler(scales: list, bus: EventBus):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            # 웹 페이지(서버 origin)에서 127.0.0.1 로 호출하므로 CORS 허용 필요
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")
            # Chrome Private Network Access 프리플라이트 대응
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._send(204, {})

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/health"):
                self._send(200, {
                    "ok": any(s.port is not None for s in scales),
                    "scales": [
                        {
                            "name": s.name, "port": s.port, "yielding": s.yielding,
                            # 연결 후 이 포트로 실제 들어온 바이트 수. 포트는 열렸는데
                            # 0 이면 저울이 아무것도 안 보내는 것(케이블·통신 설정 문제).
                            "rx_bytes": s._rx_total,
                            # 마지막으로 바이트가 들어온 뒤 지난 초(없으면 null).
                            "rx_idle_s": round(time.time() - s._rx_last, 1) if s._rx_last else None,
                        }
                        for s in scales
                    ],
                    "boot": bus.boot,
                })
                return
            if self.path.startswith("/weight"):
                # 진단용: 연결된 저울들에 차례로 질의해 첫 응답 반환.
                for s in scales:
                    if s.port is None:
                        continue
                    frame = s.read()
                    if frame is not None:
                        self._send(200, {**frame, "source": s.name})
                        return
                self._send(503, {"error": "SCALE_NOT_CONNECTED"})
                return
            if self.path.startswith("/events"):
                # 저울 PRINT 키 푸시 이벤트(모든 저울 공용). ?after=<id> 이후만.
                from urllib.parse import parse_qs, urlparse
                params = parse_qs(urlparse(self.path).query)
                try:
                    after = int(params.get("after", ["0"])[0])
                except ValueError:
                    after = 0
                items, last_id = bus.after(after)
                # ok·boot 를 함께 실어 배합 화면이 0.8초마다 연결 상태를 따라가게 한다
                # (종전엔 30초마다 /health 로만 확인해, 잠깐 끊긴 뒤 30초 동안 PRINT 를 버렸다).
                self._send(200, {
                    "last_id": last_id, "items": items,
                    "ok": any(s.port is not None for s in scales), "boot": bus.boot,
                })
                return
            self._send(404, {"error": "NOT_FOUND"})

        def log_message(self, fmt, *args):  # 콘솔 소음 줄이기
            pass

    return Handler


def log(message: str) -> None:
    """파일 로그(+가능하면 콘솔). 트레이(창 없는) 모드에선 파일이 유일한 기록."""
    line = f"{__import__('datetime').datetime.now():%Y-%m-%d %H:%M:%S} {message}"
    try:
        with open(config_path().parent / "agent.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    try:
        print(line, flush=True)
    except Exception:  # noqa: BLE001 - 창 없는 exe 에선 stdout 이 없을 수 있음
        pass


# ── Windows 부팅 시 자동 실행 (HKCU Run 레지스트리) ────────────────
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "IRMS-Scale"


def _autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return f'"{sys.executable}" "{Path(__file__).resolve()}"'


def autostart_enabled() -> bool:
    return _autostart_registered_command() is not None


def _autostart_registered_command() -> str | None:
    """레지스트리에 등록된 자동 실행 명령(없으면 None) — 낡은 경로 감지용."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return str(winreg.QueryValueEx(key, RUN_NAME)[0])
    except OSError:
        return None


def set_autostart(enabled: bool) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, _autostart_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except OSError:
                pass
    log(f"부팅 시 자동 실행: {'켜짐' if enabled else '꺼짐'}")


# ── 트레이 아이콘 (pystray) — 콘솔 없이 작업표시줄 상주 ────────────
def _tray_image():
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([4, 4, 60, 60], radius=12, fill=(27, 64, 121, 255))  # 브랜드 네이비
    d.rectangle([16, 40, 48, 46], fill=(255, 255, 255, 255))                 # 저울 받침
    d.polygon([(32, 16), (20, 40), (44, 40)], fill=(244, 124, 38, 255))      # 저울 접시(오렌지)
    return img


def run_tray(scales: list, server: ThreadingHTTPServer) -> None:
    import pystray
    from pystray import Menu, MenuItem

    def status_text(scale):
        def _text(_item) -> str:
            if scale.yielding:
                return f"{scale.name}: 기존 프로그램에 양보 중"
            return f"{scale.name}: {scale.port} 연결됨" if scale.port else f"{scale.name}: 연결 안 됨"
        return _text

    def reconnect(_icon, _item) -> None:
        def _all():
            for s in scales:
                if s.port is None and not s.yielding:
                    s.connect()
        threading.Thread(target=_all, daemon=True).start()

    def toggle_autostart(icon, _item) -> None:
        set_autostart(not autostart_enabled())
        icon.update_menu()

    def open_folder(_icon, _item) -> None:
        os.startfile(str(config_path().parent))  # noqa: S606

    def quit_app(icon, _item) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()
        icon.stop()

    status_items = [MenuItem(status_text(s), None, enabled=False) for s in scales]
    icon = pystray.Icon(
        "irms_scale",
        icon=_tray_image(),
        title="IRMS 저울 에이전트",
        menu=Menu(
            *status_items,
            MenuItem("다시 연결", reconnect),
            Menu.SEPARATOR,
            MenuItem("부팅 시 자동 실행", toggle_autostart,
                     checked=lambda _item: autostart_enabled()),
            MenuItem("로그·설정 폴더 열기", open_folder),
            Menu.SEPARATOR,
            MenuItem("종료", quit_app),
        ),
    )
    log("트레이 모드 시작 (작업표시줄 아이콘)")
    icon.run()


def acquire_single_instance_lock():
    """이미 실행 중인 에이전트가 있으면 None, 아니면 유지해야 할 lock 핸들.

    2026-08-01 로그 실증: 부팅 자동 실행 + 수동 실행이 겹쳐 인스턴스 여러 개가
    같은 COM 포트를 서로 뺏으며 '열기 실패'를 쏟아냈다. Windows named mutex 로
    두 번째 인스턴스를 기동 즉시 종료시킨다 (프로세스 종료 시 OS 가 자동 해제).
    """
    if sys.platform != "win32":
        return object()
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, "Local\\IRMS-Scale-Agent")
    if not handle:
        return object()  # 뮤텍스 생성 실패(권한 등) — 가드 없이 계속
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None
    return handle


class ExclusiveHTTPServer(ThreadingHTTPServer):
    # HTTPServer 기본값(allow_reuse_address=1)은 Windows 에서 SO_REUSEADDR 로
    # 이미 떠 있는 포트에 조용히 중복 바인드된다 — 중복 기동을 조용히 통과시키던
    # 원인. 배타 바인드로 바꿔 두 번째 기동이 OSError 로 드러나게 한다.
    # SO_EXCLUSIVEADDRUSE 까지 걸어 뒤에 오는 SO_REUSEADDR 바인드도 막는다(실측 2026-12-08:
    # 일반 ThreadingHTTPServer 둘이 같은 포트에 함께 떠서, 브라우저 요청이 둘 중 아무 데로 갔다).
    allow_reuse_address = False

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


_ExclusiveHTTPServer = ExclusiveHTTPServer  # 종전 이름(호환)


def main() -> None:
    lock = acquire_single_instance_lock()  # noqa: F841 - 프로세스 생존 동안 유지
    if lock is None:
        log("이미 실행 중인 IRMS-Scale 이 있어 추가 실행을 종료합니다 (작업표시줄 트레이 아이콘 확인).")
        return
    config = load_config()
    log(f"설정: {config_path()}")
    bus = EventBus()
    taken_ports: set = set()
    entries = scale_entries(config)
    log_applied_config(entries)
    scales = [Scale(entry, bus, taken_ports) for entry in entries]
    for s in scales:
        port = s.connect()
        log(f"[{s.name}] 연결됨: {port}" if port else f"[{s.name}] 저울을 찾지 못했습니다. 케이블/전원 확인. (요청 시 재시도)")

    http_port = int(config["http_port"])
    try:
        server = _ExclusiveHTTPServer(("127.0.0.1", http_port), build_handler(scales, bus))
    except OSError:
        log(f"HTTP {http_port} 포트가 이미 사용 중 — 다른 IRMS-Scale 이 떠 있는 것으로 보고 종료합니다.")
        for s in scales:
            s.close()
        return
    log(f"http://127.0.0.1:{http_port} 대기 중 (저울 {len(scales)}대 설정)")

    # 자동 실행을 스스로 등록하지 않는다 — 현장 배포 단위는 「현장 도우미」이고,
    # 그 앱이 부팅 시 구 IRMS-Scale 자동 실행 항목을 *청소*한다. 여기서 등록하면
    # 두 앱이 레지스트리를 서로 뒤집는 핑퐁이 된다. 개발용 단독 실행에서 자동
    # 실행이 필요하면 트레이 메뉴의 토글로 명시적으로 켠다.

    # 트레이 모드(기본): 콘솔 없이 상주. pystray 가 없거나 --console 이면 콘솔 모드.
    tray_available = False
    if "--console" not in sys.argv:
        try:
            import pystray  # noqa: F401
            from PIL import Image  # noqa: F401
            tray_available = True
        except ImportError:
            log("pystray/Pillow 미설치 - 콘솔 모드로 동작")

    if tray_available:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        run_tray(scales, server)
        log("종료")
        return
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("종료")


if __name__ == "__main__":
    main()
