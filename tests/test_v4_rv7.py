"""rv7(23a19dc) 뒤 발견: X-L1 zip 세마포어 누수, X-L2 목록 폴더 재읽기, X-I1 쌍둥이 색인 정리, 노드 저장 접두사의 안 보이는 글자."""
from __future__ import annotations
import asyncio
import time
import unicodedata

import pytest
from conftest import FIX
from test_v2_routes import H, run
from test_v3_delete_dup import _upload

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402


def _png(N):
    return N.lfme.unseal((FIX / "photo.png.lfme").read_bytes(), N.load_key("test"))


def test_x_l1_zip_semaphore_released_after_two_disconnects(N, R, monkeypatch):
    """사전 확인(파일 열기) 중에 받는 쪽이 두 번 끊겨도 zip 동시 실행 자리가 그대로이고, 다음 zip 은 바로 받아진다."""
    async def main():
        async with TestClient(TestServer(R.make_app())) as c:
            from test_v2_routes import _login
            await _login(c)
            st, j = await _upload(c, [("z-xl1.png", _png(N) + b"xl1-unique")])
            assert st == 200, j
            f = j["ok"][0]["file"]
            sem = R._ZIP_SEM
            start = sem._value
            real = N.vault.open_enc_file

            def slow(kind, rel):
                time.sleep(0.4)
                return real(kind, rel)
            monkeypatch.setattr(N.vault, "open_enc_file", slow)
            for _ in range(2):
                task = asyncio.ensure_future(c.post("/lfme/zip", json={"files": [{"type": "input", "file": f}]}, headers=H))
                await asyncio.sleep(0.1)
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
                await asyncio.sleep(0.6)
            monkeypatch.setattr(N.vault, "open_enc_file", real)
            after = sem._value
            r = await asyncio.wait_for(c.post("/lfme/zip", json={"files": [{"type": "input", "file": f}]}, headers=H), 10)
            body = await r.read()
            return start, after, r.status, body[:2]
    start, after, st, magic = asyncio.run(main())
    assert after == start
    assert st == 200 and magic == b"PK"
    assert R._ZIP_SEM._value == start


def test_x_i2_node_save_prefix_replaces_invisible_chars(N):
    f = N.nodes._check_prefix if hasattr(N, "nodes") else None
    if f is None:
        import sys
        f = sys.modules["lfmepkg.nodes"]._check_prefix
    for ch in ("\u200b", "\u200d", "\ufeff", "\u2028"):
        assert f("a" + ch + "b") == "a_b"
    assert f("사진 한글😀") == "사진 한글😀"
    for bad in ("../x", "a/b", ".x", ""):
        with pytest.raises(ValueError):
            f(bad)
