"""rv2: /lfme/* route(보기·썸네일·Range·업로드·zip·삭제)와 출처 검사. aiohttp 테스트 서버, 테스트 키만."""
from __future__ import annotations
import asyncio, io, json, os, sys, zipfile
from pathlib import Path
import pytest
aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer
from conftest import FIX, MAN, LFME_TEST_PASSWORD

H = {"X-LFME": "1"}


PW = LFME_TEST_PASSWORD


async def _login(c, pw=PW):
    r = await c.post("/lfme/login", json={"password": pw}, headers=H)
    assert r.status == 200, await r.text()
    return r


def run(R, coro_fn, login=True):
    async def main():
        async with TestClient(TestServer(R.make_app())) as c:
            if login:
                await _login(c)
            return await coro_fn(c)
    return asyncio.run(main())


def plain(N, name):
    return N.lfme.unseal((FIX / name).read_bytes(), N.load_key("test"))


def test_view_full_range_thumb(N, R):
    mp4 = plain(N, "video.mp4.lfme")
    png = plain(N, "photo.png.lfme")
    async def t(c):
        q = {"type": "input", "file": "video.mp4.lfme"}
        r = await c.get("/lfme/view", params=q)
        assert r.status == 200 and await r.read() == mp4
        assert r.headers["Cache-Control"].startswith("no-store") and r.headers["Content-Type"] == "video/mp4"
        assert r.headers["X-Content-Type-Options"] == "nosniff" and "inline" in r.headers["Content-Disposition"]
        r = await c.get("/lfme/view", params=q, headers={"Range": "bytes=10000-30000"})
        assert r.status == 206 and await r.read() == mp4[10000:30001]
        assert r.headers["Content-Range"] == f"bytes 10000-30000/{len(mp4)}"
        r = await c.get("/lfme/view", params=q, headers={"Range": "bytes=-100"})
        assert await r.read() == mp4[-100:]
        r = await c.get("/lfme/view", params=q, headers={"Range": f"bytes={len(mp4)}-"})
        assert r.status == 416
        r = await c.get("/lfme/view", params={"type": "input", "file": "photo.png.lfme", "dl": "1"})
        assert await r.read() == png and r.headers["Content-Disposition"].startswith('attachment; filename="photo.png"')
        for f in ("photo.png.lfme", "photo.jpg.lfme", "video.mp4.lfme"):
            r = await c.get("/lfme/view", params={"type": "input", "file": f, "thumb": "1"})
            b = await r.read()
            assert r.status == 200 and b[:3] == b"\xff\xd8\xff" and r.headers["Cache-Control"].startswith("no-store")
        r = await c.get("/lfme/view", params={"type": "input", "file": "blob-1.bin.lfme"})
        assert r.headers["Content-Type"] == "application/octet-stream" and "attachment" in r.headers["Content-Disposition"]
        r = await c.get("/lfme/view", params={"type": "input", "file": "blob-0.bin.lfme"})
        assert r.status == 200 and await r.read() == b""
    run(R, t)


def test_view_rejects(N, R, tmp_path):
    enc = N.ROOT / "input" / "encrypted"
    (tmp_path / "o.lfme").write_bytes((FIX / "photo.png.lfme").read_bytes())
    (enc / "ln.png.lfme").symlink_to(tmp_path / "o.lfme")
    x = bytearray((FIX / "photo.png.lfme").read_bytes()); x[60] ^= 1
    (enc / "tam.png.lfme").write_bytes(bytes(x))
    async def t(c):
        for f, code in (("../../etc/passwd", 400), ("/etc/passwd", 400), ("ln.png.lfme", 404), (".x", 400),
                        ("nope.lfme", 404), ("tam.png.lfme", 422)):
            r = await c.get("/lfme/view", params={"type": "input", "file": f})
            assert r.status == code, (f, r.status)
            assert b"\x89PNG" not in await r.read()
        r = await c.get("/lfme/view", params={"type": "etc", "file": "a"})
        assert r.status == 400
        r = await c.get("/lfme/view", params={"type": "temp", "file": "a"})
        assert r.status in (400, 404)  # temp 는 암호화 미리보기용으로 허용, 없는 파일은 404
        r = await c.get("/lfme/view", params={"type": "input", "file": "photo.png.lfme"}, headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status == 403
        r = await c.get("/lfme/view", params={"type": "input", "file": "photo.png.lfme"}, headers={"Origin": "http://evil.example"})
        assert r.status == 403
        r = await c.get("/lfme/list", headers={"Origin": "null"})
        assert r.status == 403
        r = await c.get("/lfme/list")
        j = await r.json()
        assert r.status == 200 and any(e["file"] == "photo.png.lfme" for e in j["input"])
        assert "ln.png.lfme" not in [e["file"] for e in j["input"]]
    run(R, t)
    (enc / "ln.png.lfme").unlink(); (enc / "tam.png.lfme").unlink()


def _form(files):
    fd = aiohttp.FormData()
    for name, data in files:
        fd.add_field("file", data, filename=name, content_type="application/octet-stream")
    return fd


def test_upload_stage_and_store(N, R, monkeypatch):
    png, mp4 = plain(N, "photo.png.lfme") + b"up-stage-store", plain(N, "video.mp4.lfme") + b"up-stage-store"   # 같은 내용 찾기와 겹치지 않게
    async def t(c):
        r = await c.post("/lfme/upload?mode=store", data=_form([("a.png", png)]))
        assert r.status == 403                                                 # X-LFME 없음
        r = await c.post("/lfme/upload?mode=store", data=_form([("a.png", png)]), headers={**H, "Origin": "http://evil.example"})
        assert r.status == 403
        r = await c.post("/lfme/upload?mode=store", data=_form([("up1.png", png), ("up1.mp4", mp4), ("x.html", b"<html>"),
                                                                ("fake.png", b"GIF89a....")]), headers=H)
        j = await r.json()
        assert r.status == 200 and [x["file"] for x in j["ok"]] == ["image/up1.png.lfme", "video/up1.mp4.lfme"]
        assert len(j["errors"]) == 2
        p = N.ROOT / "input" / "encrypted" / "image" / "up1.png.lfme"
        assert N.lfme.unseal(p.read_bytes(), N.load_key("default")) == png
        r = await c.post("/lfme/upload?mode=stage", data=_form([("s.png", png)]), headers=H)
        tok = (await r.json())["ok"][0]["token"]
        assert N.STAGE.peek(tok)[0].read_all() == png
        assert N.LFMEEncryptUploads().run([tok], "default")["result"][0] == "image/s.png.lfme"
        monkeypatch.setattr(N.vault, "UPLOAD_MAX", 1000)
        r = await c.post("/lfme/upload?mode=store", data=_form([("big.png", png + b"\0" * 2000)]), headers=H)
        j = await r.json()
        assert not j["ok"] and "상한" in j["errors"][0]["error"]
        r = await c.post("/lfme/upload?mode=bogus", data=_form([("a.png", png)]), headers=H)
        assert r.status == 400
    run(R, t)
    assert not list((N.ROOT / "input" / "encrypted" / "image").glob(".lfme-tmp-*"))


def test_zip(N, R, monkeypatch):
    names = ("photo.png.lfme", "video.mp4.lfme", "blob-65537.bin.lfme", "blob-0.bin.lfme")
    want = {f"input/{n[:-5]}": plain(N, n) for n in names}
    files = [{"type": "input", "file": n} for n in names]
    async def t(c):
        r = await c.post("/lfme/zip", json={"files": files})
        assert r.status == 403
        r = await c.post("/lfme/zip", json={"files": files}, headers=H)
        b = await r.read()
        assert r.status == 200 and r.headers["Content-Type"] == "application/zip" and r.headers["Cache-Control"].startswith("no-store")
        z = zipfile.ZipFile(io.BytesIO(b))
        assert z.testzip() is None and {n: z.read(n) for n in z.namelist()} == want
        for bad in ([{"type": "input", "file": "../x"}], [{"type": "temp", "file": "a"}], [], "x", [{"type": "input", "file": "nope.lfme"}]):
            r = await c.post("/lfme/zip", json={"files": bad}, headers=H)
            assert r.status == 400, bad
        monkeypatch.setattr(R, "ZIP_MAX_FILES", 2)
        r = await c.post("/lfme/zip", json={"files": files}, headers=H)
        assert r.status == 400
        monkeypatch.setattr(R, "ZIP_MAX_FILES", 500)
        monkeypatch.setattr(R, "ZIP_MAX_BYTES", 1000)
        r = await c.post("/lfme/zip", json={"files": files}, headers=H)
        assert r.status == 400
    run(R, t)


def test_zip_tampered_aborts(N, R):
    x = bytearray((FIX / "blob-65537.bin.lfme").read_bytes()); x[40 + 65536 + 16 + 5] ^= 1     # 두 번째 조각 변조
    (N.ROOT / "input" / "encrypted" / "tz.bin.lfme").write_bytes(bytes(x))
    async def t(c):
        try:
            r = await c.post("/lfme/zip", json={"files": [{"type": "input", "file": "tz.bin.lfme"}]}, headers=H)
            b = await r.read()
        except aiohttp.ClientError:
            return
        with pytest.raises(zipfile.BadZipFile):
            zipfile.ZipFile(io.BytesIO(b)).testzip()
    run(R, t)
    (N.ROOT / "input" / "encrypted" / "tz.bin.lfme").unlink()


def test_delete(N, R):
    enc = N.ROOT / "output" / "encrypted"
    enc.mkdir(parents=True, exist_ok=True)
    (enc / "d1.png.lfme").write_bytes(b"LFME")
    (enc / "keep.txt").write_bytes(b"x")
    async def t(c):
        body = {"files": [{"type": "output", "file": "d1.png.lfme"}]}
        r = await c.post("/lfme/delete", json=body)
        assert r.status == 403 and (enc / "d1.png.lfme").exists()
        r = await c.post("/lfme/delete", json=body, headers=H)
        assert (await r.json())["ok"] and not (enc / "d1.png.lfme").exists()
        r = await c.post("/lfme/delete", json={"files": [{"type": "output", "file": "keep.txt"},
                                                         {"type": "output", "file": "../input/encrypted/photo.png.lfme"}]}, headers=H)
        assert r.status == 400 or (await r.json())["errors"]
        assert (enc / "keep.txt").exists() and (N.ROOT / "input" / "encrypted" / "photo.png.lfme").exists()
    run(R, t)
    (enc / "keep.txt").unlink()


def test_routes_left_no_plaintext(N, R):
    for d in ("input", "output", "temp"):
        for p in (N.ROOT / d).rglob("*"):
            if p.is_file() and p.name != "plain.lfme" and "lfme-manifests" not in p.parts:
                assert p.read_bytes()[:4] == b"LFME", p
