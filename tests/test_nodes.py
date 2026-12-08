"""노드 기능 테스트(합성 미디어·테스트 키만). 박스: folder_paths 스텁. 워크스테이션: LFME_COMFY=/home/accel/ComfyUI.
필요: CREDENTIALS_DIRECTORY 에 lfme-test.key(= fixtures/test.key 와 같은 키), LFME_FIX=fixtures 폴더."""
from __future__ import annotations
import hashlib, importlib, json, os, shutil, subprocess, sys, types
from pathlib import Path
import pytest

FIX = Path(os.environ.get("LFME_FIX", Path(__file__).resolve().parents[1] / "fixtures"))
from conftest import PKG
MAN = json.loads((FIX / "manifest.json").read_text())


def test_key_ids(N):
    assert "test" in N.key_ids()
    with pytest.raises(RuntimeError):
        N.load_key("../x")


@pytest.mark.parametrize("name", [n for n in MAN if n.startswith("blob-")])
def test_lf_blob_decrypt(N, name):
    import io
    k = N.load_key("test")
    buf = io.BytesIO()
    m = MAN[name]
    N.lfme.unseal_file_to(N._input_path(name), buf, k, m["owner"], m["asset"])
    assert hashlib.sha256(buf.getvalue()).hexdigest() == m["sha256"]


def test_load_video(N):
    imgs, audio, fps, n = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test")
    assert tuple(imgs.shape) == (48, 240, 320, 3) and n == 48 and abs(fps - 24) < 1e-6
    assert audio["sample_rate"] == 44100 and audio["waveform"].shape[1] == 2
    assert abs(audio["waveform"].shape[2] / 44100 - 2.0) < 0.05
    assert 0.0 <= float(imgs.min()) and float(imgs.max()) <= 1.0
    imgs2, a2, _, n2 = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test", frame_load_cap=10, skip_first_frames=12)
    assert n2 == 10 and abs(a2["waveform"].shape[2] / 44100 - 10 / 24) < 0.03
    assert float((imgs2[0] - imgs[12]).abs().max()) < 1e-6


def test_load_photo(N):
    img, mask = N.LFMELoadEncryptedPhoto().load("photo.png.lfme", "test")
    assert tuple(img.shape) == (1, 129, 257, 3) and tuple(mask.shape) == (1, 129, 257)
    assert float(mask[0, :, :128].min()) == 1.0 and float(mask[0, :, 128:].max()) == 0.0
    img, mask = N.LFMELoadEncryptedPhoto().load("photo.jpg.lfme", "test")
    assert tuple(img.shape) == (1, 48, 64, 3) and float(mask.abs().max()) == 0.0
    img, _ = N.LFMELoadEncryptedPhoto().load("photo-lfctx.png.lfme", "test", owner="3", asset="photo/0123456789abcdef")
    assert tuple(img.shape) == (1, 129, 257, 3)
    with pytest.raises(N.lfme.LFMEError):
        N.LFMELoadEncryptedPhoto().load("photo-lfctx.png.lfme", "test")       # 문맥 틀림


def test_save_roundtrip(N):
    imgs, audio, fps, n = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test")
    r = N.LFMESaveVideoEncrypted().save(imgs[:, :239, :319], fps, "rt", 19, "test", audio=audio)
    rel = r["result"][0]
    assert rel.startswith("encrypted/rt_") and rel.endswith(".mp4.lfme")
    out = N.ROOT / "output" / rel
    assert out.read_bytes()[:6] == b"LFME\0\2" and (out.stat().st_mode & 0o777) == 0o600
    shutil.copy(out, N.ROOT / "input" / "encrypted" / "rt.mp4.lfme")
    i2, a2, f2, n2 = N.LFMELoadEncryptedVideo().load("rt.mp4.lfme", "test")
    assert n2 == n and abs(f2 - fps) < 1e-3 and tuple(i2.shape[1:3]) == (240, 320)   # 짝수로 pad
    assert abs(a2["waveform"].shape[2] - audio["waveform"].shape[2]) / 44100 < 0.05
    assert float((i2[:, :239, :319] - imgs[:, :239, :319]).abs().mean()) < 0.03
    # 저장본 평문(mp4)에 메타데이터 없음
    import io
    buf = io.BytesIO()
    N.lfme.unseal_file_to(out, buf, N.load_key("test"))
    assert b"prompt" not in buf.getvalue() and b"workflow" not in buf.getvalue()
    os.environ["LFME_LAST_SAVE"] = str(out)
    # 오디오 없이
    r = N.LFMESaveVideoEncrypted().save(imgs[:5], 12.0, "na", 23, "test")
    assert (N.ROOT / "output" / r["result"][0]).exists()


def test_paths(N, tmp_path):
    for bad in ("../x", "/etc/passwd", "", "a/../../x", "nope.lfme"):
        with pytest.raises(ValueError):
            N._input_path(bad)
    outside = tmp_path / "o.lfme"; outside.write_bytes(b"x")
    ln = N.ROOT / "input" / "encrypted" / "ln.lfme"
    ln.symlink_to(outside)
    with pytest.raises(ValueError):
        N._input_path("ln.lfme")
    ln.unlink()
    assert N.LFMELoadEncryptedVideo.VALIDATE_INPUTS("../x") != True
    for bad in ("../a", "a/b", "", ".x"):
        with pytest.raises(ValueError):
            N.LFMESaveVideoEncrypted().save(None, 24.0, bad, 19, "test")


def test_tampered_and_truncated(N):
    src = (FIX / "video.mp4.lfme").read_bytes()
    d = N.ROOT / "input" / "encrypted"
    x = bytearray(src); x[40 + 100] ^= 1
    (d / "tam.lfme").write_bytes(bytes(x))
    (d / "cut.lfme").write_bytes(src[:-1])
    (d / "plain.lfme").write_bytes(b"\x00\x00\x00\x18ftypmp42 not encrypted")
    for f in ("tam.lfme", "cut.lfme", "plain.lfme"):
        with pytest.raises(N.lfme.LFMEError):
            N.LFMELoadEncryptedVideo().load(f, "test")
        with pytest.raises(N.lfme.LFMEError):
            N.LFMELoadEncryptedPhoto().load(f, "test")
    for f in ("tam.lfme", "cut.lfme", "plain.lfme"):         # 심은 가짜 파일 정리(평문 검사 테스트가 깨끗한 트리를 보게)
        (d / f).unlink()


def _memfds():
    out = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            t = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        if t.startswith("/memfd:lfme"):
            out.append(t)
    return out


def test_no_plaintext_files(N, monkeypatch):
    """(1) input/output/temp 에 LFME 아닌 파일 없음. (2) memfd 가 남지 않음(닫힘).
    (3) memfd 를 못 쓰는 경우(/dev/shm 대체 경로)도 실제로 돌려서 /dev/shm 에 이름 있는 파일이 안 남는지 확인
    — 예전 테스트는 memfd 가 되면 /dev/shm 을 안 써서 항상 통과했다."""
    before = len(_memfds())
    N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test", frame_load_cap=3)
    N.LFMELoadEncryptedPhoto().load("photo.png.lfme", "test")
    imgs, audio, fps, n = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test", start_time=0.0, duration=0.25)
    assert len(_memfds()) == before
    used = []
    def boom(*a, **k):
        used.append(1)
        raise OSError("no memfd")
    monkeypatch.setattr(os, "memfd_create", boom)
    seen = []
    real_mkstemp = N.vault.tempfile.mkstemp
    def spy(*a, **k):
        fd, p = real_mkstemp(*a, **k)
        seen.append(p)
        return fd, p
    monkeypatch.setattr(N.vault.tempfile, "mkstemp", spy)
    out = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test", frame_load_cap=3)
    assert used and seen and out[3] == 3                     # 대체 경로를 실제로 탔음
    shm = Path(N._SHM)
    assert all(not os.path.exists(p) for p in seen)          # 만들자마자 unlink
    assert not shm.exists() or not any(shm.iterdir())
    bad = []
    for d in ("input", "output", "temp"):
        for p in (N.ROOT / d).rglob("*"):
            if p.is_file() and p.name != "plain.lfme" and p.read_bytes()[:4] != b"LFME" \
                    and "lfme-manifests" not in p.parts:
                bad.append(str(p))
    assert not bad, bad
