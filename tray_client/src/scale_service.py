"""저울 연동 서비스 — 통합 트레이 앱 안에서 켜고 끌 수 있는 로컬 저울 브릿지.

기존 ``scale_agent/agent.py`` 의 검증된 로직(프레임 파서·EventBus·Scale·HTTP 핸들러)을
그대로 재사용한다(코드 중복 방지). 배합 화면(blend.js)이 호출하는 로컬 HTTP 서버
``127.0.0.1:8787`` 를 스레드로 띄우고, 저울 끄기 시 포트·시리얼을 모두 반납한다.

저울 하드웨어 세부 설정(port/protocol/baud/scales[]/yield_to)은 종전대로
``%APPDATA%\\IRMS-Scale\\config.json`` 이 소유한다. 통합 앱의 토글은 이 서비스를
'시작할지 말지'만 결정한다.
"""

from __future__ import annotations

import logging
import socket
import sys
import threading
import time
from pathlib import Path

# scale_agent 는 저장소 루트의 형제 패키지다. 개발 실행(tray_client/run.py) 시
# 임포트되도록 루트를 경로에 추가한다. 프리즈(exe) 빌드에서는 spec 이 포함한다.
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from scale_agent.agent import (
        EventBus,
        ExclusiveHTTPServer,
        Scale,
        build_handler,
        load_config as load_scale_config,
        log_applied_config,
        scale_entries,
    )

    _SCALE_IMPORT_ERROR: Exception | None = None
except Exception as exc:  # noqa: BLE001 - pyserial 미설치 등은 서비스 비활성으로 처리
    EventBus = ExclusiveHTTPServer = Scale = build_handler = load_scale_config = scale_entries = None  # type: ignore
    log_applied_config = None  # type: ignore
    _SCALE_IMPORT_ERROR = exc


class ScaleService:
    """로컬 저울 HTTP 브릿지의 생명주기 관리.

    start/stop 은 잠금으로 한 번에 하나씩 돈다. 종전엔 설정 창 저장마다 스레드를 띄워
    start/stop 을 불렀는데 잠금이 없어, 저장을 빠르게 두 번 하면 HTTP 서버와 저울 묶음이
    두 벌 떴다(포트 8787 에 서버 둘, COM 포트는 한쪽만 잡음 → 브라우저가 어느 쪽에
    붙느냐에 따라 될 때도 안 될 때도 있었다).
    """

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger
        self._lifecycle = threading.RLock()
        self._server: "ExclusiveHTTPServer | None" = None
        self._thread: threading.Thread | None = None
        self._scales: list = []
        # 8787 을 다른 프로그램(옛 IRMS-Scale 단독 실행본 등)이 쥐고 있어 못 켰는가.
        # 트레이가 이걸 보고 알림을 띄우고, 포트가 풀리면 다시 켠다.
        self.port_held = False
        self.http_port = 8787

    @property
    def available(self) -> bool:
        return _SCALE_IMPORT_ERROR is None

    @property
    def running(self) -> bool:
        return self._server is not None

    def status_line(self) -> str:
        if not self.available:
            return "저울: 사용 불가(pyserial 미설치)"
        if not self.running:
            return "저울: 꺼짐"
        if not self._scales:
            return "저울: 켜짐(설정 없음)"
        # 저울마다 상태를 적는다. 종전엔 연결된 것만 보여, 두 대 중 한 대가 끊겨도
        # 트레이에선 알 수 없었다(배합 화면도 한 대라도 붙어 있으면 '연결됨'으로 본다).
        parts = []
        for s in self._scales:
            if getattr(s, "yielding", False):
                parts.append(f"{s.name} 양보 중")
            elif getattr(s, "port", None):
                parts.append(f"{s.name} {s.port}")
            else:
                parts.append(f"{s.name} 연결 안 됨")
        return "저울: " + ", ".join(parts)

    def problems(self, now: float | None = None) -> list[dict]:
        """현장에 알릴 저울 문제. key 는 같은 알림을 되풀이하지 않는 데 쓴다."""
        now = time.time() if now is None else now
        found: list[dict] = []
        if self.port_held and not self.running:
            found.append({
                "key": "port-held",
                "title": "저울 기능 꺼짐",
                "summary": "다른 저울 프로그램이 이미 켜져 있습니다.",
                "lines": [
                    "작업 관리자에서 IRMS-Scale.exe를 끝내 주세요.",
                    "끝내면 2분 안에 저울 기능이 저절로 켜집니다.",
                ],
            })
        for s in list(self._scales):
            try:
                n = s.recent_drops(600, now)
            except Exception:  # noqa: BLE001 - 옛 Scale 등
                continue
            if n >= 3:
                found.append({
                    "key": f"flap:{s.name}",
                    "title": "저울 연결 불안정",
                    "summary": f"저울 연결이 10분 동안 {n}번 끊겼습니다.",
                    "lines": [
                        f"저울: {s.name} {getattr(s, 'port', None) or self._config_port(s)}".rstrip(),
                        "USB 케이블과 저울 전원을 확인해 주세요.",
                        "계속되면 담당자에게 알려 주세요.",
                    ],
                })
        return found

    @staticmethod
    def _config_port(scale) -> str:
        cfg = getattr(scale, "_config", None) or {}
        return str(cfg.get("port") or "")

    def http_port_free(self) -> bool:
        """8787 을 지금 잡을 수 있는가(다시 켜기 전에 저울 포트를 건드리지 않고 본다)."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", self.http_port))
            return True
        except OSError:
            return False
        finally:
            sock.close()

    def reconnect(self) -> None:
        """연결 안 된 저울을 다시 연결 시도(백그라운드)."""
        def _all() -> None:
            for s in self._scales:
                if getattr(s, "port", None) is None and not getattr(s, "yielding", False):
                    try:
                        s.connect()
                    except Exception as exc:  # noqa: BLE001
                        self._logger.warning("scale reconnect failed (%s): %s", s.name, exc)

        threading.Thread(target=_all, name="scale-reconnect", daemon=True).start()

    def start(self) -> bool:
        with self._lifecycle:
            return self._start_locked()

    def _start_locked(self) -> bool:
        if self.running:
            return True
        if not self.available:
            self._logger.warning("scale service unavailable: %s", _SCALE_IMPORT_ERROR)
            return False
        try:
            config = load_scale_config()
            bus = EventBus()
            taken: set = set()
            entries = scale_entries(config)
            # 실제 적용된 설정(이름/프로토콜/포트/통신값)을 agent.log 에 남긴다 —
            # 설정 파일이 반영됐는지 현장에서 눈으로 확인하기 위한 진단.
            log_applied_config(entries)
            self._scales = [Scale(entry, bus, taken) for entry in entries]
            for s in self._scales:
                port = s.connect()
                self._logger.info(
                    "scale %s %s", s.name, f"connected: {port}" if port else "not found (retry on demand)"
                )
            http_port = int(config.get("http_port") or 8787)
            self.http_port = http_port
            try:
                self._server = ExclusiveHTTPServer(
                    ("127.0.0.1", http_port), build_handler(self._scales, bus)
                )
            except OSError as exc:
                # 다른 프로그램(구 IRMS-Scale 단독 실행본 등)이 포트를 쥐고 있다. 함께 뜨면
                # 브라우저가 어느 쪽에 붙을지 모르므로 여기서 멈추고 이유를 남긴다.
                self._logger.warning(
                    "scale HTTP port %d is held by another program (old IRMS-Scale?): %s", http_port, exc
                )
                self.port_held = True
                raise
            self.port_held = False
            self._thread = threading.Thread(
                target=self._server.serve_forever, name="scale-http", daemon=True
            )
            self._thread.start()
            self._logger.info(
                "scale HTTP server on 127.0.0.1:%d (%d scale(s))", http_port, len(self._scales)
            )
            return True
        except Exception as exc:  # noqa: BLE001 - 포트 점유 등은 조용히 실패, 앱은 계속
            self._logger.warning("scale service start failed: %s", exc)
            self._stop_locked()
            return False

    def stop(self) -> None:
        with self._lifecycle:
            self.port_held = False  # 사용자가 끈 것 — 다시 켜기 대상이 아니다
            self._stop_locked()

    def _stop_locked(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._server.server_close()
            except Exception:  # noqa: BLE001
                pass
            self._server = None
        self._thread = None
        for s in self._scales:
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass
        self._scales = []
