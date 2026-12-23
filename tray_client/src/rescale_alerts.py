"""증량 사후 확인 알림 폴러 — 책임자 미확인 증량(rescale_unacked) 나그(nag).

근태·점도 알림이 정해진 시각(슬롯)당 1번만 뜨는 것과 달리, 증량 미확인은 책임자가
'배합 기록'에서 확인 처리할 때까지 남아 있는 상태이므로 완만한 주기(기본 10분)로
폴링한다. 새 기록이 생기면 바로, 같은 목록이면 1시간마다 다시 알린다(사후 확인 독려). 서버 응답:

    GET /api/public/rescale-alerts  →  {count, items: [{id, product_name,
                                        product_lot, work_date, worker}]}
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

import requests

from .attendance_popup import (
    FEEDBACK_ALERTED,
    FEEDBACK_EMPTY,
    FEEDBACK_FAILED,
    PopupPayload,
    build_rescale_popup_payload,
    emit_feedback,
)

logger = logging.getLogger("irms_notice")

# 완만한 주기 — 근태/점도(슬롯 1회)와 달리 미확인이 남는 동안 반복 알림.
DEFAULT_INTERVAL_SECONDS = 10 * 60
# 같은 목록이면 이 간격보다 자주 다시 띄우지 않는다. 새 기록이 생기면 다음 폴링(10분)에
# 바로 뜬다. 종전엔 같은 1건이 10분마다 배합 화면 위에 떠서(CSPB26120601, 12-06 야간부터)
# 현장이 '그만'을 눌러 다른 알림까지 꺼 버리게 만들었다(2026-12-08 검토).
REPEAT_SAME_SECONDS = 60 * 60


def alert_signature(items: list[dict[str, Any]]) -> str:
    """미확인 목록 서명 — 기록 번호와 종류. 새 기록·종류 변화만 '새 알림'으로 본다."""
    parts = []
    for item in items:
        rid = str(item.get("id") or item.get("product_lot") or "").strip()
        if rid:
            parts.append(f"{rid}:{item.get('kind') or 'rescale'}")
    return "|".join(sorted(parts))


class RescaleAlertPoller:
    """미확인 증량이 남아 있는 동안 매 폴링 주기마다 반복 알림하는 폴러."""

    def __init__(
        self,
        config,
        present_alert: Callable[[PopupPayload], None],
        is_enabled_getter: Callable[[], bool],
        interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
        repeat_same_seconds: int = REPEAT_SAME_SECONDS,
        clock: Callable[[], float] | None = None,
        clear_alert: Callable[[], None] | None = None,
    ) -> None:
        self._config = config
        self._present_alert = present_alert
        self._is_enabled_getter = is_enabled_getter
        self._clear_alert = clear_alert or (lambda: None)
        self._interval = max(60, int(interval_seconds))
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, name="rescale-alert", daemon=True)
        self._session = requests.Session()
        self._repeat_same = max(0, int(repeat_same_seconds))
        self._clock = clock or time.monotonic
        self._last_signature: str | None = None
        self._last_shown_at: float | None = None

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def trigger_once(self, on_feedback: Callable[[str], None] | None = None) -> None:
        """수동 '바로 확인' — 한 번 폴링해 미확인이 있으면 알림(꺼져 있어도 강제).

        on_feedback 를 주면 결과 코드(FEEDBACK_ALERTED/EMPTY/FAILED)를 돌려준다(선택).
        """
        threading.Thread(
            target=self._poll_and_notify,
            kwargs={"force": True, "on_feedback": on_feedback},
            daemon=True,
        ).start()

    def _run(self) -> None:
        # 첫 확인은 시작 직후가 아니라 한 주기 뒤에(부팅 직후 서버 미기동 회피).
        while not self._stop_event.wait(self._interval):
            if self._is_enabled_getter():
                self._poll_and_notify()

    def _poll_and_notify(
        self,
        force: bool = False,
        on_feedback: Callable[[str], None] | None = None,
    ) -> bool:
        if not force and not self._is_enabled_getter():
            return False
        try:
            payload = self._poll_once()
        except requests.RequestException as exc:
            logger.warning("rescale alert poll failed: %s", exc)
            emit_feedback(on_feedback, FEEDBACK_FAILED)
            return False
        except Exception as exc:  # noqa: BLE001
            logger.exception("rescale alert unexpected error: %s", exc)
            emit_feedback(on_feedback, FEEDBACK_FAILED)
            return False
        if not payload:
            emit_feedback(on_feedback, FEEDBACK_EMPTY)
            return True

        items = list(payload.get("items") or [])
        count = int(payload.get("count") or len(items))
        if count <= 0:
            self._last_signature = None
            self._clear_alert()  # 떠 있던 창에서도 지운다
            emit_feedback(on_feedback, FEEDBACK_EMPTY)
            return True

        signature = alert_signature(items)
        now = self._clock()
        if (
            not force
            and signature
            and signature == self._last_signature
            and self._last_shown_at is not None
            and now - self._last_shown_at < self._repeat_same
        ):
            logger.debug("rescale alert unchanged; repeat held until the hourly reminder")
            emit_feedback(on_feedback, FEEDBACK_ALERTED)
            return True

        popup_payload = build_rescale_popup_payload(payload)
        self._present_alert(popup_payload)
        self._last_signature = signature
        self._last_shown_at = now
        logger.info("rescale popup raised: %s (%d건)", popup_payload.title, count)
        emit_feedback(on_feedback, FEEDBACK_ALERTED)
        return True

    def _poll_once(self) -> dict[str, Any] | None:
        url = f"{self._config.server_url.rstrip('/')}/api/public/rescale-alerts"
        headers = {}
        token = getattr(self._config, "tray_api_token", "")
        if token:
            headers["X-IRMS-Tray-Token"] = token
        resp = self._session.get(url, headers=headers or None, timeout=10)
        resp.raise_for_status()
        return resp.json()
