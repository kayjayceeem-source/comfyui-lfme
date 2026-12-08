"""rv2: lfme/bip39/vault/노드 새 기능·수정 사항. 합성 미디어와 테스트 키만."""
from __future__ import annotations
import ctypes, hashlib, io, json, os, resource, shutil, sys, tracemalloc
from pathlib import Path
import pytest
import torch
from conftest import FIX, MAN, PKG

C = 1 << 16


# ---------- lfme ----------
def test_l1_v1_cap(N, tmp_path):
    L = N.lfme
    p = tmp_path / "v1.lfme"; p.write_bytes(b"LFME\x01" + os.urandom(L.V1_MAX + 1))
    tracemalloc.start()
    with pytest.raises(L.LFMEError):
        L.unseal_file_to(p, io.BytesIO(), N.load_key("test"))
    assert tracemalloc.get_traced_memory()[1] < 2 * 1024 * 1024
    tracemalloc.stop()


def test_open_ro_rejects_symlink_and_dir(N, tmp_path):
    L = N.lfme
    k = N.load_key("test")
    (tmp_path / "real.lfme").write_bytes(L.seal(b"x", k))
    (tmp_path / "ln.lfme").symlink_to(tmp_path / "real.lfme")
    with pytest.raises(L.LFMEError):
        L.unseal_file_to(tmp_path / "ln.lfme", io.BytesIO(), k)
    with pytest.raises(L.LFMEError):
        L.unseal_file_to(tmp_path, io.BytesIO(), k)


@pytest.mark.parametrize("n", [1, C - 1, C, C + 1, 17 * C + 5])
def test_iter_range(N, n):
    L = N.lfme; k = N.load_key("test")
    d = os.urandom(n); b = L.seal(d, k)
    r = L.Reader(io.BytesIO(b), len(b), k)
    for s, e in [(0, n - 1), (0, 0), (n - 1, n - 1), (n // 3, n - n // 4 - 1), (C - 1 if n > C else 0, min(n - 1, C))]:
        if s <= e:
            assert b"".join(r.iter_range(s, e)) == d[s:e + 1]


def test_context_and_weak_key(N):
    L = N.lfme
    k = N.load_key("test")
    with pytest.raises(L.LFMEError):
        L.seal(b"x", k, "comfyui", "a:b")
    for bad in (b"00" * 32, b"ab" * 32, bytes(32), (b"\x01\x02" * 16)):
        with pytest.raises(L.LFMEError):
            L.parse_master(bad)
    assert len(k.fingerprint()) == 16 and k.fingerprint() not in repr(k)


# ---------- bip39 ----------
def test_bip39_vectors_and_roundtrip(N):
    import bip39
    assert bip39.to_phrase(bytes(32)) == " ".join(["abandon"] * 23 + ["art"])
    assert bip39.to_phrase(b"\xff" * 32) == " ".join(["zoo"] * 23 + ["vote"])
    assert bip39.to_phrase(bytes.fromhex("7f" * 32)).split()[-1] == "title"      # BIP39 공식 벡터
    for _ in range(200):
        k = os.urandom(32)
        ph = bip39.to_phrase(k)
        assert bip39.from_phrase(ph) == k
        assert bip39.from_phrase("  " + ph.upper().replace(" ", "\n  ") + "\n") == k
        assert bip39.from_phrase(" ".join(w[:4] for w in ph.split())) == k       # 앞 4글자만 적어도 됨


def test_bip39_errors(N):
    import bip39
    k = os.urandom(32)
    w = bip39.to_phrase(k).split()
    bad = 0
    for i in range(24):                       # 한 단어만 바꾸면 체크섬(8비트)이 거의 항상 잡음
        x = list(w); x[i] = "zoo" if w[i] != "zoo" else "abandon"
        try:
            assert bip39.from_phrase(" ".join(x)) != k
        except bip39.PhraseError as e:
            assert "체크섬" in str(e); bad += 1
    assert bad >= 20
    with pytest.raises(bip39.PhraseError, match="24"):
        bip39.from_phrase(" ".join(w[:23]))
    with pytest.raises(bip39.PhraseError, match="3번째"):
        bip39.from_phrase(" ".join(w[:2] + ["xyzzyq"] + w[3:]))
    with pytest.raises(bip39.PhraseError) as e:
        bip39.from_phrase(" ".join(w[:5] + ["qqqq"] + w[6:]))
    assert all(x not in str(e.value) for x in w if len(x) > 3)       # 오류에 문구 내용 없음


# ---------- 하드닝·키 ----------
def test_m1_process_not_dumpable(N):
    libc = ctypes.CDLL(None)
    assert libc.prctl(3, 0, 0, 0, 0) == 0                              # PR_GET_DUMPABLE
    assert resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)
    assert N.HARDEN == {"rlimit_core": True, "dumpable": True}


def test_m4_missing_key_only_fails_node(N, monkeypatch):
    monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    assert N.key_ids() == ["default"]
    for fn in (lambda: N.LFMELoadEncryptedPhoto().load("photo.png.lfme", "default"),
               lambda: N.LFMESavePhotoEncrypted().save(torch.zeros(1, 8, 8, 3), "k", "png", 90, "default")):
        with pytest.raises(RuntimeError, match="키가 없어요"):
            fn()
    assert N.LFMELoadEncryptedPhoto.INPUT_TYPES()           # 노드 목록(object_info)은 그대로


# ---------- vault 경로 ----------
def test_vault_paths(N, tmp_path):
    V = N.vault
    out = N.ROOT / "output" / "encrypted"
    (out / "sub").mkdir(parents=True, exist_ok=True)
    (out / "sub" / "a.png.lfme").write_bytes(b"LFME")
    assert V.enc_path("output", "sub/a.png.lfme").endswith("sub/a.png.lfme")
    (out / "dl").symlink_to(tmp_path, target_is_directory=True)
    (tmp_path / "x.lfme").write_bytes(b"LFME")
    (out / "fl.lfme").symlink_to(tmp_path / "x.lfme")
    for bad in ("dl/x.lfme", "fl.lfme", "../input/encrypted/video.mp4.lfme", "/etc/passwd", ".hidden", "sub/.x",
                "sub//a.png.lfme", "a\\b", "sub/../sub/a.png.lfme", ""):
        with pytest.raises((ValueError, TypeError)):
            V.open_enc_file("output", bad)
    with pytest.raises(ValueError):
        V.open_enc_file("other", "a")
    names = [e["file"] for e in V.list_enc("output")]
    assert "sub/a.png.lfme" in names and not any(n.startswith(("dl", "fl")) for n in names)
    with pytest.raises(ValueError):
        V.delete_enc_file("output", "fl.lfme")                # 링크는 안 지움
    assert (out / "fl.lfme").is_symlink()
    V.delete_enc_file("output", "sub/a.png.lfme")
    assert not (out / "sub" / "a.png.lfme").exists()
    (out / "dl").unlink(); (out / "fl.lfme").unlink()


def test_sniff_and_names(N):
    V = N.vault
    assert V.sniff(b"\x89PNG\r\n\x1a\n" + b"\0" * 8, "a.png") == "image"
    assert V.sniff(b"\x89PNG\r\n\x1a\n", "a.mp4") is None                   # 확장자·내용 불일치
    assert V.sniff(b"\0\0\0\x18ftypisom", "v.MP4") == "video"
    assert V.sniff(b"%!PS-Adobe", "x.eps") is None
    assert V.sniff(b"<html>", "x.html") is None
    assert V.safe_name("../../etc/pa ss.PNG") == "pa ss.png"                   # 공백은 그대로(한글 이름 수정)
    assert V.safe_name(".hidden") == "hidden"


# ---------- 업로드 → 암호화 노드 ----------
def _stage(N, data, name):
    m = N.vault.MemFile("t"); m.write(data)
    kind = N.vault.sniff(m.head(), name)
    return N.STAGE.put(m, name, kind)


def test_upload_encrypt_nodes(N):
    png = N.lfme.unseal((FIX / "photo.png.lfme").read_bytes(), N.load_key("test"))
    mp4 = N.lfme.unseal((FIX / "video.mp4.lfme").read_bytes(), N.load_key("test"))
    toks = [_stage(N, png, "my photo.png"), _stage(N, mp4, "clip.mp4")]
    (up,) = N.LFMEUploadBatch().run(json.dumps(toks))
    r = N.LFMEEncryptUploads().run(up, "test")
    files = r["result"][0].split("\n")
    assert files == ["image/my photo.png.lfme", "video/clip.mp4.lfme"]   # 공백은 그대로
    for f in files:
        p = N.ROOT / "input" / "encrypted" / f
        assert p.read_bytes()[:6] == b"LFME\0\2" and (p.stat().st_mode & 0o777) == 0o600
    assert N.STAGE.peek(toks[0]) is None                          # 메모리 보관 해제
    with pytest.raises(RuntimeError, match="만료"):
        N.LFMEEncryptUploads().run(up, "test")                    # 다시 실행하면 친절한 오류
    img, _ = N.LFMELoadEncryptedPhoto().load("image/my photo.png.lfme", "test")
    assert tuple(img.shape) == (1, 129, 257, 3)
    _, _, _, n = N.LFMELoadEncryptedVideo().load("video/clip.mp4.lfme", "test", frame_load_cap=5)
    assert n == 5
    t3 = _stage(N, png, "my photo.png")
    assert N.LFMEEncryptUploads().run([t3], "test", "keep")["result"][0] == "image/my photo_1.png.lfme"   # 덮어쓰기 없음
    t4 = _stage(N, png, "secret-name.png")
    f4 = N.LFMEEncryptUploads().run([t4], "test", "random")["result"][0]
    assert "secret" not in f4 and f4.endswith(".png.lfme")
    assert "image/my photo.png.lfme" in N.LFMELoadEncryptedPhoto.INPUT_TYPES()["required"]["file"][0]
    assert "image/my photo.png.lfme" not in N.LFMELoadEncryptedVideo.INPUT_TYPES()["required"]["file"][0]
    with pytest.raises(ValueError):
        N.LFMEUploadBatch().run('{"a":1}')


def test_stage_ttl_and_cap(N, monkeypatch):
    t = _stage(N, b"\x89PNG\r\n\x1a\nxxxx", "a.png")
    m = N.STAGE.peek(t)[0]
    N.STAGE.sweep(now=10 ** 12)
    assert N.STAGE.peek(t) is None and m.fd is None               # 만료 → 메모리 파일 닫힘
    monkeypatch.setattr(N.vault, "STAGE_MAX", 10)
    assert not N.STAGE.reserve_ok(11)


# ---------- 사진 저장 ----------
def test_save_photo_roundtrip(N):
    from PIL import Image
    g = torch.Generator().manual_seed(1)
    imgs = torch.rand((2, 33, 47, 3), generator=g)
    mask = torch.zeros((2, 33, 47)); mask[:, :, :10] = 1.0
    r = N.LFMESavePhotoEncrypted().save(imgs, "ph", "png", 95, "test", mask=mask)
    rels = r["result"][0].split("\n")
    assert len(rels) == 2 and all(x.startswith("encrypted/ph_") and x.endswith(".png.lfme") for x in rels)
    assert r["ui"]["lfme"][0] == {"type": "output", "file": rels[0][len("encrypted/"):], "kind": "image"}
    k = N.load_key("test")
    for i, rel in enumerate(rels):
        p = N.ROOT / "output" / rel
        assert (p.stat().st_mode & 0o777) == 0o600 and p.read_bytes()[:4] == b"LFME"
        pt = N.lfme.unseal(p.read_bytes(), k)
        assert b"tEXt" not in pt and b"iTXt" not in pt and b"eXIf" not in pt and b"prompt" not in pt and b"workflow" not in pt
        im = Image.open(io.BytesIO(pt)); assert im.mode == "RGBA" and im.size == (47, 33)
        img, mk = N.LFMELoadEncryptedPhoto().load(rel[len("encrypted/"):], "test", source="output")
        exp = (imgs[i].clamp(0, 1) * 255).round() / 255
        assert float((img[0] - exp).abs().max()) < 1e-6                 # png 무손실
        assert float(mk[0, :, :10].min()) == 1.0 and float(mk[0, :, 10:].max()) == 0.0
    for fmt in ("webp", "jpg"):
        rel = N.LFMESavePhotoEncrypted().save(imgs[:1], "q" + fmt, fmt, 90, "test")["result"][0]
        img, _ = N.LFMELoadEncryptedPhoto().load(rel[len("encrypted/"):], "test", source="output")
        assert tuple(img.shape) == (1, 33, 47, 3)
    for bad in ("../a", "a/b", ""):
        with pytest.raises(ValueError):
            N.LFMESavePhotoEncrypted().save(imgs, bad, "png", 95, "test")
    with pytest.raises(ValueError):
        N.LFMESavePhotoEncrypted().save(imgs, "ok", "tiff", 95, "test")


def test_load_output_video(N):
    imgs, audio, fps, n = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test", frame_load_cap=12)
    rel = N.LFMESaveVideoEncrypted().save(imgs, fps, "ov", 23, "test", audio=audio)["result"][0]
    i2, a2, f2, n2 = N.LFMELoadEncryptedVideo().load(rel[len("encrypted/"):], "test", source="output")
    assert n2 == 12 and abs(f2 - fps) < 1e-3 and a2 is not None
    assert N.LFMELoadEncryptedVideo.VALIDATE_INPUTS(rel[len("encrypted/"):], source="output") is True
    assert N.LFMELoadEncryptedVideo.VALIDATE_INPUTS(rel[len("encrypted/"):], source="input") is not True
    with pytest.raises(ValueError):
        N.LFMELoadEncryptedVideo().load("x", "test", source="temp")


def test_video_type_plumbing(N, monkeypatch):
    """코어 VIDEO 가 있는 ComfyUI 흉내: run() 은 5번째로 VideoFromFile(BytesIO) — 평문은 메모리(BytesIO)에만.
    실제 코어 연결은 live 테스트(comfy_live_check.py)."""
    got = {}

    class FakeVFF:
        def __init__(self, f):
            got["src"] = f

        def save_to(self, buf, format=None):
            got["src"].seek(0); buf.write(got["src"].read())
    monkeypatch.setattr(N, "HAS_VIDEO", True)
    monkeypatch.setattr(N, "_VideoFromFile", FakeVFF)
    monkeypatch.setattr(N, "_VideoContainer", None)
    if ("VIDEO", "video") not in N._V_OUT:
        monkeypatch.setattr(N, "_V_OUT", N._V_OUT[:4] + [("VIDEO", "video")] + N._V_OUT[4:])
    out = N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", frame_load_cap=4, decoder="ffmpeg")
    assert len(out) == 10 and [n for _, n in N._V_OUT][4] == "video" and out[3] == 4 and isinstance(got["src"], io.BytesIO)
    plain = N.lfme.unseal((FIX / "video.mp4.lfme").read_bytes(), N.load_key("test"))
    assert got["src"].getvalue() == plain
    out = N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", decode_frames=False)
    assert out[3] == 0 and got["src"].getvalue() == plain
    r = N.LFMESaveVideoEncrypted().save(None, 24.0, "vid", 19, "test", video=out[4])
    p = N.ROOT / "output" / r["result"][0]
    assert N.lfme.unseal(p.read_bytes(), N.load_key("test")) == plain           # 재인코딩 없이 그대로
    with pytest.raises(ValueError):
        N.LFMESaveVideoEncrypted().save(None, 24.0, "vid", 19, "test")
    # 코어(PyAV, 프로세스 안)로 넘기기 전 매직 확인: hls/concat 같은 목록 파일은 VIDEO 로 안 넘어감
    d = N.ROOT / "input" / "encrypted" / "video"; d.mkdir(parents=True, exist_ok=True)
    (d / "list.mp4.lfme").write_bytes(N.lfme.seal(b"#EXTM3U\n#EXTINF:1,\nfile:///etc/passwd\n", N.load_key("test")))
    with pytest.raises(RuntimeError, match="형식"):
        N.LFMELoadEncryptedVideo().run("video/list.mp4.lfme", "test", decode_frames=False)
    (d / "list.mp4.lfme").unlink()


COMFY = os.environ.get("LFME_COMFY_DIR")


@pytest.mark.skipif(not COMFY, reason="LFME_COMFY_DIR(실제 ComfyUI 폴더) 가 있을 때만")
def test_core_decoder_parity(N, monkeypatch):
    """decoder=auto(코어) 의 IMAGE 가 코어 VideoFromFile.get_components() 와 비트 단위로 같고, cap/skip 이 프레임 정확한지."""
    sys.path.insert(0, COMFY)
    vff = pytest.importorskip("comfy_api.input_impl").VideoFromFile
    monkeypatch.setattr(N, "HAS_VIDEO", True)
    monkeypatch.setattr(N, "_VideoFromFile", vff)
    plain = N.lfme.unseal((FIX / "video.mp4.lfme").read_bytes(), N.load_key("test"))
    ref = vff(io.BytesIO(plain)).get_components()
    out = N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test")
    assert torch.equal(out[0], ref.images) and out[3] == ref.images.shape[0] and abs(out[2] - float(ref.frame_rate)) < 1e-9
    if ref.audio is not None:
        assert torch.equal(out[1]["waveform"], ref.audio["waveform"])
    total = ref.images.shape[0]
    for cap, skip in ((5, 0), (0, 3), (4, 2), (3, total - 2)):
        o = N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", frame_load_cap=cap, skip_first_frames=skip)
        exp = ref.images[skip: skip + cap] if cap else ref.images[skip:]
        assert o[3] == exp.shape[0] and torch.equal(o[0], exp), (cap, skip, o[3], exp.shape[0])


# ---------- 대량 로드 + manifest ----------
def test_batch_load_and_manifest(N, tmp_path):
    imgs = torch.rand((3, 16, 24, 3))
    N.LFMESavePhotoEncrypted().save(imgs, "bt", "png", 95, "test")
    r = N.LFMELoadEncryptedBatch().load("output", "image", "bt_*.png.lfme", "test", 64, export_manifest=True)
    ims, mks, aus, fps, sel, man = r["result"]
    assert len(ims) == 3 and sel == sorted(sel) and all(tuple(x.shape) == (1, 16, 24, 3) for x in ims)
    j = json.loads(man)
    assert j["lfme_manifest"] == 1 and [x["file"] for x in j["files"]] == sel and all(x["type"] == "output" for x in j["files"])
    mf = N.ROOT / "output" / r["ui"]["lfme_manifest_file"][0]
    assert json.loads(mf.read_text()) == j and (mf.stat().st_mode & 0o777) == 0o600
    r2 = N.LFMELoadEncryptedBatch().load("output", "image", "*", "test", 64, files=sel[0] + "\n" + sel[2])
    assert r2["result"][4] == [sel[0], sel[2]]
    rv = N.LFMELoadEncryptedBatch().load("input", "video", "*", "test", 64, frame_load_cap=4)
    assert rv["result"][4] and all(x.shape[0] == 4 for x in rv["result"][0]) and rv["result"][3][0] > 0
    for bad in ("../x", "/etc/passwd", "a/../../b"):
        with pytest.raises((ValueError, TypeError)):
            N.LFMELoadEncryptedBatch().load("output", "image", "*", "test", 64, files=bad)
    with pytest.raises(ValueError, match="많아요"):
        N.LFMELoadEncryptedBatch().load("output", "image", "bt_*", "test", 2)
    with pytest.raises(ValueError):
        N.LFMELoadEncryptedBatch().load("output", "image", "../*", "test", 64)


# ---------- 상한 ----------
def test_caps(N, monkeypatch):
    monkeypatch.setattr(N, "MAX_DECODED", 320 * 240 * N.DECODED_BPP * 5)
    with pytest.raises(RuntimeError, match="상한"):
        N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test")
    _, _, _, n = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test", frame_load_cap=5)
    assert n == 5
    monkeypatch.setattr(N, "MAX_PIXELS", 100)
    with pytest.raises(RuntimeError, match="해상도"):
        N.LFMELoadEncryptedPhoto().load("photo.png.lfme", "test")


def test_error_text_has_no_fd_path(N):
    k = N.load_key("test")
    (N.ROOT / "input" / "encrypted" / "junk.mp4.lfme").write_bytes(N.lfme.seal(os.urandom(5000), k))
    with pytest.raises(RuntimeError) as e:
        N.LFMELoadEncryptedVideo().load("junk.mp4.lfme", "test")
    assert "/proc/self/fd" not in str(e.value)
    (N.ROOT / "input" / "encrypted" / "junk.mp4.lfme").unlink()


@pytest.mark.skipif(not COMFY, reason="LFME_COMFY_DIR(실제 ComfyUI 폴더) 가 있을 때만")
def test_core_photo_parity(N, monkeypatch):
    """사진: 코어 LoadImage 와 같은 디코더 → jpg/png 픽셀·마스크가 비트 단위로 같음."""
    sys.path.insert(0, COMFY)
    vff = pytest.importorskip("comfy_api.input_impl").VideoFromFile
    monkeypatch.setattr(N, "HAS_VIDEO", True)
    monkeypatch.setattr(N, "_VideoFromFile", vff)
    for f in ("photo.jpg.lfme", "photo.png.lfme"):
        plain = N.lfme.unseal((FIX / f).read_bytes(), N.load_key("test"))
        ref = vff(io.BytesIO(plain)).get_components()
        im, mk = N.LFMELoadEncryptedPhoto().load(f, "test")
        assert torch.equal(im, ref.images.to(torch.float32)), f
        exp = (1.0 - ref.alpha[..., -1]) if ref.alpha is not None else torch.zeros((im.shape[0], 64, 64))
        assert torch.equal(mk, exp.to(torch.float32)), f
