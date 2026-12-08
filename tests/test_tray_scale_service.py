"""현장 도우미 저울 서비스 수명 — 설정 저장을 빠르게 거듭해도 서버·저울이 한 벌만 뜬다(2026-12-08).

종전엔 start/stop 에 잠금이 없어 저장마다 띄운 스레드가 겹치면 HTTP 서버 둘(같은 8787,
SO_REUSEADDR 로 함께 바인드)과 저울 묶음 둘이 떴다. 브라우저가 어느 서버에 붙느냐에 따라
PRINT 가 들어오기도 안 들어오기도 했고, 트레이를 껐다 켜야 풀렸다.
"""

from __future__ import annotations

import logging
import socket
import threading

from tray_client.src import scale_service as svc


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_concurrent_start_makes_one_server(monkeypatch):
    port = _free_port()  # 8787 은 이 PC 의 실제 트레이가 쓸 수 있어 피한다
    monkeypatch.setattr(svc, "load_scale_config", lambda: {"http_port": port})
    monkeypatch.setattr(svc, "scale_entries", lambda config: [])
    monkeypatch.setattr(svc, "log_applied_config", lambda entries: None)
    service = svc.ScaleService(logging.getLogger("test"))
    results: list[bool] = []
    barrier = threading.Barrier(4)

    def go() -> None:
        barrier.wait()
        results.append(service.start())

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    try:
        assert results == [True, True, True, True]
        assert service.running
        # 같은 포트에 또 하나를 띄울 수 없어야 한다(배타 바인드).
        other = svc.ScaleService(logging.getLogger("test2"))
        assert other.start() is False
        assert not other.running
    finally:
        service.stop()
    assert not service.running
    # 끈 뒤 바로 다시 켤 수 있다(배타 바인드가 재시작을 막지 않는다).
    assert service.start() is True
    service.stop()


def test_brand_font_falls_back_when_files_missing(monkeypatch, tmp_path):
    """글꼴 파일이 없거나 못 불러와도 알림은 떠야 한다 — 맑은 고딕으로 돌아간다."""
    from tray_client.src import fonts

    monkeypatch.setattr(fonts, "_fonts_dir", lambda: tmp_path)
    assert fonts.load_brand_font(object()) == fonts.FALLBACK_FAMILY


def test_brand_font_files_are_shipped():
    from pathlib import Path

    from tray_client.src import fonts

    base = Path(__file__).resolve().parents[1] / "tray_client" / "assets" / "fonts"
    for name in (*fonts.FONT_FILES, "Pretendard-LICENSE.txt"):
        assert (base / name).exists(), f"{name} 이 없으면 빌드에 글꼴이 빠진다"
    spec = (Path(__file__).resolve().parents[1] / "tray_client" / "build" / "irms_notice.spec").read_text(encoding="utf-8")
    for name in (*fonts.FONT_FILES, "Pretendard-LICENSE.txt"):
        assert name in spec


def test_status_line_lists_every_scale():
    """두 대 중 한 대가 끊겨도 트레이 상태에서 보이게 — 저울마다 상태를 적는다."""
    service = svc.ScaleService(logging.getLogger("test"))
    service._server = object()  # running 으로 보이게
    mk = lambda **kw: type("S", (), kw)()
    service._scales = [
        mk(name="GX", port="COM4", yielding=False),
        mk(name="XP", port=None, yielding=True),
        mk(name="CAS", port=None, yielding=False),
    ]
    assert service.status_line() == "저울: GX COM4, XP 양보 중, CAS 연결 안 됨"
    service._server = None
    service._scales = []
