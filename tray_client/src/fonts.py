"""트레이 창 글꼴 — 웹 BRM 과 같은 Pretendard 를 이 프로세스 안에서만 불러 쓴다.

윈도우에 설치하지 않는다(AddFontResourceEx 의 FR_PRIVATE: 앱이 끝나면 사라짐). 파일이 없거나
불러오기에 실패하면 윈도우 기본 한글 글꼴(맑은 고딕)로 돌아간다. 글꼴은 SIL OFL 1.1
(assets/fonts/Pretendard-LICENSE.txt), 원본: pretendard 1.3.9.

TTF(가변) 판을 쓴다. 처음 넣은 OTF(static) 판은 Tk 가 쓰는 GDI 에서 한글 획이 가늘고 회색으로
그려져 흐릿했다(2026-12-08 사용자 지적, 세 글꼴 나란히 렌더해 확인). TTF 판은 맑은 고딕만큼
진하게 나온다.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

BRAND_FAMILY = "Pretendard Variable"
FALLBACK_FAMILY = "Malgun Gothic"
FONT_FILES = ("PretendardVariable.ttf",)
_FR_PRIVATE = 0x10

logger = logging.getLogger("irms_notice")


def _fonts_dir() -> Path:
    if getattr(sys, "frozen", False):
        frozen = Path(sys._MEIPASS) / "assets" / "fonts"  # type: ignore[attr-defined]
        if frozen.exists():
            return frozen
    return Path(__file__).resolve().parent.parent / "assets" / "fonts"


def enable_dpi_awareness() -> None:
    """화면 배율(125%·150%) PC 에서 윈도우가 창을 비트맵으로 늘려 글자가 번지지 않게,
    Tk 창을 만들기 전에 한 번 부른다. 글자는 Tk 가 실제 DPI 로 그리고, 픽셀로 정한 폭·간격은
    팝업이 dpi_scale 로 맞춘다."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # system DPI aware
        except Exception:  # noqa: BLE001 - Windows 8.1 이전
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception as exc:  # noqa: BLE001
        logger.warning("dpi awareness not set: %s", exc)


def dpi_scale(root: Any) -> float:
    """96 DPI(배율 100%) 대비 배율. 실패하면 1."""
    try:
        return max(1.0, float(root.winfo_fpixels("1i")) / 96.0)
    except Exception:  # noqa: BLE001
        return 1.0


def load_brand_font(root: Any) -> str:
    """root(Tk) 를 만든 뒤 한 번 부른다. 쓸 글꼴 이름을 돌려준다."""
    if sys.platform != "win32":
        return FALLBACK_FAMILY
    try:
        import ctypes
        import tkinter.font as tkfont

        loaded = 0
        for name in FONT_FILES:
            path = _fonts_dir() / name
            if path.exists():
                loaded += int(ctypes.windll.gdi32.AddFontResourceExW(str(path), _FR_PRIVATE, 0) > 0)
        if loaded and BRAND_FAMILY in tkfont.families(root):
            return BRAND_FAMILY
        logger.info("brand font unavailable (loaded=%d), using %s", loaded, FALLBACK_FAMILY)
    except Exception as exc:  # noqa: BLE001 - 글꼴 문제로 알림이 안 뜨면 안 된다
        logger.warning("brand font load failed: %s", exc)
    return FALLBACK_FAMILY
