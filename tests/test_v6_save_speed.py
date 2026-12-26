"""Save video (encrypted) 속도 개선: 프레임 변환 결과가 예전 식과 똑같고, mp4/mov 는 libx264 veryfast, 저장 결과는 다시 읽을 수 있다."""
from __future__ import annotations
import sys
import pytest

torch = pytest.importorskip("torch")


def _nodes():
    return sys.modules["lfmepkg.nodes"]


def test_frame_bytes_match_previous_formula():
    import numpy as np
    torch.manual_seed(1)
    imgs = torch.rand(5, 6, 7, 4) * 1.4 - 0.2          # 범위 밖 값도 섞음
    imgs[0, 0, 0] = torch.tensor([float("nan"), 0.0, 1.0, 0.5])
    old = (imgs[:, :, :, :3].clamp(0, 1) * 255.0).round().to(torch.uint8).cpu().numpy()
    new = imgs[:, :, :, :3].clamp(0, 1).mul_(255.0).round_().to(torch.uint8).cpu().numpy()
    assert np.array_equal(old, new)
    assert memoryview(np.ascontiguousarray(new)).cast("B").tobytes() == np.ascontiguousarray(old).tobytes()


def test_mp4_mov_use_veryfast_and_h265_unchanged():
    media = sys.modules["lfmepkg.media"]
    for fmt in ("mp4", "mov"):
        v = media.VIDEO_OUT[fmt]["v"]
        assert v[v.index("-preset") + 1] == "veryfast"
    v = media.VIDEO_OUT["mp4-h265"]["v"]
    assert v[v.index("-preset") + 1] == "medium"


def test_save_video_output_roundtrip(N):
    torch.manual_seed(2)
    imgs = torch.rand(12, 48, 64, 3)
    res = N.LFMESaveVideoEncrypted().save(images=imgs, fps=12.0, filename_prefix="spd", key_id="test")
    rel = res["result"][0]
    assert rel.endswith(".mp4.lfme")
    name = rel.split("/", 1)[1] if rel.startswith("encrypted/") else rel
    back, _audio, fps, count = N.LFMELoadEncryptedVideo().load(name, "test", source="output")
    assert count == 12 and abs(float(fps) - 12.0) < 1e-3
    assert tuple(back.shape[1:3]) == (48, 64)
