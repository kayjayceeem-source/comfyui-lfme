"""Load Encrypted Video start_time/duration 과 코어 Trim Video(Video Slice) 연결. 코어 Trim 은 as_trimmed 참조만 → temp 평문 0."""
from __future__ import annotations
import os
from pathlib import Path
import pytest
import torch


def _plain_files(root: Path):
    bad = []
    for d in ("input", "output", "temp"):
        base = root / d
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if not p.is_file() or p.name == "plain.lfme" or "lfme-manifests" in p.parts:
                continue
            head = p.read_bytes()[:8]
            if head[:4] != b"LFME":
                bad.append(str(p))
    return bad


def test_load_start_time_duration(N):
    full, audio, fps, n = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test")
    cut, a2, f2, n2 = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test", start_time=0.5, duration=0.5)
    assert n2 == 12
    assert float((cut[0] - full[12]).abs().max()) < 2e-2  # decode window, slight off-by due to 0.5-frame
    assert abs(a2["waveform"].shape[-1] / a2["sample_rate"] - 0.5) < 0.08
    # also via run() kwargs
    node = N.LFMELoadEncryptedVideo()
    it = node.INPUT_TYPES()
    typ = it["required"]
    # 옛 워크플로 호환: start_time/duration 은 선택 입력이고 위젯 순서 맨 끝(옛 widgets_values 와 어긋나지 않음)
    assert "start_time" not in typ and "duration" not in typ
    opt = list(it["optional"])
    assert opt[-2:] == ["start_time", "duration"]
    assert list(typ) == ["file", "key_id", "frame_load_cap", "skip_first_frames"]
    assert opt[:3] == ["source", "owner", "asset"]
    assert not _plain_files(N.ROOT)


def test_core_trim_video_then_lfme_nodes_no_plaintext(N):
    """Load(VIDEO) → 코어 Trim Video(Video Slice) → Create Video(LFMEv2) → Preview/Save(LFMEv2). 평문 파일 0."""
    if not N.HAS_VIDEO:
        pytest.skip("코어 VIDEO 없음")
    r = N._load_video_full("input", "video.mp4.lfme", "test", decode_frames=False)
    v = r["video"]
    try:
        from comfy_extras.nodes_video import VideoSlice
        trimmed = VideoSlice.execute(v, 0.5, 0.5, False)[0]
    except ImportError:
        trimmed = v.as_trimmed(0.5, 0.5, strict_duration=False)
    assert trimmed is not None and type(trimmed).__name__ == "VideoFromFile"
    comps = trimmed.get_components()
    assert 11 <= int(comps.images.shape[0]) <= 13
    cr = N.LFMECreateVideo().run(comps.images, float(comps.frame_rate), audio=comps.audio, key_id="test")
    video = cr["result"][0]
    N.LFMEPreviewVideo().run(video=video, key_id="test")
    N.LFMEPreviewImage().run(images=comps.images[:1], key_id="test")
    N.LFMESaveVideoEncrypted().save(None, float(comps.frame_rate), "trimmed", 19, "test", video=video)
    # Save 에 자른 VIDEO 를 바로 꽂아도 됨(코어 창 기준)
    N.LFMESaveVideoEncrypted().save(None, 24.0, "trimmed2", 19, "test", video=trimmed)
    assert not _plain_files(N.ROOT), _plain_files(N.ROOT)
    temps = list((N.ROOT / "temp").rglob("*.lfme"))
    assert temps and all(q.read_bytes()[:4] == b"LFME" for q in temps)


def test_create_then_preview_encodes_once(N):
    """Create Video 가 만든 암호화 미리보기를 Preview Video 가 재사용(인코딩 1회). 파일은 암호문뿐."""
    if not N.HAS_VIDEO:
        pytest.skip("코어 VIDEO 없음")
    imgs, audio, fps, n = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test", frame_load_cap=6)
    before = set((N.ROOT / "temp").rglob("*.lfme"))
    cr = N.LFMECreateVideo().run(imgs, float(fps), audio=audio, key_id="test")
    video = cr["result"][0]
    pv = N.LFMEPreviewVideo().run(video=video, key_id="test")
    new = set((N.ROOT / "temp").rglob("*.lfme")) - before
    assert len(new) == 1
    assert pv["ui"]["lfme"][0]["file"] == cr["ui"]["lfme"][0]["file"]
    # 파일이 사라지면(프롬프트 뒤 정리) 다시 만든다
    for q in new:
        q.unlink()
    pv2 = N.LFMEPreviewVideo().run(video=video, key_id="test")
    assert list((N.ROOT / "temp").rglob(pv2["ui"]["lfme"][0]["file"].split("/")[-1]))
    assert not _plain_files(N.ROOT)


def _prompt(uid, **slots):
    """uid 노드의 출력 슬롯 이름을 다른 노드에 연결한 가짜 PROMPT."""
    import sys
    names = [n for _, n in sys.modules["lfmepkg.nodes"]._V_OUT]
    p = {str(uid): {"class_type": "LFMELoadEncryptedVideo", "inputs": {}}}
    for i, (name, _) in enumerate(slots.items()):
        p[f"c{i}"] = {"class_type": "Sink", "inputs": {"x": [str(uid), names.index(name)]}}
    return p


def test_decode_frames_widget_auto_and_legacy_bool(N):
    typ = N.LFMELoadEncryptedVideo.INPUT_TYPES()
    if not N.HAS_VIDEO:
        pytest.skip("코어 VIDEO 없음")
    df = typ["optional"]["decode_frames"]
    assert df[0] == ["auto", "on", "off"] and df[1]["default"] == "auto"
    assert N.LFMELoadEncryptedVideo.VALIDATE_INPUTS("video.mp4.lfme") is True
    for v in ("auto", "on", "off", True, False, "true", "false", "TRUE", "FALSE", 1, 0):
        assert N.LFMELoadEncryptedVideo.VALIDATE_INPUTS("video.mp4.lfme", decode_frames=v) is True
    assert "auto" in str(N.LFMELoadEncryptedVideo.VALIDATE_INPUTS("video.mp4.lfme", decode_frames="nope"))


def test_decode_frames_auto_follows_graph_and_legacy(N):
    if not N.HAS_VIDEO:
        pytest.skip("코어 VIDEO 없음")
    names = [n for _, n in N._V_OUT]
    # 프롬프트 없음 → 안전하게 디코딩
    out = N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", decode_frames="auto")
    got = dict(zip(names, out))
    assert int(got["frame_count"]) > 1 and int(got["images"].shape[0]) > 1
    # 예전 true/false
    on = dict(zip(names, N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", decode_frames=True)))
    off = dict(zip(names, N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", decode_frames=False)))
    assert int(on["frame_count"]) > 1 and int(off["frame_count"]) == 0
    # auto + VIDEO 만 연결 → 프레임 디코딩 안 함(더미 IMAGE)
    p = _prompt("L", video=True)
    video_only = dict(zip(names, N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", decode_frames="auto", prompt=p, unique_id="L")))
    assert int(video_only["frame_count"]) == 0 and tuple(video_only["images"].shape[1:]) == (1, 1, 3)
    assert video_only["video"] is not None and hasattr(video_only["video"], "as_trimmed")
    trim = video_only["video"].as_trimmed(0.0, 0.5, strict_duration=False)
    assert trim is not None and int(trim.get_components().images.shape[0]) >= 1
    # auto + IMAGE 연결 → 디코딩
    p = _prompt("L", images=True)
    img = dict(zip(names, N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", decode_frames="auto", prompt=p, unique_id="L")))
    assert int(img["frame_count"]) > 1
    # IMAGE 만 연결이면 VIDEO 는 지연 생성(_LazyVideo), 나중에 get_components 가능
    assert type(img["video"]).__name__ == "_LazyVideo"
    c = img["video"].get_components()
    assert int(c.images.shape[0]) == int(img["images"].shape[0])
    # auto + MASK 연결도 디코딩
    p = _prompt("L", mask=True)
    m = dict(zip(names, N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", decode_frames="auto", prompt=p, unique_id="L")))
    assert int(m["frame_count"]) > 1
    # on 은 VIDEO 만 연결되어도 디코딩, off 는 IMAGE 가 연결되어도 건너뜀
    p = _prompt("L", video=True)
    forced = dict(zip(names, N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", decode_frames="on", prompt=p, unique_id="L")))
    assert int(forced["frame_count"]) > 1
    p = _prompt("L", images=True)
    forced_off = dict(zip(names, N.LFMELoadEncryptedVideo().run("video.mp4.lfme", "test", decode_frames="off", prompt=p, unique_id="L")))
    assert int(forced_off["frame_count"]) == 0
    assert not _plain_files(N.ROOT)
