"""UI 삭제(입력·출력, 기본 켜짐, LFME_ALLOW_DELETE=0 으로 끔)와 같은 내용 찾기(HMAC)."""
from __future__ import annotations
import os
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


def test_upload_same_content_is_not_stored_twice(N, R):
    import os
    a, b = _png(N) + b"dedup-A", _jpg(N) + b"dedup-B"
    async def t(c):
        st, j = await _upload(c, [("dd-a.png", a)])
        assert st == 200 and len(j["ok"]) == 1 and j["duplicates"] == []
        first = j["ok"][0]["file"]
        st, j = await _upload(c, [("dd-a-copy.png", a)])          # 이름만 다르고 내용 같음
        assert st == 200 and j["ok"] == [] and len(j["duplicates"]) == 1, j
        assert j["duplicates"][0]["existing"] == {"type": "input", "file": first}
        names = [e["file"] for e in N.vault.list_enc("input")]
        assert not any("dd-a-copy" in n for n in names)
        st, j = await _upload(c, [("dd-b.jpg", b)])
        assert len(j["ok"]) == 1
    run(R, t)
    # 색인은 키 폴더에 암호화되어 있고, 파일 이름 평문이 없다
    from lfmepkg import dedup
    p = dedup.index_path()
    raw = open(p, "rb").read()
    assert raw[:4] == b"LFME" and b"dd-a" not in raw and (os.stat(p).st_mode & 0o777) == 0o600


def test_duplicates_scan_on_demand_and_guards(N, R):
    from lfmepkg import dedup
    dedup._save({})
    dedup.forget("input", "x")
    try:
        os.unlink(dedup._indexed_flag())
    except (NameError, FileNotFoundError):
        pass
    inp = N.ROOT / "input" / "encrypted" / "image"
    blob = (FIX / "photo.png.lfme").read_bytes()
    import os
    blob = os.urandom(300)                                          # 다른 시험 파일과 겹치지 않는 내용
    blob = b"\x89PNG\r\n\x1a\n" + blob
    for n in ("scan-1.png.lfme", "scan-2.png.lfme"):               # 색인 없이 직접 복사(기존 파일)
        (inp / n).write_bytes(N.lfme.seal(blob, N.load_key("test")))
    async def t(c):
        r = await c.post("/lfme/duplicates")
        assert r.status == 403                                      # X-LFME 없음
        r = await c.post("/lfme/duplicates", headers=H)
        j = await r.json()
        assert r.status == 200 and j["scanned"] > 0
        g = [g for g in j["groups"] if any(f["file"].endswith("scan-1.png.lfme") for f in g["files"])]
        assert g and any(f["file"].endswith("scan-2.png.lfme") for f in g[0]["files"])
        # 스캔 뒤 웹 업로드도 기존 파일을 '이미 있음'으로 알아본다
        st, j2 = await _upload(c, [("scan-3.png", blob)])
        assert j2["ok"] == [] and j2["duplicates"], j2
        allf = j2["duplicates"][0]["all"]
        assert sorted(f["file"] for f in allf) == ["image/scan-1.png.lfme", "image/scan-2.png.lfme"], allf
        extras = [f for f in allf if not f["file"].endswith("scan-1.png.lfme")]
        await c.post("/lfme/delete", json={"files": extras}, headers=H)
        r = await c.post("/lfme/duplicates", headers=H)
        j = await r.json()
        assert not [g for g in j["groups"] if any("scan-" in f["file"] for f in g["files"])]   # 나머지를 지우면 묶음에서 빠짐
    run(R, t)
    for n in ("scan-1.png.lfme", "scan-2.png.lfme"):
        try:
            (inp / n).unlink()
        except FileNotFoundError:
            pass


def test_duplicates_requires_session(N, R):
    async def t(c):
        r = await c.post("/lfme/duplicates", headers=H)
        assert r.status == 401
    run(R, t, login=False)
