"""노드 Save 결과를 LF 원본 코드(core/mediacrypt)가 푸는지 + ffprobe 로 프레임·오디오 확인. 박스 전용(LF 소스 필요)."""
import json, os, subprocess, sys, tempfile
from pathlib import Path
import pytest
pytest.importorskip("core.mediacrypt")
from conftest import FIX


def test_lf_decrypts_node_save(N, tmp_path, monkeypatch):
    from core import sqldb, mediacrypt
    monkeypatch.setattr(sqldb, "_KEY", (FIX / "test.key").read_text().strip())
    mediacrypt._FK.clear()
    imgs, audio, fps, n = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test")
    rel = N.LFMESaveVideoEncrypted().save(imgs, fps, "lfchk", 19, "test", audio=audio)["result"][0]
    pt = mediacrypt.unseal((N.ROOT / "output" / rel).read_bytes(), "comfyui", "media")
    p = tmp_path / "o.mp4"; p.write_bytes(pt)
    j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(p)], capture_output=True).stdout)
    v = [s for s in j["streams"] if s["codec_type"] == "video"][0]
    a = [s for s in j["streams"] if s["codec_type"] == "audio"][0]
    assert int(v["nb_read_frames"]) == 48 and v["avg_frame_rate"] == "24/1"
    assert abs(float(a["duration"]) - 2.0) < 0.06
