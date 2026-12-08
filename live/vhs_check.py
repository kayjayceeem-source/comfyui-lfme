#!/usr/bin/env python3
"""VHS(VideoHelperSuite) 와 실제 연결 검사. 합성 미디어·테스트 키만. 결과는 표로.
사용: vhs_check.py --url http://127.0.0.1:8197 --base <base-directory>"""
from __future__ import annotations
import argparse, hashlib, json, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
A = argparse.ArgumentParser(); A.add_argument("--url", default="http://127.0.0.1:8197"); A.add_argument("--base", required=True); A.add_argument("--tag", default="memfd")
a = A.parse_args()
sys.argv = [sys.argv[0], "--url", a.url, "--base", a.base]
import importlib.util
spec = importlib.util.spec_from_file_location("cc", Path(__file__).parent / "compat_check_lib.py")
from compat_check_lib import req, run, multipart, saved, pixhash   # noqa: E402
BASE = Path(a.base)
ROWS = []


def row(node, wiring, ok, note=""):
    ROWS.append((node, wiring, ok, note)); print(("PASS " if ok else "FAIL ") + f"{node} ← {wiring}  {note}", flush=True)


tmp = Path(tempfile.mkdtemp(prefix="lfme-vhs-", dir="/dev/shm"))
vid = tmp / "vclip.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=2", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(vid)], check=True)
png = tmp / "vphoto.png"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "mandelbrot=size=320x240", "-frames:v", "1", str(png)], check=True)
for p in (vid, png):
    (BASE / "input" / p.name).write_bytes(p.read_bytes())
body, h = multipart([(p.name, p.read_bytes()) for p in (vid, png)])
st, _, r = req("POST", "/api/lfme/upload?mode=store", body, h)
ENC = {Path(x["file"]).name.removesuffix(".lfme"): x["file"] for x in r["ok"]}
_, _, oi = req("GET", "/object_info/LFMELoadEncryptedVideo"); VN = oi["LFMELoadEncryptedVideo"]["output_name"]
_, _, oi = req("GET", "/object_info/LFMELoadEncryptedPhoto"); PN = oi["LFMELoadEncryptedPhoto"]["output_name"]
LV = {"class_type": "LFMELoadEncryptedVideo", "inputs": {"file": ENC["vclip.mp4"], "key_id": "default", "frame_load_cap": 0, "skip_first_frames": 0}}
LP = {"class_type": "LFMELoadEncryptedPhoto", "inputs": {"file": ENC["vphoto.png"], "key_id": "default"}}
V = lambda n: ["1", VN.index(n)]
P = lambda n: ["1", PN.index(n)]
plain_v, plain_p = str(BASE / "input" / vid.name), str(BASE / "input" / png.name)
VL = {"force_rate": 0, "custom_width": 0, "custom_height": 0, "frame_load_cap": 0}


def frame_wf(loader_inputs_path, cls, extra, tag, src_node=None):
    w = {"2": {"class_type": cls, "inputs": dict(extra, video=loader_inputs_path)},
         "3": {"class_type": "ImageFromBatch", "inputs": {"image": ["2", 0], "batch_index": 5, "length": 1}},
         "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": f"vhs/{tag}"}}}
    if src_node: w["1"] = src_node
    return w


for cls, extra in (("VHS_LoadVideoPath", dict(VL, skip_first_frames=0, select_every_nth=1)), ("VHS_LoadVideoFFmpegPath", dict(VL, start_time=0))):
    hp = run(frame_wf(plain_v, cls, extra, f"{cls}-plain"), f"{cls} 평문 경로")
    hl = run(frame_wf(V("path"), cls, extra, f"{cls}-lfme", LV), f"{cls} ← LFME path")
    if hl and cls == "VHS_LoadVideoPath":       # 지연 오디오(자식 ffmpeg)까지
        ha = run({"1": LV, "2": {"class_type": cls, "inputs": dict(extra, video=V("path"))},
                  "3": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["2", 0], "audio": ["2", 2], "frame_rate": 24, "loop_count": 0,
                        "filename_prefix": "vhs/lazyaudio", "format": "image/gif", "pingpong": False, "save_output": False}}}, f"{cls} 오디오 ← LFME path")
        row(cls + " (audio 출력)", "LFME video.path", bool(ha), "" if ha else "VHS 가 오디오를 자식 ffmpeg 로 읽음 → 실패. LFME audio 출력을 쓸 것")
    if hp and hl:
        same = pixhash(saved(hp)[0]) == pixhash(saved(hl)[0])
        row(cls, "LFME video.path (/proc/<pid>/fd/N)", same, "평문 경로와 프레임 동일" if same else "프레임 다름")
    else:
        msg = "" if hl else json.dumps(ROWS and "", ensure_ascii=False)
        row(cls, "LFME video.path (/proc/<pid>/fd/N)", False, "자식 ffmpeg 가 /proc/<ComfyUI pid>/fd 를 못 엶(PR_SET_DUMPABLE=0)")

h = run({"1": LV, "2": {"class_type": "VHS_LoadAudio", "inputs": {"audio_file": V("path"), "seek_seconds": 0}},
         "3": {"class_type": "PreviewAny", "inputs": {"source": ["2", 1]}}} if False else
        {"1": LV, "2": {"class_type": "VHS_LoadAudio", "inputs": {"audio_file": V("path"), "seek_seconds": 0}},
         "3": {"class_type": "VHS_VideoCombine", "inputs": {"images": V("images"), "audio": ["2", 0], "frame_rate": 24, "loop_count": 0,
               "filename_prefix": "vhs/audio-from-path", "format": "image/gif", "pingpong": False, "save_output": False}}}, "VHS_LoadAudio ← LFME path")
row("VHS_LoadAudio", "LFME video.path", bool(h), "" if h else "자식 ffmpeg 가 /proc/<ComfyUI pid>/fd 를 못 엶(PR_SET_DUMPABLE=0) → LFME audio 출력을 쓸 것")

hp = run({"2": {"class_type": "VHS_LoadImagePath", "inputs": {"image": plain_p, "custom_width": 0, "custom_height": 0}},
          "4": {"class_type": "SaveImage", "inputs": {"images": ["2", 0], "filename_prefix": "vhs/img-plain"}}}, "VHS_LoadImagePath 평문")
hl = run({"1": LP, "2": {"class_type": "VHS_LoadImagePath", "inputs": {"image": P("path"), "custom_width": 0, "custom_height": 0}},
          "4": {"class_type": "SaveImage", "inputs": {"images": ["2", 0], "filename_prefix": "vhs/img-lfme"}}}, "VHS_LoadImagePath ← LFME path")
row("VHS_LoadImagePath", "LFME photo.path", bool(hp and hl and pixhash(saved(hp)[0]) == pixhash(saved(hl)[0])),
    "평문 경로와 픽셀 동일" if hl else "자식 ffmpeg 가 /proc/<ComfyUI pid>/fd 를 못 엶(PR_SET_DUMPABLE=0)")

for fmt in ("image/gif", "image/webp", "video/h264-mp4"):
    ins = {"images": V("images"), "audio": V("audio"), "frame_rate": V("fps"), "loop_count": 0, "filename_prefix": "vhs/combine",
           "format": fmt, "pingpong": False, "save_output": True}
    if fmt.startswith("video/"):
        ins.update(pix_fmt="yuv420p", crf=19, save_metadata=False, trim_to_audio=False)
    h = run({"1": LV, "2": {"class_type": "VHS_VideoCombine", "inputs": ins}}, f"VHS_VideoCombine {fmt}")
    row("VHS_VideoCombine", f"LFME images+audio+fps ({fmt})", bool(h), "됨 — 단 output/ 에 평문 파일을 씀" if h else "")

h = run({"1": LV, "2": {"class_type": "VHS_VideoInfo", "inputs": {"video_info": V("video_info")}},
         "3": {"class_type": "VHS_VideoCombine", "inputs": {"images": V("images"), "frame_rate": ["2", 0], "loop_count": 0,
               "filename_prefix": "vhs/info", "format": "image/gif", "pingpong": False, "save_output": False}}}, "VHS_VideoInfo ← LFME video_info")
row("VHS_VideoInfo", "LFME video_info (VHS_VIDEOINFO)", bool(h), "source_fps 를 Combine frame_rate 로" if h else "")

h = run({"1": LV, "2": {"class_type": "VHS_SplitImages", "inputs": {"images": V("images"), "split_index": 10}},
         "3": {"class_type": "PreviewImage", "inputs": {"images": ["2", 0]}}}, "VHS_SplitImages ← LFME images")
row("VHS_SplitImages(IMAGE 처리 계열)", "LFME images", bool(h), "메모리에서만")

out = Path(__file__).parent / f"vhs-result-{a.tag}.md"
lines = ["| VHS 노드 | 연결 | 결과 | 비고 |", "|---|---|---|---|"] + [f"| {n} | {w} | {'됨' if ok else '안 됨'} | {note} |" for n, w, ok, note in ROWS]
out.write_text("\n".join(lines) + "\n")
print("\n".join(lines))
for f in tmp.iterdir(): f.unlink()
tmp.rmdir()
