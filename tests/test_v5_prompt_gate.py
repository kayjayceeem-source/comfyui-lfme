"""C-H1: POST /prompt(/api/prompt) 그래프에 LFME 노드가 있으면 보관함 세션 필요. 코어만 쓴 그래프는 그대로."""
from __future__ import annotations
import json
import sys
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


def _lfme_dup_body():
    # 중복 "prompt" 키: 앞의 것에 LFME 노드, 뒤의 것은 코어만. 파서가 앞의 것을 쓰면 LFME 가 실행된다.
    return (b'{"prompt": {"1": {"class_type": "LFMELoadEncryptedPhoto", "inputs": {}}}, '
            b'"prompt": {"1": {"class_type": "PreviewImage", "inputs": {}}}}')


def test_prompt_duplicate_prompt_key_with_lfme_in_raw_is_rejected(N, R):
    import asyncio

    async def main():
        out = {}
        async with TestClient(TestServer(_app(R))) as c:
            h = {"Content-Type": "application/json"}
            out["dup"] = (await c.post("/prompt", data=_lfme_dup_body(), headers=h)).status
            # 중복 노드 키: 노드 안에 class_type 이 두 번
            dup2 = (b'{"prompt": {"1": {"class_type": "LFMELoadEncryptedPhoto", "class_type": "PreviewImage", "inputs": {}}}}')
            out["dup node"] = (await c.post("/prompt", data=dup2, headers=h)).status
            # \\u 이스케이프된 LFME + 중복 키
            esc = (b'{"prompt": {"1": {"class_type": "\\u004cFMELoadEncryptedPhoto", "inputs": {}}}, "prompt": {}}')
            out["escaped"] = (await c.post("/prompt", data=esc, headers=h)).status
            # D-M2: 중복 키는 LFME 가 없어도 바로 400
            ok = b'{"prompt": {"1": {"class_type": "PreviewImage"}}, "prompt": {"2": {"class_type": "PreviewImage"}}}'
            out["dup core"] = (await c.post("/prompt", data=ok, headers=h)).status
            # 다른 인코딩(utf-16) + 중복 키
            u16 = _lfme_dup_body().decode().encode("utf-16")
            out["utf16"] = (await c.post("/prompt", data=u16, headers={"Content-Type": "application/json; charset=utf-16"})).status
            # 정상 코어 그래프는 그대로
            out["core"] = (await c.post("/prompt", json=CORE)).status
        return out
    o = asyncio.run(main())
    assert o["dup"] == 400, o
    assert o["dup node"] == 400, o
    assert o["escaped"] == 400, o
    assert o["utf16"] == 400, o
    assert o["dup core"] == 400, o
    assert o["core"] == 200, o


def test_prompt_body_over_limit_is_413_before_reading(N, R, monkeypatch):
    import asyncio
    monkeypatch.setenv("LFME_PROMPT_SCAN_MAX_MB", "1")
    big = b'{"prompt": {"1": {"class_type": "PreviewImage", "inputs": {"x": "' + b"a" * (2 << 20) + b'"}}}}'

    async def chunks():
        for i in range(0, len(big), 65536):
            yield big[i:i + 65536]

    async def main():
        out = {}
        async with TestClient(TestServer(_app(R))) as c:
            h = {"Content-Type": "application/json"}
            out["cl"] = (await c.post("/prompt", data=big, headers=h)).status               # Content-Length 있음
            out["chunked"] = (await c.post("/prompt", data=chunks(), headers=h)).status      # 청크 전송
            out["small"] = (await c.post("/prompt", json=CORE)).status
            out["api"] = (await c.post("/api/prompt", data=big, headers=h)).status
        return out
    o = asyncio.run(main())
    assert o == {"cl": 413, "chunked": 413, "small": 200, "api": 413}, o


def test_prompt_lfme_graph_with_session_needs_same_origin(N, R):
    # D-M3: 로그인 중이어도 같은 tailnet 의 다른 서비스(same-site, Origin ≠ Host)에서 온 LFME 그래프 실행은 403
    import asyncio
    from test_v2_routes import _login

    async def main():
        out = {}
        async with TestClient(TestServer(_app(R))) as c:
            await _login(c)
            host = {"Host": "accel-agi.tailx.ts.net:8188", "Content-Type": "text/plain"}
            out["other"] = (await c.post("/prompt", json=LF, headers={**host, "Origin": "https://other.tailx.ts.net", "Sec-Fetch-Site": "same-site"})).status
            out["same"] = (await c.post("/prompt", json=LF, headers={**host, "Origin": "http://accel-agi.tailx.ts.net:8188"})).status
            out["none"] = (await c.post("/prompt", json=LF, headers=host)).status
            out["core other"] = (await c.post("/prompt", json=CORE, headers={**host, "Origin": "https://other.tailx.ts.net"})).status
        return out
    o = asyncio.run(main())
    assert o["other"] == 403, o
    assert o["same"] == 200 and o["none"] == 200, o
    assert o["core other"] == 200, o


def test_host_ip_literal_allowed_only_for_loopback_tailscale_or_allowed_cidrs(N, R, monkeypatch):
    # D-L1: IP 리터럴 Host — loopback·Tailscale 은 허용, 사설 LAN 은 LFME_ALLOW_CIDRS 안일 때만, 공인 IP·이름은 거부
    import asyncio

    async def main():
        out = {}
        async with TestClient(TestServer(_app(R))) as c:
            async def ok(req):
                return web.Response(text="ok")
            for h in ("100.101.102.103:8188", "[fd7a:115c:a1e0::1]:8188", "127.0.0.1:8188", "192.168.0.10:8188", "10.0.0.5", "8.8.8.8", "evil.example"):
                out[h] = (await c.get("/lfme/auth", headers={"Host": h})).status == 403
            monkeypatch.setenv("LFME_ALLOW_CIDRS", "192.168.0.0/16")
            for h in ("192.168.0.10:8188", "10.0.0.5"):
                out["cidr " + h] = (await c.get("/lfme/auth", headers={"Host": h})).status == 403
        return out
    o = asyncio.run(main())
    assert not o["100.101.102.103:8188"] and not o["[fd7a:115c:a1e0::1]:8188"] and not o["127.0.0.1:8188"], o
    assert o["192.168.0.10:8188"] and o["10.0.0.5"] and o["8.8.8.8"] and o["evil.example"], o
    assert not o["cidr 192.168.0.10:8188"] and o["cidr 10.0.0.5"], o


def test_prompt_gate_fails_closed_and_replays_body_without_private_cache(N, R, monkeypatch):
    A = sys.modules[R.__package__ + ".auth"]
    # D-I3: 읽기 예외는 400(닫힌 실패). aiohttp 비공개 캐시(_read_bytes)가 없어도 재생 스트림으로 처리기가 같은 바이트를 봄.
    import asyncio

    async def prompt(req):
        d = await req.json()
        return web.json_response({"n": len(d["prompt"]), "raw": (await req.read()).decode()})

    async def main():
        out = {}
        app = R.make_app()
        app.router.add_post("/prompt", prompt)
        async with TestClient(TestServer(app)) as c:
            async def boom(req, limit):
                raise AttributeError("_read_bytes")
            with monkeypatch.context() as m:
                m.setattr(A, "_read_capped", boom)
                out["boom"] = (await c.post("/prompt", json=LF)).status
            orig = A._store_body

            def no_cache(req, data):        # _read_bytes 가 사라진 aiohttp 흉내
                req._payload = A._ReplayPayload(data)
            with monkeypatch.context() as m:
                m.setattr(A, "_store_body", no_cache)
                r = await c.post("/prompt", json=CORE)
                out["replay"] = (r.status, (await r.json()))
        return out
    o = asyncio.run(main())
    assert o["boom"] == 400, o
    assert o["replay"][0] == 200 and o["replay"][1]["n"] == 1 and json.loads(o["replay"][1]["raw"]) == CORE, o
