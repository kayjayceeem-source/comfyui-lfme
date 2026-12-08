"""C-H1: POST /prompt(/api/prompt) 그래프에 LFME 노드가 있으면 보관함 세션 필요. 코어만 쓴 그래프는 그대로."""
from __future__ import annotations
import pytest
from test_v2_routes import H

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

LF = {"prompt": {"1": {"class_type": "LFMELoadEncryptedPhoto", "inputs": {}}, "2": {"class_type": "PreviewImage", "inputs": {}}}}
CORE = {"prompt": {"1": {"class_type": "PreviewImage", "inputs": {}}}}


def _app(R):
    async def prompt(req):
        d = await req.json()                      # 미들웨어가 읽은 본문을 다시 읽을 수 있어야 함
        return web.json_response({"n": len(d["prompt"])})
    app = R.make_app()
    app.router.add_post("/prompt", prompt)
    app.router.add_post("/api/prompt", prompt)
    return app


def test_prompt_lfme_graph_needs_session_core_graph_does_not(N, R):
    import asyncio
    from test_v2_routes import _login

    async def main():
        out = {}
        async with TestClient(TestServer(_app(R))) as c:
            for path in ("/prompt", "/api/prompt"):
                out[path + " lfme"] = (await c.post(path, json=LF)).status
                r = await c.post(path, json=CORE)
                out[path + " core"] = (r.status, (await r.json())["n"])
            out["bad json"] = (await c.post("/prompt", data=b"{not json", headers={"Content-Type": "application/json"})).status
            await _login(c)
            out["lfme logged in"] = (await c.post("/prompt", json=LF)).status
        return out
    o = asyncio.run(main())
    assert o["/prompt lfme"] == 401 and o["/api/prompt lfme"] == 401
    assert o["/prompt core"] == (200, 1) and o["/api/prompt core"] == (200, 1)
    assert o["bad json"] in (400, 500)            # 미들웨어는 잘못된 JSON 을 막지 않고 넘긴다(가짜 핸들러가 예외)
    assert o["lfme logged in"] == 200


def test_host_allowlist_applies_to_all_routes_but_tailnet_and_loopback_work(N, R, monkeypatch):
    import asyncio
    monkeypatch.delenv("LFME_ALLOW_HOSTS", raising=False)
    monkeypatch.delenv("LFME_ALLOW_TSNET", raising=False)

    async def main():
        out = {}
        app = _app(R)

        async def core_get(req):
            return web.Response(text="ok")
        app.router.add_get("/view", core_get)           # 코어 라우트 흉내
        async with TestClient(TestServer(app)) as c:
            for host in ("evil.example:8188", "localhost:8188", "127.0.0.1:8188", "accel-agi.tail17353a.ts.net:8188"):
                out[host] = (await c.get("/lfme/auth", headers={"Host": host})).status
                out[host + " prompt"] = (await c.post("/prompt", json=CORE, headers={"Host": host})).status
                out[host + " view"] = (await c.get("/view", headers={"Host": host})).status
            monkeypatch.setenv("LFME_ALLOW_TSNET", "0")
            out["ts off"] = (await c.get("/lfme/auth", headers={"Host": "accel-agi.tail17353a.ts.net:8188"})).status
        return out
    o = asyncio.run(main())
    assert o["evil.example:8188"] == 403 and o["evil.example:8188 prompt"] == 403 and o["evil.example:8188 view"] == 403
    for h in ("localhost:8188", "127.0.0.1:8188", "accel-agi.tail17353a.ts.net:8188"):
        assert o[h] == 200 and o[h + " prompt"] == 200 and o[h + " view"] == 200, (h, o)
    assert o["ts off"] == 403
