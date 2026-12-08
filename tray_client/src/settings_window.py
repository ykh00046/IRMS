"""설정 창 — 흩어진 토글/버튼을 한 창으로.

트레이 메뉴에 버튼을 계속 늘리는 대신, 근태·점도 알림 개별 on/off, 저울 연동(+상태·재연결),
서버 주소, 부팅 자동 실행을 이 창 하나에서 관리한다. Tkinter Toplevel 이며 팝업 매니저가
소유한 UI 스레드에서 생성/조작된다(TrayApp.open_settings → popup.run_on_ui).
"""

from __future__ import annotations

import logging
from typing import Any

try:
    import tkinter as tk
except ImportError:  # pragma: no cover - 헤드리스/비GUI 환경
    tk = None  # type: ignore[assignment]

from . import autostart
from .version import __version__

logger = logging.getLogger("irms_notice")

# 웹 BRM DESIGN.md 토큰과 같은 값(남색 한 가지가 '누를 것').
_BG = "#ffffff"
_TEXT = "#15233f"           # --text-primary
_MUTED = "#56627b"          # --text-secondary (버전 바닥글 전용)
_ACCENT = "#1b4079"         # --brand
_ACCENT_STRONG = "#143160"  # --brand-strong
_FONT = "Malgun Gothic"


class SettingsWindow:
    """단일 설정 창(재사용). open() 은 반드시 UI(Tkinter) 스레드에서 호출된다."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._win: Any = None
        self._att_var: Any = None
        self._vis_var: Any = None
        self._rescale_var: Any = None
        self._scale_var: Any = None
        self._autostart_var: Any = None
        self._server_var: Any = None
        self._token_var: Any = None
        self._scale_status: Any = None

    # UI 스레드에서 호출됨 (popup.run_on_ui 경유)
    def open(self, root: Any) -> None:
        if tk is None or root is None:
            logger.warning("settings window unavailable: tkinter/root missing")
            return
        if self._win is not None:
            try:
                self._win.deiconify()
                self._win.lift()
                self._win.focus_force()
                return
            except tk.TclError:
                self._win = None

        cfg = self._app.config
        win = tk.Toplevel(root)
        win.title("IRMS 현장 도우미 설정")
        win.configure(bg=_BG)
        win.resizable(False, False)
        win.attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self._close)
        self._win = win

        pad = tk.Frame(win, bg=_BG, padx=24, pady=20)
        pad.pack(fill="both", expand=True)
        pad.grid_columnconfigure(1, weight=1)

        self._att_var = tk.BooleanVar(value=bool(cfg.attendance_alerts_enabled))
        self._vis_var = tk.BooleanVar(value=bool(cfg.viscosity_alerts_enabled))
        self._rescale_var = tk.BooleanVar(value=bool(cfg.rescale_alerts_enabled))
        self._scale_var = tk.BooleanVar(value=bool(cfg.scale_enabled))
        self._autostart_var = tk.BooleanVar(value=autostart.is_enabled())
        self._server_var = tk.StringVar(value=str(cfg.server_url or ""))
        self._token_var = tk.StringVar(value=str(getattr(cfg, "tray_api_token", "") or ""))
        # 알림 시각 — 쉼표로 구분한 24시간제 시(時). 야간 근무 대응(2026-08-14).
        # 잘못 입력하면 저장 시 유효값만 남긴다(전부 무효면 기존 값 유지).
        self._hours_var = tk.StringVar(
            value=", ".join(str(h) for h in (cfg.alert_hours or []))
        )

        # 라벨 | 입력 두 칸(2026-12-08). 종전엔 입력칸이 창 끝까지 닿고 입력 예시가
        # 라벨 괄호 안에 끼어 있었다.
        row = self._section(pad, 0, "알림")
        row = self._check(pad, row, "근태 알림 받기", self._att_var)
        row = self._check(pad, row, "점도 알림 받기", self._vis_var)
        row = self._check(pad, row, "증량 확인 알림 받기", self._rescale_var)
        row = self._field(pad, row, "알림 시각", self._hours_var, hint="24시간제, 쉼표로 구분. 예: 1, 9, 13, 16, 21")

        row = self._section(pad, row, "저울 연동")
        row = self._check(pad, row, "저울 연동 사용 (저울 있는 PC에서만)", self._scale_var)
        # 상태 글이 길면(포트·기종·속도) 버튼을 밀어냈다 — 상태는 한 줄, 버튼은 다음 줄.
        self._scale_status = tk.Label(
            pad, text=self._app.scale.status_line(), bg=_BG, fg=_TEXT, font=(_FONT, 10),
            anchor="w", justify="left", wraplength=320,
        )
        self._scale_status.grid(row=row, column=0, columnspan=3, sticky="w", pady=(2, 0))
        row += 1
        self._button(pad, "다시 연결", self._reconnect).grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 0))
        row += 1

        row = self._section(pad, row, "일반")
        row = self._field(pad, row, "서버 주소", self._server_var)
        # 서버가 트레이 토큰을 요구하도록 설정된 경우에만 채운다. 비워두면 미사용(기본).
        row = self._field(pad, row, "트레이 토큰", self._token_var, hint="서버가 요구할 때만 넣습니다.", show="*")
        row = self._check(pad, row, "부팅 시 자동 실행", self._autostart_var)
        self._button(pad, "로그 폴더 열기", self._open_logs).grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 0))
        row += 1

        buttons = tk.Frame(pad, bg=_BG)
        buttons.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(22, 0))
        tk.Button(
            buttons, text="저장", command=self._save, relief="flat", bd=0,
            bg=_ACCENT, fg="#ffffff", activebackground=_ACCENT_STRONG, activeforeground="#ffffff",
            font=(_FONT, 10, "bold"), padx=20, pady=7, cursor="hand2",
        ).pack(side="left")
        self._button(buttons, "닫기", self._close).pack(side="left", padx=(8, 0))
        # 버전 표기 — 현장 문의 시 설치본 확인용(version.py 단일 소스). 바닥글이라 흐린 색.
        tk.Label(
            buttons, text=f"버전 {__version__}", bg=_BG, fg=_MUTED, font=(_FONT, 9),
        ).pack(side="right")

        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        win.deiconify()
        win.lift()
        win.focus_force()

    # ── 위젯 헬퍼 ── (각자 다음 줄 번호를 돌려준다)
    def _section(self, parent: Any, row: int, title: str) -> int:
        tk.Label(
            parent, text=title, bg=_BG, fg=_TEXT, font=(_FONT, 12, "bold"), anchor="w",
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0 if row == 0 else 18, 6))
        return row + 1

    def _check(self, parent: Any, row: int, label: str, var: Any) -> int:
        tk.Checkbutton(
            parent, text=label, variable=var, bg=_BG, fg=_TEXT, font=(_FONT, 10),
            activebackground=_BG, anchor="w", padx=0, selectcolor="#ffffff",
        ).grid(row=row, column=0, columnspan=3, sticky="w")
        return row + 1

    def _field(self, parent: Any, row: int, label: str, var: Any, *, hint: str = "", show: str = "") -> int:
        tk.Label(parent, text=label, bg=_BG, fg=_TEXT, font=(_FONT, 10), anchor="w").grid(
            row=row, column=0, sticky="w", padx=(0, 16), pady=(6, 0)
        )
        tk.Entry(
            parent, textvariable=var, font=(_FONT, 10), width=30, show=show,
            relief="flat", bd=0, highlightthickness=1,
            highlightbackground="#d6dce7", highlightcolor="#1b4079",
        ).grid(row=row, column=1, columnspan=2, sticky="ew", pady=(6, 0), ipady=3)
        if hint:
            tk.Label(parent, text=hint, bg=_BG, fg=_TEXT, font=(_FONT, 9), anchor="w").grid(
                row=row + 1, column=1, columnspan=2, sticky="w", pady=(2, 0)
            )
            return row + 2
        return row + 1

    def _button(self, parent: Any, text: str, command: Any) -> Any:
        # 연한 테두리 1px — Tk 의 relief="solid" 는 검은 굵은 선이 된다.
        frame = tk.Frame(parent, bg="#d6dce7", padx=1, pady=1)
        tk.Button(
            frame, text=text, command=command, relief="flat", bd=0, highlightthickness=0,
            bg=_BG, fg=_TEXT, activebackground="#eef2f8", activeforeground=_TEXT,
            font=(_FONT, 10), padx=12, pady=4, cursor="hand2",
        ).pack()
        return frame

    # ── 동작 ──
    def _reconnect(self) -> None:
        try:
            self._app.scale.reconnect()
            if self._win is not None:
                self._win.after(1500, self._refresh_status)
        except Exception as exc:  # noqa: BLE001
            logger.warning("settings reconnect failed: %s", exc)

    def _refresh_status(self) -> None:
        if self._scale_status is not None:
            try:
                self._scale_status.configure(text=self._app.scale.status_line())
            except tk.TclError:
                pass

    def _open_logs(self) -> None:
        try:
            self._app.open_logs_folder()
        except Exception as exc:  # noqa: BLE001
            logger.warning("settings open logs failed: %s", exc)

    def _save(self) -> None:
        try:
            self._app.apply_settings(
                attendance_alerts=bool(self._att_var.get()),
                viscosity_alerts=bool(self._vis_var.get()),
                rescale_alerts=bool(self._rescale_var.get()),
                scale_enabled=bool(self._scale_var.get()),
                server_url=str(self._server_var.get()),
                autostart_enabled=bool(self._autostart_var.get()),
                tray_api_token=str(self._token_var.get()),
                alert_hours=self._parse_hours(str(self._hours_var.get())),
            )
            self._refresh_status()
        except Exception as exc:  # noqa: BLE001
            logger.warning("settings save failed: %s", exc)
        self._close()

    @staticmethod
    def _parse_hours(raw: str) -> list | None:
        """"1, 9, 13" 형태 입력 → 시각 리스트. 유효값이 하나도 없으면 None(기존 유지)."""
        hours = []
        for part in (raw or "").replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                value = int(part)
            except ValueError:
                continue
            if 0 <= value <= 23:
                hours.append(value)
        return sorted(set(hours)) or None

    def _close(self) -> None:
        if self._win is not None:
            try:
                self._win.destroy()
            except tk.TclError:
                pass
            self._win = None
