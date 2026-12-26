"""Load Video thumbnails and relaxed filenames."""
from __future__ import annotations
import asyncio, io, os, subprocess, sys, time, unicodedata, zipfile
from urllib.parse import quote
import pytest
from conftest import FIX, PKG, LFME_TEST_PASSWORD
from aiohttp.test_utils import TestClient, TestServer
from test_v2_routes import H, run

aiohttp = pytest.importorskip("aiohttp")
JS = (PKG / "web" / "lfme.js").read_text()

def _png(N):
    return N.lfme.unseal((FIX / "photo.png.lfme").read_bytes(), N.load_key("test"))

async def _upload(c, name, data, ctype="application/octet-stream"):
    safe = name.replace('"', "%22")
    body = (f'--b\r\nContent-Disposition: form-data; name="file"; filename="{safe}"\r\nContent-Type: {ctype}\r\n\r\n').encode() + data + b"\r\n--b--\r\n"
    r = await c.post("/lfme/upload?mode=store", data=body, headers={**H, "Content-Type": "multipart/form-data; boundary=b"})
    return r.status, await r.json()

@pytest.mark.parametrize("name", ["🔥🎬 test [2026] #1 (final)! &%+.mp4", "영상 (100%) #테스트!@$.mp4", "a'b;c?d=e,f&g h.mp4", "!@#$%^&()[]{}+=,;'~.png"])
def test_special_chars_and_emoji_kept(N, name):
    assert N.vault.safe_name(name) == unicodedata.normalize("NFC", name)

def test_250_ascii_chars_kept_and_disk_name_within_255(N):
    name = "a" * 246 + ".mp4"
    assert len(name) == 250
    assert N.vault.safe_name(name) == name
    assert len((name + ".lfme").encode()) == 255

def test_long_names_truncated_on_utf8_boundary_keeping_extension(N):
    s = N.vault.safe_name
    assert s("a" * 400 + ".png") == "a" * 246 + ".png"
    emo = s("🔥" * 100 + ".mp4")
    assert emo.endswith(".mp4") and len(emo.encode()) <= 250 and set(emo[:-4]) == {"🔥"}
    ko = s("가" * 200 + ".webm")
    assert ko.endswith(".webm") and len(ko.encode()) <= 250
    assert len(s("🔥" * 100).encode()) <= 250

def test_traversal_and_control_chars_still_blocked(N):
    s = N.vault.safe_name
    assert s("../../etc/passwd.png") == "passwd.png"
    assert s("..\\..\\x.png") == "x.png"
    assert s(".hidden.png") == "hidden.png" and s("..") == "file"
    assert s("a\x00b.png") == "a_b.png" and s("a\nb.png") == "a_b.png"
    assert s("a\u202eb.png") == "a_b.png" and s("a\u200bb.png") == "a_b.png"
    for bad in ("../x", "a/../../x", "/abs", "a\\b", "a\x00b", ".hidden", "a/.b", "a\nb"):
        with pytest.raises(ValueError):
            N.vault.split_rel(bad)
    ok_leaf = "b" * 246 + ".mp4.lfme"
    assert len(ok_leaf.encode()) == 255
    assert N.vault.split_rel("video/" + ok_leaf) == ["video", ok_leaf]
    with pytest.raises(ValueError):
        N.vault.split_rel("video/" + "b" * 247 + ".mp4.lfme")


def test_duplicate_long_name_suffix_stays_within_255_bytes(N):
    d = N.ROOT / "input" / "encrypted" / "image"
    d.mkdir(parents=True, exist_ok=True)
    base = N.vault.safe_name("한" * 90 + ".png")
    mem = N.vault.MemFile("t")
    mem.write(_png(N) + b"dup-long")
    saved = []
    try:
        for _ in range(3):
            saved.append(N.vault.store_upload(mem, base, "image", N.load_key("test"), index=False))
        leaves = [x.split("/", 1)[1] for x in saved]
        assert len(set(leaves)) == 3
        for leaf in leaves:
            assert len(leaf.encode()) <= 255 and leaf.endswith(".png.lfme"), (len(leaf.encode()), leaf)
            assert (d / leaf).is_file()
        assert not [n for n in os.listdir(d) if n.startswith(N.vault.TMP_PREFIX)]
    finally:
        mem.close()
        for x in saved:
            try:
                N.vault.delete_enc_file("input", x)
            except ValueError:
                pass


def test_upload_view_download_zip_special_names(N, R):
    png = _png(N)
    names = {"🔥🎬 pic [2026] #1 (final)! &%+.png": png + b"s1",
             "사진 (100%) #테스트!@$.png": png + b"s2",
             "q'b;c?d=e,f&g h.png": png + b"s3",
             "L" * 246 + ".png": png + b"s4"}

    async def t(c):
        out = {}
        for nm, data in names.items():
            st, j = await _upload(c, nm, data, "image/png")
            assert st == 200 and j["ok"], (nm, j)
            rel = j["ok"][0]["file"]
            assert rel == "image/" + nm + ".lfme", ascii(rel)
            r = await c.get("/lfme/view", params={"type": "input", "file": rel, "dl": "1"})
            assert r.status == 200 and await r.read() == data
            cd = r.headers["Content-Disposition"]
            assert "filename*=UTF-8''" + quote(nm, safe="") in cd, cd
            assert "\r" not in cd and "\n" not in cd
            ascii_part = cd.split('filename="', 1)[1].split('"', 1)[0]
            assert all(ch.isascii() and (ch.isalnum() or ch in "._ -") for ch in ascii_part), ascii_part
            r = await c.get("/lfme/view", params={"type": "input", "file": rel, "thumb": "1"})
            assert r.status == 200 and (await r.read()).startswith(b"\xff\xd8")
            out[nm] = rel
        listed = {e["file"] for e in (await (await c.get("/lfme/list")).json())["input"]}
        assert set(out.values()) <= listed
        r = await c.post("/lfme/zip", json={"files": [{"type": "input", "file": v} for v in out.values()]}, headers=H)
        z = zipfile.ZipFile(io.BytesIO(await r.read()))
        assert set(z.namelist()) == {"input/image/" + nm for nm in names}
        for nm, data in names.items():
            assert z.read("input/image/" + nm) == data
        return out
    out = run(R, t)
    try:
        for rel in out.values():
            N.LFMELoadEncryptedPhoto().load(rel, "test")
    finally:
        for rel in out.values():
            N.vault.delete_enc_file("input", rel)


def _store_video(N, data, name):
    mem = N.vault.MemFile("t")
    mem.write(data)
    try:
        return N.vault.store_upload(mem, name, "video", N.load_key("test"), index=False)
    finally:
        mem.close()


def _make_av1(tmp_path):
    out = tmp_path / "av1.webm"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10", "-t", "1",
                    "-c:v", "libsvtav1", "-preset", "12", str(out)], check=True, timeout=120)
    return out.read_bytes()


def _make_black_start(tmp_path):
    out = tmp_path / "black.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:size=320x240:rate=10:duration=1.5",
                    "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=1.5",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(out)], check=True, timeout=120)
    return out.read_bytes()


def test_thumb_av1_webm_and_duration_header(N, R, tmp_path):
    rel = _store_video(N, _make_av1(tmp_path), "av1 clip.webm")
    try:
        async def t(c):
            r = await c.get("/lfme/view", params={"type": "input", "file": rel, "thumb": "1"})
            return r.status, await r.read(), dict(r.headers)
        st, body, h = run(R, t)
        assert st == 200 and body.startswith(b"\xff\xd8"), st
        assert float(h["X-LFME-Duration"]) > 0
        assert h["Cache-Control"].startswith("no-store")
    finally:
        N.vault.delete_enc_file("input", rel)


def test_thumb_retries_with_libdav1d_when_default_decoder_fails(N, R, tmp_path, monkeypatch):
    rel = _store_video(N, _make_av1(tmp_path), "av1 retry.webm")
    real = subprocess.Popen
    calls = []

    class Failed:
        returncode = 1

        def communicate(self, timeout=None):
            return b"", b"decoder failed"

        def poll(self):
            return 1

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 1

    def fake(cmd, *a, **k):
        if isinstance(cmd, list) and "image2pipe" in cmd:
            calls.append(list(cmd))
            if "libdav1d" not in cmd:
                return Failed()
            assert cmd.index("libdav1d") < cmd.index("-i")
            assert k.get("pass_fds")
        return real(cmd, *a, **k)
    monkeypatch.setattr(subprocess, "Popen", fake)
    try:
        async def t(c):
            r = await c.get("/lfme/view", params={"type": "input", "file": rel, "thumb": "1"})
            return r.status, await r.read()
        st, body = run(R, t)
        assert st == 200 and body.startswith(b"\xff\xd8")
        assert any("libdav1d" in c for c in calls) and any("libdav1d" not in c for c in calls)
    finally:
        N.vault.delete_enc_file("input", rel)


def test_thumb_black_first_frame_picks_visible_frame(N, R, tmp_path):
    from PIL import Image
    rel = _store_video(N, _make_black_start(tmp_path), "black start.mp4")
    try:
        async def t(c):
            r = await c.get("/lfme/view", params={"type": "input", "file": rel, "thumb": "1"})
            return r.status, await r.read(), r.headers.get("X-LFME-Duration")
        st, body, dur = run(R, t)
        assert st == 200 and body.startswith(b"\xff\xd8")
        px = Image.open(io.BytesIO(body)).convert("L").tobytes()
        assert sum(px) / len(px) > 12
        assert dur and float(dur) > 2
    finally:
        N.vault.delete_enc_file("input", rel)


def test_thumb_regular_mp4_still_works(N, R):
    async def t(c):
        r = await c.get("/lfme/view", params={"type": "input", "file": "video.mp4.lfme", "thumb": "1"})
        return r.status, await r.read(), r.headers.get("Cache-Control")
    st, body, cc = run(R, t)
    assert st == 200 and body.startswith(b"\xff\xd8") and cc.startswith("no-store")


def test_js_syntax_and_thumbnail_behaviour_hooks():
    subprocess.run(["node", "--check", str(PKG / "web" / "lfme.js")], check=True)
    assert "poster: viewURL(it.type, it.file," in JS
    assert "thumb=1&_=" in JS
    assert "미리보기 코덱 미지원 — 다운로드/노드 실행은 가능" in JS
    assert "new AbortController()" in JS and "signal: job.ac.signal" in JS
    assert "dropStaleThumbs();" in JS
    assert "encodeURIComponent(file)" in JS


def _alive(pid: int) -> bool:
    """프로세스가 아직 돌고 있는지(좀비는 끝난 것으로 봄)."""
    try:
        with open(f"/proc/{pid}/stat") as fh:
            state = fh.read().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


def test_thumb_cancel_kills_ffmpeg_and_stops_retries(N, R, monkeypatch):
    """L1: 브라우저가 썸네일 요청을 끊으면 돌고 있는 ffmpeg 를 바로 끝내고, 실패 재시도(libdav1d 등)를 시작하지 않는다."""
    real = subprocess.Popen
    started = []

    def slow(cmd, *a, **k):
        if isinstance(cmd, list) and "image2pipe" in cmd:
            proc = real([sys.executable, "-c", "import time; time.sleep(30)"], *a, **k)
            started.append(proc)
            return proc
        return real(cmd, *a, **k)
    monkeypatch.setattr(subprocess, "Popen", slow)

    async def main():
        async with TestClient(TestServer(R.make_app())) as c:
            await c.post("/lfme/login", json={"password": LFME_TEST_PASSWORD}, headers=H)
            req = asyncio.ensure_future(c.get("/lfme/view", params={"type": "input", "file": "video.mp4.lfme", "thumb": "1"}))
            for _ in range(200):
                if started:
                    break
                await asyncio.sleep(0.05)
            assert len(started) == 1
            pid = started[0].pid
            t0 = time.monotonic()
            req.cancel()                      # 브라우저가 AbortController 로 끊는 것과 같게 연결을 닫음
            with pytest.raises(asyncio.CancelledError):
                await req
            for _ in range(100):
                if not _alive(pid):
                    break
                await asyncio.sleep(0.02)
            took = time.monotonic() - t0
            assert not _alive(pid), "취소 뒤에도 ffmpeg 가 돌고 있음"
            assert took < 2, took
            await asyncio.sleep(1.5)
            assert len(started) == 1, f"취소 뒤 재시도가 시작됨: {len(started)}"
            assert R._THUMB_SEM.acquire(timeout=2) and R._THUMB_SEM.acquire(timeout=2)   # 자리 2개 모두 반납됨
            R._THUMB_SEM.release()
            R._THUMB_SEM.release()
    asyncio.run(main())
