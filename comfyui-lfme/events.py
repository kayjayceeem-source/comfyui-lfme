"""목록이 바뀌었다는 알림을 ComfyUI 웹소켓으로 밀어 준다(폴링 없음). 파일 이름·종류는 보내지 않는다(빈 {}).

브라우저(web/lfme.js)는 'lfme.changed' 를 받으면 열린 Load 노드·보관함 목록을 한 번 다시 부른다.
ComfyUI 밖(시험·CLI)에서는 아무것도 하지 않는다. send_sync 는 다른 스레드에서 불러도 안전하다(loop.call_soon_threadsafe).
"""
from __future__ import annotations


_PS = None          # PromptServer.instance (처음 한 번 찾음). False = ComfyUI 밖


def _server():
    global _PS
    if _PS is None:
        try:
            from server import PromptServer
            _PS = PromptServer.instance
        except Exception:
            _PS = False
    return _PS


def changed(where: str) -> None:
    ps = _server()
    if ps:
        try:
            ps.send_sync("lfme.changed", {})          # V-I1: 빈 페이로드(종류·건수도 안 보냄)
        except Exception:
            pass
