"""여러 포맷 저장·불러오기 왕복, 확장 출력(MASK·크기·VHS_VIDEOINFO·경로). 합성 프레임·테스트 키만."""
from __future__ import annotations
import math, os
import pytest
import torch


def _frames(n=12, h=48, w=64):
    x = torch.linspace(0, 1, h * w * 3).reshape(1, h, w, 3).repeat(n, 1, 1, 1).clone()
    for i in range(n):
        x[i, 10:20, 2 + 4 * i:12 + 4 * i] = torch.tensor([1.0, 0.0, 0.0])
    return x


AUDIO = {"waveform": torch.sin(torch.arange(44100) / 10.0).reshape(1, 1, -1) * 0.3, "sample_rate": 44100}
VKEYS = {"source_fps", "source_frame_count", "source_duration", "source_width", "source_height",
         "loaded_fps", "loaded_frame_count", "loaded_duration", "loaded_width", "loaded_height"}


@pytest.mark.parametrize("fmt", ["mp4", "mp4-h265", "webm", "mov", "gif", "webp"])
def test_video_format_roundtrip(N, fmt):
    x = _frames()
    spec = N.media.VIDEO_OUT[fmt]
    r = N.LFMESaveVideoEncrypted().save(x, 12.0, "fmt", 19, "test", audio=AUDIO, format=fmt)
    rel = r["result"][0]
    assert rel.endswith(f".{spec['ext']}.lfme")
    p = N.ROOT / "output" / rel
    assert (p.stat().st_mode & 0o777) == 0o600
    assert r["ui"]["lfme"][0]["kind"] == N.media.kind_of_name(rel)
    fn = rel.split("/", 1)[1]
    assert fn in N._combo_video()                                           # 영상 로더 목록에 gif/webp 포함
    out = N.LFMELoadEncryptedVideo().run(fn, "test", source="output", decoder="ffmpeg")
    d = dict(zip(N.LFMELoadEncryptedVideo.RETURN_NAMES, out))
    assert d["frame_count"] == 12 and tuple(d["images"].shape) == (12, 48, 64, 3)
    assert float((d["images"] - x).abs().mean()) < 0.03
    assert abs(d["fps"] - 12.0) < 0.6                                       # gif 는 1/100초 단위 → 12.5
    assert (d["audio"] is not None) == bool(spec["a"])
    assert d["width"] == 64 and d["height"] == 48 and d["mask"].shape[0] == 12
    assert set(d["video_info"]) == VKEYS and d["video_info"]["loaded_frame_count"] == 12
    assert d["path"] == ""                                                  # 연결 안 됨 → 경로 안 냄
    o2 = N.LFMELoadEncryptedVideo().run(fn, "test", source="output", decoder="ffmpeg", frame_load_cap=4, skip_first_frames=3)
    d2 = dict(zip(N.LFMELoadEncryptedVideo.RETURN_NAMES, o2))
    assert d2["frame_count"] == 4 and torch.allclose(d2["images"], d["images"][3:7], atol=0.08)


def test_save_format_rejects_unknown(N):
    with pytest.raises(ValueError):
        N.LFMESaveVideoEncrypted().save(_frames(2), 12.0, "x", 19, "test", format="avi")
    assert list(N.media.VIDEO_OUT)[0] == "mp4"
    assert N.LFMESaveVideoEncrypted.INPUT_TYPES()["optional"]["format"][1]["default"] == "mp4"
    assert N.LFMESavePhotoEncrypted.INPUT_TYPES()["required"]["format"][1]["default"] == "png"


@pytest.mark.parametrize("fmt", ["png", "jpg", "webp"])
def test_photo_formats_and_gif_in(N, fmt):
    x = _frames(1, 40, 56)
    rel = N.LFMESavePhotoEncrypted().save(x, f"ph{fmt}", fmt, 95, "test")["result"][0]
    fn = rel.split("/", 1)[1]
    out = N.LFMELoadEncryptedPhoto().run(fn, "test", source="output")
    d = dict(zip(N.LFMELoadEncryptedPhoto.RETURN_NAMES, out))
    assert tuple(d["image"].shape) == (1, 40, 56, 3) and float((d["image"] - x).abs().mean()) < 0.03
    assert d["width"] == 56 and d["height"] == 40 and d["path"] == ""


def test_path_output_memfd_lifecycle(N):
    """경로 출력: 연결됐을 때만, /proc/<pid>/fd/N(디스크 X), 프롬프트 끝나면 닫힘, 그 노드는 다음에 캐시 안 씀."""
    x = _frames()
    rel = N.LFMESaveVideoEncrypted().save(x, 12.0, "pth", 19, "test", format="mp4")["result"][0]
    fn = rel.split("/", 1)[1]
    plain = N.lfme.unseal((N.ROOT / "output" / rel).read_bytes(), N.load_key("test"))
    slot = list(N.LFMELoadEncryptedVideo.RETURN_NAMES).index("path")
    prompt = {"5": {"class_type": "LFMELoadEncryptedVideo", "inputs": {}}, "9": {"class_type": "X", "inputs": {"video": ["5", slot]}}}
    before = {p for p in N.ROOT.rglob("*")}
    out = N.LFMELoadEncryptedVideo().run(fn, "test", source="output", decoder="ffmpeg", prompt=prompt, unique_id="5")
    path = out[slot]
    assert path.startswith(f"/proc/{os.getpid()}/fd/")
    with open(path, "rb") as f:
        assert f.read() == plain
    assert {p for p in N.ROOT.rglob("*")} == before                          # 디스크에 새 파일 없음
    assert "lfme-path.mp4" in os.readlink(path)
    ch = N.LFMELoadEncryptedVideo.IS_CHANGED(fn, "test", source="output", unique_id="5")
    assert isinstance(ch, float) and math.isnan(ch)                          # 다음 실행에서 다시 돌림
    assert N.vault.close_exposed() == 1
    with pytest.raises(OSError):
        open(path, "rb")
    out = N.LFMELoadEncryptedVideo().run(fn, "test", source="output", decoder="ffmpeg", prompt={"5": {"inputs": {}}}, unique_id="5")
    assert out[slot] == "" and "5" not in N.vault.EXPOSED_NODES
    # 사진도 같은 방식
    prel = N.LFMESavePhotoEncrypted().save(_frames(1), "pp", "png", 95, "test")["result"][0].split("/", 1)[1]
    ps = list(N.LFMELoadEncryptedPhoto.RETURN_NAMES).index("path")
    o = N.LFMELoadEncryptedPhoto().run(prel, "test", source="output", prompt={"2": {"inputs": {"p": ["7", ps]}}}, unique_id="7")
    assert o[ps].startswith("/proc/") and open(o[ps], "rb").read(8) == b"\x89PNG\r\n\x1a\n"
    N.vault.close_exposed()
    N.vault.EXPOSED_NODES.clear()


def test_prompt_hook_closes(N, monkeypatch):
    """PromptServer.send_sync 를 감싸 실행 끝(성공·오류·중단)에 닫는다."""
    import sys, types
    sent = []

    class Inst:
        def send_sync(self, ev, data, sid=None):
            sent.append(ev)
    srv = types.ModuleType("server")
    srv.PromptServer = types.SimpleNamespace(instance=Inst())
    monkeypatch.setitem(sys.modules, "server", srv)
    assert N._install_prompt_hook()
    m = N.MemFile("t"); m.write(b"x")
    N.vault.expose(m, "1")
    srv.PromptServer.instance.send_sync("executing", {})
    assert len(N.vault._EXPOSED) == 1
    srv.PromptServer.instance.send_sync("execution_success", {"prompt_id": "p"})
    assert len(N.vault._EXPOSED) == 0 and sent == ["executing", "execution_success"]
    N.vault.EXPOSED_NODES.clear()


def test_path_output_shm_mode(N, monkeypatch):
    """LFME_PATH_MODE=shm: /dev/shm(램) 0700 폴더의 0600 파일, 확장자 있음, 실행 끝나면 지움."""
    monkeypatch.setattr(N.vault, "PATH_MODE", "shm")
    rel = N.LFMESaveVideoEncrypted().save(_frames(), 12.0, "shm", 19, "test", format="webm")["result"][0].split("/", 1)[1]
    slot = list(N.LFMELoadEncryptedVideo.RETURN_NAMES).index("path")
    out = N.LFMELoadEncryptedVideo().run(rel, "test", source="output", decoder="ffmpeg", prompt={"9": {"inputs": {"v": ["3", slot]}}}, unique_id="3")
    p = out[slot]
    assert p.startswith(N.vault._SHM + "/") and p.endswith(".webm") and (os.stat(p).st_mode & 0o777) == 0o600
    assert (os.stat(N.vault._SHM).st_mode & 0o777) == 0o700
    N.vault.close_exposed()
    assert not os.path.exists(p)
    N.vault.EXPOSED_NODES.clear()
