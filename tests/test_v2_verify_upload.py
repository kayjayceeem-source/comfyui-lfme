"""verify-no-plaintext 스크립트와 Load 노드용 /lfme/upload(mode=store) 경로. 내용은 출력·로그에 넣지 않음."""
from __future__ import annotations
import os, subprocess, sys
from pathlib import Path
import pytest
aiohttp = pytest.importorskip("aiohttp")
from conftest import PKG, FIX
from test_v2_routes import H, PW, run, _login, plain

VERIFY = PKG / "tools" / "verify-no-plaintext"


def _scan(root: Path, extra=None):
    cmd = [sys.executable, str(VERIFY), "--input", str(root / "input"),
           "--output", str(root / "output"), "--temp", str(root / "temp"),
           "--ctx", "3:photo/0123456789abcdef"]            # LF 연동 fixture(photo-lfctx) 의 owner:asset
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def test_verify_no_plaintext_script_clean_and_detects(N, tmp_path):
    # 워크플로 후: 암호문만 있으면 0
    r = _scan(N.ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.startswith("ok\t0\t")
    # 심은 평문 png 는 경로·종류만, 내용은 stdout/stderr 에 없음
    png = b"\x89PNG\r\n\x1a\n" + b"\0" * 32 + b"SECRET-PAYLOAD-NOT-TO-PRINT"
    planted = N.ROOT / "temp" / "leaked.png"
    planted.write_bytes(png)
    r = _scan(N.ROOT)
    assert r.returncode == 1
    assert "PLAIN\timage\t" in r.stdout and str(planted) in r.stdout
    blob = r.stdout + r.stderr
    assert "SECRET-PAYLOAD-NOT-TO-PRINT" not in blob
    assert png[8:] not in blob.encode("utf-8", "replace")
    planted.unlink()
    # .lfme 이지만 LFME 매직이 아니면 평문
    fake = N.ROOT / "output" / "encrypted"
    fake.mkdir(parents=True, exist_ok=True)
    bad = fake / "not-really.mp4.lfme"
    bad.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"X" * 20)
    r = _scan(N.ROOT)
    assert r.returncode == 1 and "PLAIN\tvideo\t" in r.stdout and bad.name in r.stdout
    bad.unlink()


def test_workflow_nodes_leave_no_plaintext(N):
    imgs, audio, fps, n = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test", start_time=0.0, duration=0.25)
    N.LFMELoadEncryptedPhoto().load("photo.png.lfme", "test")
    if getattr(N, "HAS_VIDEO", False) and hasattr(N, "LFMECreateVideo"):
        N.LFMECreateVideo().run(imgs[:4], float(fps), audio=None, key_id="test")
    if hasattr(N, "LFMELoadImageGallery"):
        N.LFMELoadImageGallery().load("photo.png.lfme", "test")
    if hasattr(N, "LFMELoadVideoGallery"):
        N.LFMELoadVideoGallery().load("video.mp4.lfme", "test", frame_load_cap=3)
    r = _scan(N.ROOT)
    assert r.returncode == 0, r.stdout + r.stderr


def test_upload_store_selects_encrypted_and_no_plaintext(N, R):
    """Load 노드 업로드와 같은 경로: /lfme/upload?mode=store, 메모리만, input/encrypted/{image,video}/.lfme."""
    png, mp4 = plain(N, "photo.png.lfme") + b"verify-upload", plain(N, "video.mp4.lfme") + b"verify-upload"

    async def t(c):
        # 세션 없으면 401 (코어 /upload/image 가 아님)
        r0 = await c.post("/lfme/upload?mode=store", data=__import__("test_v2_routes", fromlist=["_form"])._form([("nologin.png", png + b"-nologin")]), headers=H)   # 내용이 같으면 '이미 있음'이 되므로 다르게
        # this client is already logged in by run(); check structure instead
        r = await c.post("/lfme/upload?mode=store", data=__import__("test_v2_routes", fromlist=["_form"])._form([
            ("node-up.png", png), ("node-up.mp4", mp4)]), headers=H)
        j = await r.json()
        assert r.status == 200, j
        files = {x["kind"]: x["file"] for x in j["ok"]}
        assert files["image"].startswith("image/") and files["image"].endswith(".png.lfme")
        assert files["video"].startswith("video/") and files["video"].endswith(".mp4.lfme")
        return files

    files = run(R, t)
    img_p = N.ROOT / "input" / "encrypted" / files["image"]
    vid_p = N.ROOT / "input" / "encrypted" / files["video"]
    assert img_p.is_file() and img_p.read_bytes()[:4] == b"LFME"
    assert vid_p.is_file() and vid_p.read_bytes()[:4] == b"LFME"
    # 평문 원본이 input/output/temp 에 남지 않음
    r = _scan(N.ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    # 위젯이 고를 파일을 바로 불러올 수 있음
    im, mask = N.LFMELoadEncryptedPhoto().load(files["image"], "default", source="input")
    assert tuple(im.shape)[0] == 1
    imgs, audio, fps, n = N.LFMELoadEncryptedVideo().load(files["video"], "default", source="input", frame_load_cap=3)
    assert n == 3
    r = _scan(N.ROOT)
    assert r.returncode == 0, r.stdout + r.stderr


def test_upload_store_requires_session(N, R):
    png = plain(N, "photo.png.lfme")
    from test_v2_routes import _form

    async def t(c):
        r = await c.post("/lfme/upload?mode=store", data=_form([("x.png", png)]), headers=H)
        assert r.status in (401, 403)
        # 코어 업로드 경로를 쓰지 않음: 이 테스트 앱에 /upload/image 없음
        r2 = await c.post("/upload/image", data=_form([("x.png", png)]))
        assert r2.status in (404, 405, 501)
    run(R, t, login=False)
