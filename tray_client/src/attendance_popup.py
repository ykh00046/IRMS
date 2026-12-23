from __future__ import annotations

import datetime as _dt
import logging
import queue
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

try:
    import tkinter as tk
except ImportError:
    tk = None  # type: ignore[assignment]

from . import fonts, schedule


logger = logging.getLogger("irms_notice")

# ── 모양 ──────────────────────────────────────────────────────────────
# 색은 웹 BRM 의 DESIGN.md 토큰에서 가져온다(남색 한 가지가 '누를 것'). 종전 팝업은
# 종류마다 색(근태 파랑·점도 청록·증량 주황)과 연한 알약 배지, 색 점을 썼는데, 그 색엔
# 뜻이 없었고 BRM 에서 온 창이라는 단서도 없었다(2026-12-08 디자인 검토).
# 종류 구분은 글자로 한다. 증량은 안내 줄이 '책임자가 … 확인하면'이라고 적고 버튼을 한 단계 낮춘다.
FONT = fonts.FALLBACK_FAMILY  # UI 스레드가 시작하면 Pretendard 로 바뀐다(fonts.load_brand_font)
FS_TITLE = 13      # 창 제목
FS_SECTION = 12    # 섹션 제목
FS_BODY = 11       # 본문·표·버튼
FS_FOOT = 9        # 바닥글(확인 시각)만

POPUP_MAX_NAMES = 3
POPUP_MAX_ROWS = 8
POPUP_MAX_LOTS = 5
# 창 폭은 알림 종류와 관계없이 하나(배율 100% 기준 px). 종전엔 내용에 맞춰 폭이 제각각이라
# 알림마다 창 크기가 달라 어색했다(2026-12-08). 긴 줄은 이 폭 안에서 줄을 바꾼다.
POPUP_WIDTH = 460
POPUP_MARGIN_X = 24
POPUP_MARGIN_Y = 24
QUEUE_POLL_MS = 100

PANEL_BG = "#ffffff"
PANEL_TEXT = "#15233f"        # --text-primary
TEXT_SECONDARY = "#56627b"    # --text-secondary (바닥글 전용)
BORDER_STRONG = "#d6dce7"     # --border-strong
BORDER_SUBTLE = "#e7ebf2"     # --border-subtle
TABLE_HEADER_BG = "#eef2f8"   # --bg-surface-300
TABLE_ROW_ALT = "#f1f4f9"     # --bg-page
BRAND = "#1b4079"             # --brand
BRAND_STRONG = "#143160"      # --brand-strong
SECONDARY_HOVER = "#eef2f8"

# 알림 종류. 여러 종류가 함께 오면 한 창에 이 순서로 쌓는다 — 증량(책임자 처리)이 맨 위.
KIND_ORDER = ("rescale", "viscosity", "attendance", "info")
# '이번 근무 동안 끄기'가 끄는 종류. 증량은 책임자가 확인할 때까지 끌 수 없다 —
# 작업자가 근태 알림이 귀찮아 누른 끄기가 책임자 몫까지 지우지 않게(2026-12-08 결정).
MUTABLE_KINDS = ("attendance", "viscosity")

# 수동 '바로 확인'(trigger_once) 결과 코드 — 폴러가 콜백으로 돌려주고, 트레이가
# 안내 팝업 여부를 결정한다. 자동(슬롯/주기) 폴링은 콜백이 없어 영향이 없다.
FEEDBACK_ALERTED = "alerted"  # 알림 팝업을 띄웠음 → 추가 안내 불필요
FEEDBACK_EMPTY = "empty"      # 폴링 성공 + 대상 0건
FEEDBACK_FAILED = "failed"    # 서버 연결/응답 실패


def emit_feedback(on_feedback: Callable[[str], None] | None, status: str) -> None:
    """피드백 콜백을 안전하게 호출 — 콜백 오류가 폴러 스레드를 죽이지 않게."""
    if on_feedback is None:
        return
    try:
        on_feedback(status)
    except Exception as exc:  # noqa: BLE001
        logger.exception("manual check feedback failed: %s", exc)


@dataclass(frozen=True, slots=True)
class PopupPayload:
    title: str
    badge_text: str
    summary: str
    lines: list[str]
    table_rows: list[dict[str, str]] = field(default_factory=list)
    accent: str = "live"
    action_key: str = "attendance"
    confirm_text: str = "확인"
    # 창에 보이는 안내 한 줄 — 누가·무엇을 하면 이 알림이 사라지는지. summary 는 로그용.
    guide: str = ""


def _display_name(item: dict[str, Any]) -> str:
    name = str(item.get("name") or "").strip()
    emp_id = str(item.get("emp_id") or "").strip()
    return name or emp_id or "확인 필요"


def _privacy_safe_line(item: dict[str, Any]) -> str:
    return f"{_display_name(item)} 인원 근태 확인"


def _privacy_safe_lines(items: list[dict[str, Any]], total: int) -> list[str]:
    visible = items[:POPUP_MAX_NAMES]
    lines = [_privacy_safe_line(item) for item in visible]
    remaining = max(0, total - len(visible))
    if remaining > 0:
        lines.append(f"+{remaining}명")
    if not lines:
        lines.append("근태 확인이 필요한 인원이 없습니다.")
    return lines


# 공용 PC 팝업에는 개인의 지각·조퇴 사정을 적지 않는다(2026-08-19 사용자 결정) —
# 이름과 함께 뜨는 창이라 지나가는 사람도 본다. 트레이는 "처리할 게 있다"는 신호만
# 주고, 원문 사유·해설은 책임자 로그인이 필요한 근태 화면이 보여준다.
# 내용은 두 가지뿐: 타각이 빠진 것(출/퇴근 미타각)과 그 밖의 전부(근태 이상).
# 출근/퇴근 어느 쪽인지도 여기서는 가르지 않는다(같은 결정 — 담당자가 근태 화면에서 본다).
_MISSING_PUNCH_CONTENT = "출/퇴근 미타각"
_GENERIC_CONTENT = "근태 이상"
_MISSING_PUNCH_MARKERS = ("미타각", "출근 누락", "퇴근 누락")


def _mask_issue(text: str) -> str:
    """제목·사유 문구를 두 종류로 접는다 — 타각 누락이면 '출/퇴근 미타각', 아니면 '근태 이상'."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    if any(marker in cleaned for marker in _MISSING_PUNCH_MARKERS):
        return _MISSING_PUNCH_CONTENT
    return _GENERIC_CONTENT


def _detail_content(detail: dict[str, Any]) -> str:
    """상세 한 건의 '내용' 한 칸 — '출/퇴근 미타각' 또는 '근태 이상' 둘 중 하나.

    서버는 유형 제목(content)과 판정 원문 사유(extra_content)를 따로 준다
    (anomaly._anomaly_detail). 종전 팝업은 '구분(번호) / 내용 / 추가 내용' 세 칸이었는데,
    번호는 설명 없는 내부 분류값이고 추가 내용은 제목의 반복이거나 '지각 미처리' 같은
    개인 사정이었다(2026-08-19 사용자 지적). 그래서 한 칸으로 줄이고 원문 사유는 싣지
    않으며, 제목도 타각 누락 여부만 남긴다.
    """
    # 제목과 원문 사유를 합쳐 판정 — 제목이 없거나 다른 말로 된 항목도 사유에
    # '출근 누락/퇴근 누락'이 있으면 타각 누락으로 본다.
    combined = " ".join(
        str(detail.get(key) or "").strip() for key in ("content", "extra_content")
    ).strip()
    return _mask_issue(combined) or _GENERIC_CONTENT


def _issues_content(issues: list[Any]) -> str:
    """상세가 없는 항목(구서버)의 원문 사유 목록 — 같은 두 종류로 접고 중복은 뺀다."""
    seen: list[str] = []
    for issue in issues:
        masked = _mask_issue(str(issue))
        if masked and masked not in seen:
            seen.append(masked)
    return " / ".join(seen)


def _detail_rows(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for item in items:
        details = list(item.get("details") or [])
        if not details:
            rows.append(
                {
                    "emp_id": str(item.get("emp_id") or ""),
                    "name": _display_name(item),
                    "department": str(item.get("department") or ""),
                    "date": ", ".join(str(date) for date in item.get("dates") or []),
                    "content": _issues_content(list(item.get("issues") or [])),
                }
            )
            continue
        for detail in details:
            rows.append(
                {
                    "emp_id": str(item.get("emp_id") or ""),
                    "name": _display_name(item),
                    "department": str(item.get("department") or ""),
                    "date": str(detail.get("display_date") or str(detail.get("date") or "")[-5:]),
                    "content": _detail_content(detail),
                }
            )
    return rows


def build_live_popup_payload(payload: dict[str, Any]) -> PopupPayload:
    items = list(payload.get("items") or [])
    total = max(int(payload.get("total") or len(items)), len(items))
    table_rows = _detail_rows(items)
    row_total = max(len(table_rows), total)
    overflow = max(0, row_total - POPUP_MAX_ROWS)
    lines: list[str] = []
    if overflow > 0:
        lines.append(f"외 {overflow}건")
    elif not table_rows:
        lines = _privacy_safe_lines(items, total)
    return PopupPayload(
        title="근태 미처리",
        badge_text=f"{row_total}건" if row_total else "",
        summary="이번 달 미처리 근태 특이사항을 확인해주세요. 상세 사유는 근태 화면에서 확인하세요.",
        lines=lines,
        table_rows=table_rows[:POPUP_MAX_ROWS],
        action_key="attendance",
        confirm_text="근태 화면 열기",
        guide="근태 화면에서 처리하면 알림이 사라집니다.",
    )


def build_test_popup_payload() -> PopupPayload:
    items = [{"name": "홍길동"}, {"name": "김현장"}]
    return PopupPayload(
        title="근태 알림 시험",
        badge_text="시험",
        summary="팝업 표시와 버튼 동작을 확인하세요.",
        lines=_privacy_safe_lines(items, len(items)),
        accent="test",
        action_key="attendance",
        confirm_text="근태 화면 열기",
    )


def build_info_popup_payload(
    title: str,
    summary: str,
    lines: list[str] | None = None,
    *,
    badge_text: str = "",
) -> PopupPayload:
    """단순 정보 팝업 — 수동 '바로 확인' 결과·서버 연결 확인 등 안내 전용.

    action_key="info" 라 근태/점도/증량 섹션을 덮어쓰지 않는다. 버튼은 '닫기' 하나뿐이다
    (종전엔 확인·닫기·끄기 셋이 모두 창을 닫았다). 창에 그려지는 건 lines 라 안내 문구를
    첫 줄로 넣는다.
    """
    body = [summary] if summary else []
    body.extend(lines or [])
    return PopupPayload(
        title=title,
        badge_text=badge_text,
        summary=summary,
        lines=body,
        accent="test",
        action_key="info",
        confirm_text="닫기",
    )


def _viscosity_pending_count(item: dict[str, Any]) -> int:
    """품목별 미측정 LOT 수 — 서버가 주는 pending_count(전체 개수) 우선, 없으면
    노출된 pending_lots 길이, 둘 다 없는 구서버 품목은 1건으로 본다."""
    raw = item.get("pending_count")
    if isinstance(raw, int) and raw > 0:
        return raw
    lots = item.get("pending_lots")
    if isinstance(lots, list) and lots:
        return len(lots)
    return 1


def _short_date(value: Any) -> str:
    text = str(value or "").strip()
    return text[5:10] if len(text) >= 10 else text


def _viscosity_lines(items: list[dict[str, Any]]) -> list[str]:
    """미측정 LOT 한 줄씩 — 'APB26112301 · 11-23 배합'. LOT 번호에 제품이 들어 있어
    품목명을 앞에 되풀이하지 않는다. pending_lots 가 없는 구서버는 품목 단위로 적는다.
    서버는 품목당 최대 10건(오래된 순)만 실어 주므로 남은 수는 pending_count 로 센다.
    """
    lines: list[str] = []
    hidden = 0
    for item in items:
        code = str(item.get("code") or item.get("name") or "").strip()
        lots = item.get("pending_lots")
        count = _viscosity_pending_count(item)
        if not isinstance(lots, list) or not lots:
            if len(lines) < POPUP_MAX_LOTS:
                lines.append(f"{code} 점도 미입력")
            else:
                hidden += count
            continue
        shown_here = 0
        for lot in lots:
            lot_no = str((lot or {}).get("product_lot") or "").strip()
            if not lot_no:
                continue
            if len(lines) >= POPUP_MAX_LOTS:
                break
            date = _short_date((lot or {}).get("work_date"))
            lines.append(f"{lot_no} · {date} 배합" if date else lot_no)
            shown_here += 1
        hidden += max(0, count - shown_here)
    if hidden > 0:
        lines.append(f"외 {hidden}건")
    return lines


def build_viscosity_popup_payload(payload: dict[str, Any]) -> PopupPayload:
    """점도 미측정 LOT 알림 — 서버 응답(daily_reading_reminders)의 pending_lots 로
    미측정 LOT 을 한 줄씩 나열한다(LOT 단위 알림, 2026-08-19).

    건수는 품목 수가 아니라 미측정 LOT 총수(pending_count 합) — 실제 해야 할 일의 양.
    """
    items = list(payload.get("items") or [])
    total_lots = sum(_viscosity_pending_count(item) for item in items)
    return PopupPayload(
        title="점도 미측정",
        badge_text=f"{total_lots}건" if items else "",
        summary="측정하지 않은 배합 LOT이 있습니다. 측정 후 등록하거나 측정 불가로 기록하세요.",
        lines=_viscosity_lines(items),
        action_key="viscosity",
        confirm_text="점도 화면 열기",
        guide="점도를 등록하거나 측정 불가로 기록하세요.",
    )


def build_rescale_popup_payload(payload: dict[str, Any]) -> PopupPayload:
    """책임자 미확인 증량·수기 입력 알림 — 기록마다 'LOT · 작업자 · 날짜' 한 줄.

    책임자가 판단에 쓰는 건 누가·언제다. 종전 줄('CSPB (CSPB26120601) 증량 확인 필요')은
    제품 코드를 두 번 쓰고 제목을 되풀이했다(2026-12-08 디자인 검토).
    """
    items = list(payload.get("items") or [])
    count = max(int(payload.get("count") or len(items)), len(items))
    # kind: "rescale"(증량 부재) | "manual"(수기 입력 부재) | "both". 구 서버(kind 없음)는 증량.
    kinds = {str(item.get("kind") or "rescale") for item in items}
    mixed = len(kinds) > 1 or "both" in kinds
    kind_word = {"rescale": "증량", "manual": "수기 입력", "both": "증량·수기 입력"}
    lines: list[str] = []
    for item in items[:POPUP_MAX_NAMES]:
        lot = str(item.get("product_lot") or "").strip()
        head = lot or str(item.get("product_name") or "").strip() or "배합 기록"
        parts = [head]
        worker = str(item.get("worker") or "").strip()
        if worker:
            parts.append(worker)
        date = _short_date(item.get("work_date"))
        if date:
            parts.append(date)
        if mixed:
            parts.append(kind_word.get(str(item.get("kind") or "rescale"), "증량"))
        lines.append(" · ".join(parts))
    remaining = max(0, count - len(lines))
    if remaining > 0:
        lines.append(f"외 {remaining}건")
    if kinds <= {"rescale"}:
        title = "증량 미확인"
    elif kinds <= {"manual"}:
        title = "수기 입력 미확인"
    else:
        title = "증량·수기 입력 미확인"
    return PopupPayload(
        title=title,
        badge_text=f"{count}건" if count else "",
        summary="책임자 확인이 필요한 기록이 있습니다. 배합 기록에서 확인하세요.",
        lines=lines,
        action_key="rescale",
        confirm_text="배합 기록 열기",
        # 현장 작업자가 받는 알림이지만 처리는 책임자 몫이다 — 그걸 알려야 끄려 하지 않는다.
        guide="책임자가 배합 기록에서 확인하면 사라집니다.",
    )


COMPACT_LEVELS = (3, 1)
_MORE_PREFIX = "외 "


def _compact_rows_lines(
    rows: list[dict[str, str]], lines: list[str], limit: int
) -> tuple[list[dict[str, str]], list[str]]:
    """줄 수를 limit 로 줄이고 가린 만큼을 '외 N건'에 더한다(빌더가 붙인 꼬리 포함)."""
    def _tail_count(items: list[str]) -> tuple[list[str], int]:
        if items and items[-1].startswith(_MORE_PREFIX) and items[-1].endswith("건"):
            digits = items[-1][len(_MORE_PREFIX):-1].strip()
            if digits.isdigit():
                return items[:-1], int(digits)
        return items, 0

    body, hidden = _tail_count(list(lines))
    if rows:
        hidden += max(0, len(rows) - limit)
        rows = rows[:limit]
        return rows, ([*body, f"외 {hidden}건"] if hidden else body)
    hidden += max(0, len(body) - limit)
    body = body[:limit]
    return rows, ([*body, f"외 {hidden}건"] if hidden else body)


def _button(parent: Any, text: str, command: Callable[[], None], *, primary: bool) -> Any:
    """버튼 두 가지뿐 — 채운 남색(이 창에서 할 일)과 테두리 흰색(나머지)."""
    assert tk is not None
    if primary:
        return tk.Button(
            parent, text=text, command=command,
            bg=BRAND, fg="#ffffff", activebackground=BRAND_STRONG, activeforeground="#ffffff",
            relief="flat", bd=0, highlightthickness=0, padx=14, pady=6,
            font=(FONT, FS_BODY, "bold"), cursor="hand2",
        )
    # Tk 의 relief="solid" 테두리는 검은 굵은 선이라, 연한 테두리색 틀로 1px 를 두른다.
    frame = tk.Frame(parent, bg=BORDER_STRONG, padx=1, pady=1)
    tk.Button(
        frame, text=text, command=command,
        bg=PANEL_BG, fg=PANEL_TEXT, activebackground=SECONDARY_HOVER, activeforeground=PANEL_TEXT,
        relief="flat", bd=0, highlightthickness=0, padx=13, pady=5,
        font=(FONT, FS_BODY), cursor="hand2",
    ).pack()
    return frame


class AttendanceAlertPopupManager:
    """근태·점도·증량 알림을 한 창에 섹션으로 합쳐 보여주는 팝업 매니저.

    여러 종류가 겹쳐 와도 하나가 다른 하나를 덮어쓰지 않는다. 섹션 모양은 종류가 하나든
    여럿이든 같다(제목·건수·버튼 위치가 창 모양에 따라 바뀌지 않게).
    """

    def __init__(
        self,
        on_confirm: Callable[[PopupPayload], None],
        on_dismiss_today: Callable[[], None],
        now_provider: Callable[[], _dt.datetime] | None = None,
    ) -> None:
        self._on_confirm = on_confirm
        self._on_dismiss_today = on_dismiss_today
        self._now = now_provider or _dt.datetime.now
        # 큐 항목: ("show", payload) | ("call", fn(root)) | ("shutdown", None).
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._root = None
        self._window = None
        self._body = None  # 섹션을 새로 그리는 컨테이너(매 렌더마다 자식 제거 후 재구성)
        # 현재 창에 표시 중인 섹션들. kind(action_key) -> 최신 payload.
        self._sections: dict[str, PopupPayload] = {}
        self._updated_at: _dt.datetime | None = None
        self._drag_from: tuple[int, int] | None = None
        self._moved = False  # 작업자가 끌어 옮겼으면 다시 그려도 그 자리를 지킨다
        # 창이 화면보다 길면 섹션마다 줄 수를 줄여 다시 그린다(배율 150% 노트북 등에서
        # 세 종류가 겹치면 닫기 버튼이 화면 밖으로 나갔다, 2026-12-08).
        self._compact = 0  # 0=그대로, 아니면 섹션당 최대 줄 수
        self._scale = 1.0  # 화면 배율(96 DPI 대비) — 폭·줄바꿈 폭을 맞춘다

    def start(self) -> None:
        if tk is None:
            logger.warning("attendance popup unavailable: tkinter missing")
            return
        with self._start_lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(
                target=self._run,
                name="attendance-popup",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        if self._thread is None:
            return
        self._queue.put(("shutdown", None))
        self._thread.join(timeout=5)

    def show(self, payload: PopupPayload) -> None:
        self.start()
        if self._thread is None:
            logger.warning("attendance popup skipped: ui thread unavailable")
            return
        self._queue.put(("show", payload))

    def clear(self, kind: str) -> None:
        """해결된 종류의 섹션을 떠 있는 창에서 지운다(창이 없으면 아무 일도 없다)."""
        if self._thread is not None:
            self._queue.put(("clear", kind))

    def run_on_ui(self, fn: Callable[[Any], None]) -> None:
        """Tkinter(UI) 스레드에서 fn(root) 를 실행 — 설정 창 등 부가 창 생성용."""
        self.start()
        if self._thread is None:
            logger.warning("ui call skipped: tkinter thread unavailable")
            return
        self._queue.put(("call", fn))

    def _run(self) -> None:
        assert tk is not None
        try:
            root = tk.Tk()
            root.withdraw()
            self._root = root
            # 웹 BRM 과 같은 글꼴. 위젯을 만들기 전에 바꿔야 팝업·설정 창 모두에 적용된다.
            global FONT
            FONT = fonts.load_brand_font(root)
            self._scale = fonts.dpi_scale(root)
            from . import settings_window
            settings_window._FONT = FONT
            root.after(QUEUE_POLL_MS, self._drain_queue)
            root.mainloop()
        except tk.TclError as exc:
            logger.warning("attendance popup ui failed: %s", exc)

    def _drain_queue(self) -> None:
        if self._root is None:
            return
        should_stop = False
        while True:
            try:
                action, payload = self._queue.get_nowait()
            except queue.Empty:
                break
            if action == "shutdown":
                should_stop = True
                break
            if action == "show" and payload is not None:
                self._show_payload(payload)
            elif action == "clear":
                self._clear_section(payload)
            elif action == "call" and callable(payload):
                try:
                    payload(self._root)
                except Exception as exc:  # noqa: BLE001 - 부가 창 오류가 UI 스레드를 죽이지 않게
                    logger.warning("ui call failed: %s", exc)
        if should_stop:
            self._destroy_window()
            self._root.quit()
            self._root.destroy()
            self._root = None
            return
        self._root.after(QUEUE_POLL_MS, self._drain_queue)

    # ── 창 생성 ──────────────────────────────────────────────────
    def _ensure_window(self) -> None:
        assert tk is not None
        if self._root is None or self._window is not None:
            return
        window = tk.Toplevel(self._root)
        window.withdraw()
        window.title("IRMS 현장 알림")
        window.attributes("-topmost", True)
        window.overrideredirect(True)
        window.resizable(False, False)
        window.configure(bg=BORDER_STRONG)
        window.protocol("WM_DELETE_WINDOW", self._dismiss)
        window.bind("<Escape>", lambda _e: self._dismiss())
        body = tk.Frame(window, bg=PANEL_BG, padx=self._px(20), pady=self._px(16))
        body.pack(fill="both", expand=True, padx=1, pady=1)
        self._body = body
        self._window = window

    # ── 병합 + 렌더 ──────────────────────────────────────────────
    def _show_payload(self, payload: PopupPayload) -> None:
        self._sections[payload.action_key] = payload
        self._updated_at = self._now()
        self._render()

    def _clear_section(self, kind: str) -> None:
        if self._sections.pop(kind, None) is None:
            return
        if self._sections:
            self._render()
        else:
            self._dismiss()

    def _order(self) -> list[str]:
        order = [k for k in KIND_ORDER if k in self._sections]
        # 알 수 없는 종류가 있으면 뒤에 붙임(안전)
        return order + [k for k in self._sections if k not in KIND_ORDER]

    def _render(self) -> None:
        # 화면에 들어갈 때까지 줄이기: 그대로 → 섹션당 3줄 → 1줄+안내 줄 생략.
        for level in (0, *COMPACT_LEVELS):
            self._compact = level
            self._render_once()
            if self._window is None or not self._sections:
                return
            limit = self._window.winfo_screenheight() - 2 * POPUP_MARGIN_Y
            if self._window.winfo_reqheight() <= limit:
                return

    def _render_once(self) -> None:
        self._ensure_window()
        if self._window is None or self._body is None:
            return
        order = self._order()
        if not order:
            self._dismiss()
            return

        for child in self._body.winfo_children():
            child.destroy()

        # 여럿이면 맨 위에 '확인할 일 N건' 한 줄. 하나면 섹션 제목이 곧 창 제목이다.
        if len(order) > 1:
            self._build_multi_header(order)
        # 채운 버튼은 창 하나에 하나만 — 작업자가 처리할 첫 섹션. 증량은 책임자 몫이라 보조.
        primary_kind = next((k for k in order if k not in ("rescale", "info")), None)
        for index, kind in enumerate(order):
            if index > 0 or len(order) > 1:
                tk.Frame(self._body, bg=BORDER_SUBTLE, height=1).pack(
                    fill="x", pady=(14 if index > 0 else 12, 0)
                )
            self._build_section(
                self._sections[kind],
                primary=kind == primary_kind,
                big_title=len(order) == 1,
            )
        self._build_footer(order)

        self._window.update_idletasks()
        # 폭은 고정(내용이 그보다 넓을 때만 넓힌다), 높이는 내용대로.
        width = max(self._px(POPUP_WIDTH), self._window.winfo_reqwidth())
        height = self._window.winfo_reqheight()
        screen_width = self._window.winfo_screenwidth()
        screen_height = self._window.winfo_screenheight()
        if self._moved:
            # 작업자가 옮긴 창 — 같은 자리에 두되 화면 밖으로 넘치지 않게만 맞춘다.
            x = min(max(0, self._window.winfo_x()), max(0, screen_width - width))
            y = min(max(0, self._window.winfo_y()), max(0, screen_height - height))
        else:
            x = max(0, screen_width - width - POPUP_MARGIN_X)
            y = max(0, screen_height - height - POPUP_MARGIN_Y)
        self._window.geometry(f"{width}x{height}+{x}+{y}")
        self._window.deiconify()
        self._window.lift()

    def _build_multi_header(self, order: list[str]) -> None:
        assert tk is not None
        total = 0
        for kind in order:
            digits = "".join(ch for ch in self._sections[kind].badge_text if ch.isdigit())
            total += int(digits) if digits else 0
        header = tk.Frame(self._body, bg=PANEL_BG)
        header.pack(fill="x")
        text = f"확인할 일 {total}건" if total else "확인할 일"
        tk.Label(
            header, text=text, bg=PANEL_BG, fg=PANEL_TEXT,
            font=(FONT, FS_TITLE, "bold"), anchor="w",
        ).pack(side="left")
        self._make_draggable(header)

    def _build_section(self, payload: PopupPayload, *, primary: bool, big_title: bool) -> None:
        assert tk is not None
        section = tk.Frame(self._body, bg=PANEL_BG)
        section.pack(fill="x", pady=(0 if big_title else 12, 0))

        head = tk.Frame(section, bg=PANEL_BG)
        head.pack(fill="x")
        title = tk.Frame(head, bg=PANEL_BG)
        title.pack(side="left", fill="x", expand=True)
        tk.Label(
            title, text=payload.title, bg=PANEL_BG, fg=PANEL_TEXT,
            font=(FONT, FS_TITLE if big_title else FS_SECTION, "bold"),
        ).pack(side="left")
        if payload.badge_text:
            tk.Label(
                title, text=payload.badge_text, bg=PANEL_BG, fg=PANEL_TEXT,
                font=(FONT, FS_BODY),
            ).pack(side="left", padx=(8, 0), pady=(2, 0))
        if big_title:
            self._make_draggable(head)
        if payload.action_key != "info":
            _button(
                head, payload.confirm_text,
                lambda p=payload: self._confirm_section(p), primary=primary,
            ).pack(side="right", padx=(16, 0))

        if payload.guide and self._compact != COMPACT_LEVELS[-1]:
            tk.Label(
                section, text=payload.guide, bg=PANEL_BG, fg=PANEL_TEXT, font=(FONT, FS_BODY),
                anchor="w", justify="left", wraplength=self._wrap(),
            ).pack(fill="x", anchor="w", pady=(6, 0))
        rows, lines = payload.table_rows, payload.lines
        if self._compact:
            rows, lines = _compact_rows_lines(rows, lines, self._compact)
        if rows:
            self._render_table(section, rows)
        self._render_lines(section, lines)

    def _px(self, n: int) -> int:
        return int(round(n * self._scale))

    def _wrap(self) -> int:
        # 본문 좌우 여백(20px씩)과 테두리를 뺀 폭.
        return self._px(POPUP_WIDTH) - self._px(20) * 2 - self._px(8)

    def _make_draggable(self, widget: Any) -> None:
        """제목줄을 끌어 창을 옮긴다 — 제목 표시줄이 없는 창이라 배합 화면의 저장 버튼
        같은 곳을 가리면 비킬 방법이 없었다. 옮긴 위치는 다시 그릴 때까지 유지한다."""
        def _press(event: Any) -> None:
            self._drag_from = (event.x_root, event.y_root)

        def _move(event: Any) -> None:
            if self._window is None or self._drag_from is None:
                return
            dx = event.x_root - self._drag_from[0]
            dy = event.y_root - self._drag_from[1]
            self._drag_from = (event.x_root, event.y_root)
            x = self._window.winfo_x() + dx
            y = self._window.winfo_y() + dy
            self._window.geometry(f"+{x}+{y}")
            self._moved = True

        targets = [widget]
        stack = list(widget.winfo_children())
        while stack:
            child = stack.pop()
            if isinstance(child, tk.Button):
                continue
            targets.append(child)
            stack.extend(child.winfo_children())
        for target in targets:
            target.bind("<ButtonPress-1>", _press, add="+")
            target.bind("<B1-Motion>", _move, add="+")
            try:
                target.configure(cursor="fleur")
            except tk.TclError:
                pass

    def _render_table(self, parent: Any, rows: list[dict[str, str]]) -> None:
        assert tk is not None
        # 성명·일자·내용 세 칸(2026-12-08). 부서는 그 PC 를 쓰는 팀이라 거의 같은 값이고,
        # 사번은 성명과 겹쳤다. 구분(번호)·추가 내용·처리 상황은 2026-08-19 에 이미 뺐다.
        # 칸 너비는 최소 폭만 정하고 글자가 길면 칸이 늘어난다(종전 고정 글자 수는
        # 여섯 글자 이름을 잘랐다).
        columns = [
            ("name", "성명", 90, "w"),
            ("date", "일자", 64, "w"),
            ("content", "내용", 150, "w"),
        ]
        table = tk.Frame(parent, bg=BORDER_STRONG)
        table.pack(fill="x", pady=(10, 0))
        for index, (key, label, minsize, anchor) in enumerate(columns):
            table.grid_columnconfigure(index, weight=1 if key == "content" else 0, minsize=minsize)
            tk.Label(
                table, text=label, bg=TABLE_HEADER_BG, fg=PANEL_TEXT,
                font=(FONT, FS_BODY, "bold"), padx=8, pady=5, anchor=anchor,
            ).grid(row=0, column=index, sticky="nsew", padx=(1 if index == 0 else 0, 1), pady=(1, 1))
        for row_index, row_data in enumerate(rows, start=1):
            bg = PANEL_BG if row_index % 2 else TABLE_ROW_ALT
            for column_index, (key, _label, _minsize, anchor) in enumerate(columns):
                tk.Label(
                    table, text=row_data.get(key, ""), bg=bg, fg=PANEL_TEXT,
                    font=(FONT, FS_BODY), padx=8, pady=5, anchor=anchor,
                    justify="left",
                ).grid(
                    row=row_index, column=column_index, sticky="nsew",
                    padx=(1 if column_index == 0 else 0, 1), pady=(0, 1),
                )

    def _render_lines(self, parent: Any, lines: list[str]) -> None:
        assert tk is not None
        if not lines:
            return
        box = tk.Frame(parent, bg=PANEL_BG)
        box.pack(fill="x", pady=(8, 0))
        for line in lines:
            tk.Label(
                box, text=line, bg=PANEL_BG, fg=PANEL_TEXT, font=(FONT, FS_BODY),
                anchor="w", justify="left", wraplength=self._wrap(),
            ).pack(fill="x", anchor="w", pady=1)

    def _build_footer(self, order: list[str]) -> None:
        assert tk is not None
        footer = tk.Frame(self._body, bg=PANEL_BG)
        footer.pack(fill="x", pady=(18, 0))
        _button(footer, "닫기", self._dismiss, primary=False).pack(side="left")
        # 끄기는 끌 수 있는 종류(근태·점도)가 창에 있을 때만, 무엇을 언제까지 끄는지 적어서.
        if any(kind in MUTABLE_KINDS for kind in order):
            until = schedule.next_shift_change(self._now())
            _button(
                footer, f"근태·점도 알림 {until.hour}시까지 끄기", self._dismiss_today,
                primary=False,
            ).pack(side="left", padx=(8, 0))
        # 확인 시각은 오른쪽 아래 모서리에 바닥글로. 종전엔 두 버튼 사이에 끼어 버튼 설명처럼
        # 읽혔다(2026-12-08 사용자 지적).
        if self._updated_at is not None:
            tk.Label(
                footer, text=f"{self._updated_at:%H:%M} 확인", bg=PANEL_BG, fg=TEXT_SECONDARY,
                font=(FONT, FS_FOOT),
            ).pack(side="right", anchor="s", pady=(0, 2))

    # ── 동작 ─────────────────────────────────────────────────────
    def _confirm_section(self, payload: PopupPayload) -> None:
        try:
            self._on_confirm(payload)
        finally:
            # 처리한 섹션만 제거 — 다른 종류 알림은 창에 남겨 둔다.
            self._sections.pop(payload.action_key, None)
            if self._sections:
                self._render()
            else:
                self._dismiss()

    def _dismiss(self) -> None:
        self._sections.clear()
        if self._window is not None:
            self._window.withdraw()

    def _dismiss_today(self) -> None:
        """근태·점도 알림을 다음 교대까지 끈다. 증량 섹션은 창에 남긴다."""
        try:
            self._on_dismiss_today()
        finally:
            for kind in MUTABLE_KINDS:
                self._sections.pop(kind, None)
            if any(kind != "info" for kind in self._sections):
                self._render()
            else:
                self._dismiss()

    def _destroy_window(self) -> None:
        if self._window is None:
            return
        self._window.destroy()
        self._window = None
        self._body = None
