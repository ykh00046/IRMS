"""트레이 창 글꼴 — 웹 BRM 과 같은 Pretendard 를 이 프로세스 안에서만 불러 쓴다.

윈도우에 설치하지 않는다(AddFontResourceEx 의 FR_PRIVATE: 앱이 끝나면 사라짐). 파일이 없거나
불러오기에 실패하면 윈도우 기본 한글 글꼴(맑은 고딕)로 돌아간다. 글꼴은 SIL OFL 1.1
(assets/fonts/Pretendard-LICENSE.txt), 원본: pretendard 1.3.9 의 static OTF.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

BRAND_FAMILY = "Pretendard"
FALLBACK_FAMILY = "Malgun Gothic"
FONT_FILES = ("Pretendard-Regular.otf", "Pretendard-Bold.otf")
_FR_PRIVATE = 0x10

logger = logging.getLogger("irms_notice")


def _fonts_dir() -> Path:
    if getattr(sys, "frozen", False):
        frozen = Path(sys._MEIPASS) / "assets" / "fonts"  # type: ignore[attr-defined]
        if frozen.exists():
            return frozen
    return Path(__file__).resolve().parent.parent / "assets" / "fonts"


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
