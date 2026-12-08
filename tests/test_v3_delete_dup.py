"""UI 삭제(입력·출력, 기본 켜짐, LFME_ALLOW_DELETE=0 으로 끔)와 같은 내용 찾기(HMAC)."""
from __future__ import annotations
import pytest
from conftest import FIX
from test_v2_routes import H, run

aiohttp = pytest.importorskip("aiohttp")


def _png(N):
    return N.lfme.unseal((FIX / "photo.png.lfme").read_bytes(), N.load_key("test"))


def _jpg(N):
    return N.lfme.unseal((FIX / "photo.jpg.lfme").read_bytes(), N.load_key("test"))


async def _upload(c, files, mode="store"):
    fd = aiohttp.FormData()
    for name, data in files:
        fd.add_field("file", data, filename=name, content_type="application/octet-stream")
    r = await c.post(f"/lfme/upload?mode={mode}", data=fd, headers=H)
    return r.status, await r.json()


def test_delete_default_on_and_switch_off(N, R, monkeypatch):
    out = N.ROOT / "output" / "encrypted"
    out.mkdir(parents=True, exist_ok=True)
    (out / "del-a.png.lfme").write_bytes((FIX / "photo.png.lfme").read_bytes())
    inp = N.ROOT / "input" / "encrypted" / "image"
    inp.mkdir(parents=True, exist_ok=True)
    (inp / "del-b.png.lfme").write_bytes((FIX / "photo.png.lfme").read_bytes())
    monkeypatch.delenv("LFME_ALLOW_DELETE", raising=False)
    async def t(c):
        lst = await (await c.get("/lfme/list")).json()
        assert lst["allow_delete"] is True
        body = {"files": [{"type": "output", "file": "del-a.png.lfme"}, {"type": "input", "file": "image/del-b.png.lfme"}]}
        r = await c.post("/lfme/delete", json=body)                         # X-LFME 없음
        assert r.status == 403 and (out / "del-a.png.lfme").exists()
        r = await c.post("/lfme/delete", json=body, headers=H)
        j = await r.json()
        assert r.status == 200 and len(j["ok"]) == 2
        assert not (out / "del-a.png.lfme").exists() and not (inp / "del-b.png.lfme").exists()
        monkeypatch.setenv("LFME_ALLOW_DELETE", "0")
        assert (await (await c.get("/lfme/list")).json())["allow_delete"] is False
        (out / "del-c.png.lfme").write_bytes((FIX / "photo.png.lfme").read_bytes())
        r = await c.post("/lfme/delete", json={"files": [{"type": "output", "file": "del-c.png.lfme"}]}, headers=H)
        assert r.status == 403 and (out / "del-c.png.lfme").exists()
    run(R, t)
    (out / "del-c.png.lfme").unlink()


def test_delete_requires_session(N, R):
    async def t(c):
        r = await c.post("/lfme/delete", json={"files": [{"type": "input", "file": "photo.png.lfme"}]}, headers=H)
        assert r.status == 401
        assert (N.ROOT / "input" / "encrypted" / "photo.png.lfme").exists()
    run(R, t, login=False)
