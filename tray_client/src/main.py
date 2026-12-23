from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import requests

try:
    from PIL import Image
except ModuleNotFoundError as exc:
    Image = None  # type: ignore[assignment]
    _PIL_IMPORT_ERROR = exc
else:
    _PIL_IMPORT_ERROR = None

try:
    import pystray
    from pystray import Menu, MenuItem
except ModuleNotFoundError as exc:
    pystray = None  # type: ignore[assignment]
    _PYSTRAY_IMPORT_ERROR = exc

    class Menu:  # type: ignore[no-redef]
        SEPARATOR = object()

        def __init__(self, *items):
            self.items = items

    class MenuItem:  # type: ignore[no-redef]
        def __init__(self, text, action, **kwargs):
            self.text = text
            self.action = action

else:
    _PYSTRAY_IMPORT_ERROR = None

from . import autostart
from . import schedule
import datetime as _dt

from .attendance_alerts import AttendanceAlertPoller
from .attendance_popup import (
    FEEDBACK_ALERTED,
    FEEDBACK_FAILED,
    AttendanceAlertPopupManager,
    PopupPayload,
    build_info_popup_payload,
)
from .config import Config, logs_dir
from .logger import setup_logger
from .rescale_alerts import RescaleAlertPoller
from .scale_service import ScaleService
from .settings_window import SettingsWindow
from .version import __version__
from .viscosity_alerts import ViscosityAlertPoller

# 통합 앱: 근태·점도 알림 + 저울 연동을 한 트레이에서. 각 기능은 메뉴에서 켜고 끌 수
# 있고 설정은 config.json 에 저장돼 재부팅해도 유지된다(기본: 알림만 켜짐).
APP_TITLE = "IRMS 현장 도우미"
TRAY_TITLE = f"{APP_TITLE} v{__version__}"
# 서버 주소 저장 시 연결 확인용(짧게 — 설정 저장을 오래 붙잡지 않는다).
SERVER_CHECK_TIMEOUT_SECONDS = 3
# 저울 상태 확인 주기·같은 알림 간격·포트 점유 시 다시 켜기 간격(초).
SCALE_WATCH_INTERVAL_S = 30
SCALE_NOTICE_REPEAT_S = 3600
SCALE_RETRY_INTERVAL_S = 120


def asset_path(name: str) -> Path:
    if getattr(sys, "frozen", False):
        base = Path(sys._MEIPASS)  # type: ignore[attr-defined]
        candidate = base / "assets" / name
        if candidate.exists():
            return candidate
    dev_base = Path(__file__).resolve().parent.parent / "assets"
    return dev_base / name


def load_icon_image() -> Image.Image:
    if Image is None:
        raise RuntimeError(
            "pillow is required to load the tray icon. "
            "Install test dependencies with `pip install -r requirements-dev.txt`."
        ) from _PIL_IMPORT_ERROR
    ico = asset_path("icon.ico")
    if ico.exists():
        return Image.open(ico)
    return Image.new("RGB", (64, 64), color=(30, 64, 175))


def attendance_page_url(server_url: str) -> str:
    return f"{server_url.rstrip('/')}/attendance"


def blend_page_url(server_url: str) -> str:
    return f"{server_url.rstrip('/')}/blend"


def viscosity_page_url(server_url: str) -> str:
    return f"{server_url.rstrip('/')}/viscosity"


def blend_records_page_url(server_url: str) -> str:
    # 배합 기록(현황) — 책임자가 미확인 증량을 여기서 확인 처리한다. ?unacked=1 로
    # 미확인만 걸러 연다(전체 목록에서 찾아 헤매지 않게, status.js 딥링크).
    return f"{server_url.rstrip('/')}/status?unacked=1"


def home_page_url(server_url: str) -> str:
    # 공용 홈(런처) — 여기서 근태·반제품 제조·점도로 이동한다.
    return f"{server_url.rstrip('/')}/"


def version_api_url(server_url: str) -> str:
    # 서버 생존 확인용 경량 엔드포인트(자동 새로고침이 쓰는 것과 동일).
    return f"{server_url.rstrip('/')}/api/version"


def _now() -> _dt.datetime:
    return _dt.datetime.now()


def open_in_browser(url: str) -> None:
    webbrowser.open_new_tab(url)


class TrayApp:
    def __init__(self) -> None:
        self.logger = setup_logger()
        self.config = Config.load()
        # 알림 시각을 설정에서 스케줄로 주입 — 야간 슬롯 포함(2026-08-14).
        schedule.set_alert_hours(self.config.alert_hours)
        self._icon: pystray.Icon | None = None
        # '이번 근무 동안 끄기' — 이 시각(다음 교대)까지 알림을 띄우지 않는다. None=켜짐.
        self._alert_mute_until: _dt.datetime | None = None
        self.alert_popup = AttendanceAlertPopupManager(
            on_confirm=self._open_popup_target,
            on_dismiss_today=self._mute_alerts_for_today,
        )
        # 알림 폴러는 항상 떠 있고, 근태/점도 각각의 게이트로 on/off 된다.
        # (config 개별 토글 + '이번 근무 동안 끄기' 뮤트 두 조건을 모두 만족해야 발송)
        self.alert_poller = AttendanceAlertPoller(
            config=self.config,
            present_alert=self.alert_popup.show,
            is_enabled_getter=self._attendance_active,
            clear_alert=lambda: self.alert_popup.clear("attendance"),
        )
        self.viscosity_poller = ViscosityAlertPoller(
            config=self.config,
            present_alert=self.alert_popup.show,
            is_enabled_getter=self._viscosity_active,
            clear_alert=lambda: self.alert_popup.clear("viscosity"),
        )
        # 증량 미확인은 슬롯이 아니라 완만한 주기(기본 10분)로 폴링해, 미확인이 남는 동안 반복 알림.
        self.rescale_poller = RescaleAlertPoller(
            config=self.config,
            present_alert=self.alert_popup.show,
            is_enabled_getter=self._rescale_active,
            clear_alert=lambda: self.alert_popup.clear("rescale"),
        )
        # 저울은 포트·HTTP 서버를 잡으므로 토글 시 실제 start/stop 한다.
        self.scale = ScaleService(self.logger)
        self._scale_watch_stop = threading.Event()
        self._scale_notice_at: dict[str, float] = {}
        self._scale_retry_at = 0.0
        # 흩어진 토글/버튼을 모은 단일 설정 창(팝업 UI 스레드에서 생성).
        self.settings = SettingsWindow(self)

    def run(self) -> None:
        if pystray is None:
            raise RuntimeError(
                "pystray is required to run the tray client. "
                "Install test dependencies with `pip install -r requirements-dev.txt`."
            ) from _PYSTRAY_IMPORT_ERROR
        self.logger.info(
            "starting %s (server=%s, attendance=%s, viscosity=%s, rescale=%s, scale=%s)",
            TRAY_TITLE, self.config.server_url,
            self.config.attendance_alerts_enabled, self.config.viscosity_alerts_enabled,
            self.config.rescale_alerts_enabled, self.config.scale_enabled,
        )
        autostart.ensure_default_on_first_run()

        self.alert_popup.start()
        self.alert_poller.start()
        self.viscosity_poller.start()
        self.rescale_poller.start()
        if self.config.scale_enabled:
            self.scale.start()
        threading.Thread(target=self._scale_watch_loop, name="scale-watch", daemon=True).start()

        self._icon = pystray.Icon(
            "irms_field",
            icon=load_icon_image(),
            title=TRAY_TITLE,
            menu=self._build_menu(),
        )
        try:
            self._icon.run()
        finally:
            self.logger.info("shutting down")
            self.alert_popup.stop()
            self.alert_poller.stop()
            self.viscosity_poller.stop()
            self.rescale_poller.stop()
            self._scale_watch_stop.set()
            self.scale.stop()

    # ── 알림 on/off 상태 ─────────────────────────────────────────
    def _alerts_enabled_today(self) -> bool:
        """'이번 근무 동안 끄기' 뮤트 기준 — 다음 교대 시각(07시·19시)이 지나면 다시 켜진다.

        종전엔 자정까지 꺼져서, 공용 PC 에서 주간 근무자가 누른 '오늘은 그만'이
        야간 근무자 알림(21시·01시)까지 막았다(2026-12-08 검토).
        """
        if self._alert_mute_until is None:
            return True
        return _now() >= self._alert_mute_until

    def _attendance_active(self) -> bool:
        return self.config.attendance_alerts_enabled and self._alerts_enabled_today()

    def _viscosity_active(self) -> bool:
        return self.config.viscosity_alerts_enabled and self._alerts_enabled_today()

    def _rescale_active(self) -> bool:
        # 증량 미확인은 '근무 동안 끄기'로 꺼지지 않는다 — 책임자가 확인할 때까지 남는
        # 일이라, 작업자가 근태 알림을 끄면서 함께 지우면 안 된다(2026-12-08 결정).
        return self.config.rescale_alerts_enabled

    def _any_alert_enabled(self) -> bool:
        # '근무 동안 끄기'의 대상(근태·점도)이 하나라도 켜져 있어야 메뉴가 의미 있다.
        return self.config.attendance_alerts_enabled or self.config.viscosity_alerts_enabled

    def _save_config(self) -> None:
        try:
            self.config.save()
        except OSError as exc:
            self.logger.warning("config save failed: %s", exc)

    def _build_menu(self) -> Menu:
        # 자주 쓰는 동작만 위에, '설정…'은 맨 아래로(눈에 덜 띄게). 더블클릭 단축 없음
        # → 트레이 아이콘을 눌러도 설정이 바로 열리지 않는다(우클릭 메뉴에서만 접근).
        return Menu(
            MenuItem("홈 화면 열기", self._open_home),
            Menu.SEPARATOR,
            MenuItem(
                lambda _item: (
                    f"근태·점도 알림 {schedule.next_shift_change(_now()).hour}시까지 끄기"
                    if self._alerts_enabled_today()
                    else "근태·점도 알림 다시 켜기"
                ),
                self._toggle_alert_mute_today,
                enabled=lambda _item: self._any_alert_enabled(),
            ),
            MenuItem("근태 알림 바로 확인", self._show_attendance_anomalies),
            MenuItem("점도 알림 바로 확인", self._show_viscosity_reminders),
            MenuItem("증량 알림 바로 확인", self._show_rescale_alerts),
            Menu.SEPARATOR,
            MenuItem("설정…", self._open_settings),
            MenuItem("종료", self._quit),
        )

    # ── 설정 창 ──────────────────────────────────────────────────
    def _open_settings(self, _icon, _item) -> None:
        # 설정 UI 는 팝업이 소유한 Tkinter 스레드에서 생성한다(스레드 안전).
        self.alert_popup.run_on_ui(self.settings.open)

    def apply_settings(
        self,
        *,
        attendance_alerts: bool,
        viscosity_alerts: bool,
        rescale_alerts: bool,
        scale_enabled: bool,
        server_url: str,
        autostart_enabled: bool,
        tray_api_token: str | None = None,
        alert_hours: list | None = None,
        verify_server: bool = True,
    ) -> None:
        """설정 창의 '저장'에서 호출 — 값 반영·저장·저울 lifecycle·자동실행 일괄 적용."""
        self.config.attendance_alerts_enabled = bool(attendance_alerts)
        if alert_hours is not None:
            applied = schedule.set_alert_hours(alert_hours)
            self.config.alert_hours = list(applied)
        self.config.viscosity_alerts_enabled = bool(viscosity_alerts)
        self.config.rescale_alerts_enabled = bool(rescale_alerts)
        cleaned_url = (server_url or "").strip()
        if cleaned_url:
            self.config.server_url = cleaned_url
        if tray_api_token is not None:
            # 빈 값 허용 = 토큰 미사용(기본). 서버가 토큰을 요구할 때만 채운다.
            self.config.tray_api_token = str(tray_api_token).strip()

        want_scale = bool(scale_enabled)
        if want_scale != self.config.scale_enabled:
            self.config.scale_enabled = want_scale
            # 저울 연결은 시리얼 탐지로 몇 초 걸릴 수 있어 UI 스레드를 막지 않도록 분리.
            def _apply_scale() -> None:
                if want_scale:
                    ok = self.scale.start()
                    self.logger.info("scale %s (settings)", "started" if ok else "start failed")
                else:
                    self.scale.stop()
                    self.logger.info("scale stopped (settings)")
            threading.Thread(target=_apply_scale, name="scale-apply", daemon=True).start()

        self._save_config()
        try:
            autostart.set_enabled(bool(autostart_enabled))
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("autostart set failed: %s", exc)
        self.logger.info(
            "settings applied: attendance=%s viscosity=%s rescale=%s scale=%s server=%s token=%s",
            self.config.attendance_alerts_enabled, self.config.viscosity_alerts_enabled,
            self.config.rescale_alerts_enabled, self.config.scale_enabled, self.config.server_url,
            "set" if self.config.tray_api_token else "none",
        )
        if self._icon is not None:
            self._icon.update_menu()
        if verify_server:
            # 주소 오타를 저장 직후에 알 수 있게 — 실패해도 저장은 이미 끝났다(차단 없음).
            threading.Thread(
                target=self._verify_server_connection,
                args=(self.config.server_url,),
                name="server-check",
                daemon=True,
            ).start()

    # ── 서버 연결 확인 ───────────────────────────────────────────
    def _verify_server_connection(self, server_url: str) -> None:
        """GET /api/version 으로 서버 생존만 확인하고 결과를 안내 팝업으로 알린다."""
        url = version_api_url(server_url)
        try:
            resp = requests.get(url, timeout=SERVER_CHECK_TIMEOUT_SECONDS)
            resp.raise_for_status()
        except Exception as exc:  # noqa: BLE001 - 확인 실패가 앱 동작을 막지 않는다
            self.logger.warning("server check failed: %s (%s)", url, exc)
            self._show_info_popup(
                "서버 응답 없음",
                "서버가 응답하지 않습니다. 주소를 확인하세요.",
                [server_url],
            )
            return
        self.logger.info("server check ok: %s", url)
        self._show_info_popup("서버 연결 확인됨", "서버에 연결했습니다.", [server_url])

    # ── 저울 상태 감시 ───────────────────────────────────────────
    def _scale_watch_loop(self) -> None:
        while not self._scale_watch_stop.wait(SCALE_WATCH_INTERVAL_S):
            try:
                self.check_scale_health()
            except Exception as exc:  # noqa: BLE001 - 감시가 앱을 죽이지 않는다
                self.logger.warning("scale watch failed: %s", exc)

    def check_scale_health(self, now: float | None = None) -> None:
        """저울이 자주 끊기거나 다른 프로그램 때문에 못 켜졌으면 알린다(같은 알림은 1시간에 한 번).
        포트를 쥔 프로그램이 끝나면 저울 기능을 다시 켠다."""
        now = time.time() if now is None else now
        if not self.config.scale_enabled:
            return
        if (
            self.scale.port_held
            and not self.scale.running
            and now - self._scale_retry_at >= SCALE_RETRY_INTERVAL_S
        ):
            self._scale_retry_at = now
            if self.scale.http_port_free():
                ok = self.scale.start()
                self.logger.info("scale restart after port freed: %s", "ok" if ok else "failed")
        for problem in self.scale.problems(now):
            last = self._scale_notice_at.get(problem["key"])
            if last is not None and now - last < SCALE_NOTICE_REPEAT_S:
                continue
            self._scale_notice_at[problem["key"]] = now
            self.logger.warning("scale notice: %s", problem["summary"])
            self._show_info_popup(problem["title"], problem["summary"], problem["lines"])

    def _show_info_popup(self, title: str, summary: str, lines: list[str] | None = None) -> None:
        """안내 팝업 — 팝업 매니저의 큐를 거치므로 어느 스레드에서 불러도 안전하다."""
        self.alert_popup.show(build_info_popup_payload(title, summary, lines))

    def open_logs_folder(self) -> None:
        path = logs_dir()
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])

    # ── 이번 근무 동안 끄기(뮤트) ────────────────────────────────
    def _mute_alerts_for_today(self) -> None:
        self._alert_mute_until = schedule.next_shift_change(_now())
        self.logger.info("field alerts muted until %s", self._alert_mute_until.isoformat(timespec="minutes"))
        if self._icon is not None:
            self._icon.update_menu()

    def _enable_alerts_today(self) -> None:
        self._alert_mute_until = None
        self.logger.info("field alerts re-enabled")
        if self._icon is not None:
            self._icon.update_menu()

    def _toggle_alert_mute_today(self, _icon, _item) -> None:
        if self._alerts_enabled_today():
            self._mute_alerts_for_today()
        else:
            self._enable_alerts_today()

    # ── 액션 ─────────────────────────────────────────────────────
    def _manual_check_feedback(self, label: str, status: str) -> None:
        """수동 '바로 확인' 결과 안내 — '알림 없음'과 '서버 죽음'을 구분해 준다.

        알림을 실제로 띄운 경우(FEEDBACK_ALERTED)엔 그 팝업이 곧 결과이므로 조용히 넘어간다.
        """
        if status == FEEDBACK_ALERTED:
            return
        if status == FEEDBACK_FAILED:
            self._show_info_popup(
                f"{label} 확인 실패",
                "서버에 연결하지 못했습니다. 설정에서 주소를 확인하세요.",
                [self.config.server_url],
            )
            return
        self._show_info_popup(f"{label} 확인", "현재 알림이 없습니다.")

    def _show_attendance_anomalies(self, _icon, _item) -> None:
        self.logger.info("manual attendance anomaly check requested")
        self.alert_poller.trigger_once(
            on_feedback=lambda status: self._manual_check_feedback("근태 알림", status)
        )

    def _show_viscosity_reminders(self, _icon, _item) -> None:
        self.logger.info("manual viscosity reminder check requested")
        self.viscosity_poller.trigger_once(
            on_feedback=lambda status: self._manual_check_feedback("점도 알림", status)
        )

    def _show_rescale_alerts(self, _icon, _item) -> None:
        self.logger.info("manual rescale alert check requested")
        self.rescale_poller.trigger_once(
            on_feedback=lambda status: self._manual_check_feedback("증량 알림", status)
        )

    def _open_popup_target(self, payload: PopupPayload) -> None:
        if payload.action_key == "info":
            # 안내 팝업의 '확인'은 창만 닫는다(열 페이지 없음).
            return
        if payload.action_key == "viscosity":
            self._open_viscosity()
            return
        if payload.action_key == "rescale":
            self._open_blend_records()
            return
        self._open_attendance()

    def _open_attendance(self) -> None:
        url = attendance_page_url(self.config.server_url)
        try:
            open_in_browser(url)
            self.logger.info("attendance page opened: %s", url)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("open attendance failed: %s", exc)

    def _open_viscosity(self) -> None:
        url = viscosity_page_url(self.config.server_url)
        try:
            open_in_browser(url)
            self.logger.info("viscosity page opened: %s", url)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("open viscosity failed: %s", exc)

    def _open_blend_records(self) -> None:
        url = blend_records_page_url(self.config.server_url)
        try:
            open_in_browser(url)
            self.logger.info("blend records page opened: %s", url)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("open blend records failed: %s", exc)

    def _open_home(self, _icon, _item) -> None:
        # 공용 홈 하나로 이동 — 근태·반제품 제조·점도는 여기서 골라 들어간다.
        url = home_page_url(self.config.server_url)
        try:
            open_in_browser(url)
            self.logger.info("home page opened: %s", url)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("open home failed: %s", exc)

    def _quit(self, icon, _item) -> None:
        def _stop() -> None:
            icon.stop()

        threading.Thread(target=_stop, daemon=True).start()


_INSTANCE_LOCK = None  # 프로세스 생존 동안 뮤텍스 핸들 보관(GC 되면 해제됨)


def acquire_single_instance() -> bool:
    """중복 실행 방지 — 이미 실행 중이면 False. Windows 명명 뮤텍스 사용.

    현장 도우미(트레이+저울)가 두 번 뜨면 같은 COM 포트를 두고 다투다 한 쪽이
    '포트 사용 중'으로 실패한다. 두 번째 실행을 애초에 막는다.
    """
    global _INSTANCE_LOCK
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        ERROR_ALREADY_EXISTS = 183
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, "IRMS-Notice-SingleInstance")
        if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            return False
        _INSTANCE_LOCK = handle  # 핸들 보관(닫히면 뮤텍스 해제)
        return True
    except Exception:  # noqa: BLE001 - 뮤텍스 실패 시엔 막지 않고 진행
        return True


def main() -> None:
    if not acquire_single_instance():
        # 이미 실행 중 — 조용히 종료(트레이에 하나만 유지)
        try:
            from .logger import setup_logger
            setup_logger().warning("이미 실행 중이라 중복 실행을 종료합니다.")
        except Exception:  # noqa: BLE001
            pass
        return
    from .fonts import enable_dpi_awareness
    enable_dpi_awareness()
    TrayApp().run()


if __name__ == "__main__":
    main()
