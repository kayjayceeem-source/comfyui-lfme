#!/usr/bin/env python3
"""LFME Load/Save 속도·메모리 벤치마크. 합성 미디어·테스트 키만. 각 측정은 새 프로세스(최대 RSS 분리).

비교 기준(평문):
  영상 IMAGE  : 코어 LoadVideo → Get Video Components  = VideoFromFile(path).get_components()
  영상 VIDEO  : 코어 LoadVideo(VIDEO) → 다음 노드가 get_components()
  영상 ffmpeg : 같은 ffmpeg 경로(nodes.decode_video)를 평문 fd 로
  사진        : 코어 LoadImage = VideoFromFile(path).get_components()
  저장        : 코어 SaveVideo(save_to 스트림 복사) / CreateVideo+SaveVideo / SaveImage(PNG compress 4)
  워크플로    : Load → 코어 Trim Video(start+duration) → Create Video → preview → save (코어 평문 temp vs LFME 암호 temp)
               및 디코딩 단계 start_time/duration 자르기 경로
사용: bench_lfme.py --comfy /path/to/ComfyUI --pkg /path/to/comfyui-lfme --key fixtures/test.key [--work DIR] [--reps 3] [--quick]
"""
from __future__ import annotations
import argparse, json, os, resource, shutil, statistics, subprocess, sys, tempfile, time
from pathlib import Path

A = argparse.ArgumentParser()
A.add_argument("--comfy", required=True)
A.add_argument("--pkg", required=True)
A.add_argument("--key", required=True)
A.add_argument("--work", default=None)
A.add_argument("--reps", type=int, default=3)
A.add_argument("--quick", action="store_true", help="짧은 합성 영상(빠른 확인용)")
A.add_argument("--worker", nargs=2, metavar=("CASE", "OP"))
A.add_argument("--out", default=None)
A.add_argument("--only", default=None, help="쉼표로 나눈 항목 이름 일부만 다시 잼")
args = A.parse_args()
WORK = Path(args.work or tempfile.mkdtemp(prefix="lfme-bench-", dir="/dev/shm" if Path("/dev/shm").exists() else None))

if args.quick:
    VIDEOS = {"1080p-2s": ("1920x1080", 2, 0), "720p-4s": ("1280x720", 4, 0)}
else:
    # IMAGE 출력은 float32 라 720p 30s(720프레임)=8GB. 공유 박스라 IMAGE 측정은 240프레임 cap, VIDEO·복호화는 전체.
    VIDEOS = {"1080p-10s": ("1920x1080", 10, 0), "720p-30s": ("1280x720", 30, 240)}
FPS = 24
PHOTOS = {"photo-4000x3000.png": "png", "photo-4000x3000.jpg": "jpg"}


def sh(*c):
    subprocess.run(c, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------- worker ----------
def worker(case, op):
    sys.argv = [sys.argv[0]]
    sys.path.insert(0, args.comfy)
    os.environ["CREDENTIALS_DIRECTORY"] = str(WORK / "cred")
    import importlib.util, io, torch, numpy as np
    import folder_paths
    folder_paths.set_input_directory(str(WORK / "input"))
    folder_paths.set_output_directory(str(WORK / "output"))
    folder_paths.set_temp_directory(str(WORK / "temp"))
    spec = importlib.util.spec_from_file_location("lfmepkg", Path(args.pkg) / "__init__.py", submodule_search_locations=[args.pkg])
    mod = importlib.util.module_from_spec(spec); sys.modules["lfmepkg"] = mod; spec.loader.exec_module(mod)
    N = sys.modules["lfmepkg.nodes"]
    from comfy_api.input_impl import VideoFromFile, VideoFromComponents
    from comfy_api.util import VideoContainer, VideoComponents
    from fractions import Fraction
    plain = WORK / "plain" / case
    ext = case.rsplit(".", 1)[-1]
    is_vid = ext in N.media.VIDEO_EXT or case.startswith("fmt-")
    enc_rel = ("video/" if ext in N.media.VIDEO_EXT else "image/") + case + ".lfme"
    fmt = case[4:].rsplit(".", 1)[0] if case.startswith("fmt-") else None
    cap = 0
    for k, v in VIDEOS.items():
        if case == k + ".mp4":
            cap = v[2]
    prep = None
    if op.startswith("save_frames"):
        c = VideoFromFile(str(plain), duration=(120 / FPS)).get_components()
        prep = (c.images, dict(c.audio) if c.audio is not None else None)
    if op.startswith("fmt_save") or op == "mkfmt":
        src = WORK / "plain" / (list(VIDEOS)[1] + ".mp4")
        c = VideoFromFile(str(src), duration=(48 / FPS)).get_components()
        prep = (c.images, dict(c.audio) if c.audio is not None else None)
    if op == "mkfmt":
        key = N.load_key("default")
        for f, sp in N.media.VIDEO_OUT.items():
            name = f"fmt-{f}.{sp['ext']}"
            m = N.encode_frames(prep[0], FPS, f, 19, prep[1])
            data = m.read_all(); m.close()
            (WORK / "plain" / name).write_bytes(data)
            sub = "video" if sp["ext"] in N.media.VIDEO_EXT else "image"
            q = WORK / "input" / "encrypted" / sub / (name + ".lfme"); q.write_bytes(N.lfme.seal(data, key)); q.chmod(0o600)
        print(json.dumps({"t": [0.0], "base_mb": 0, "peak_mb": 0})); return
    if op.startswith("save_img"):
        prep = VideoFromFile(str(plain)).get_components().images
    cut_s, cut_d = (0.25, 0.5) if args.quick else (1.0, 2.0)
    out_n = [0]

    def outp(ext):
        out_n[0] += 1
        return WORK / "output" / f"plain_{os.getpid()}_{out_n[0]}.{ext}"

    def run():
        if op == "decrypt":
            fd = N.vault.open_enc_file("input", enc_rel)
            b = io.BytesIO(); N.lfme.unseal_file_to(fd, b, N.load_key("default")); os.close(fd); return b.tell()
        if op == "core_img":
            v = VideoFromFile(str(plain), duration=(cap / FPS) if cap else 0)
            r = v.get_components(); return r.images.shape[0]
        if op == "lfme_img":
            r = N._load_video_any("input", enc_rel, "default", cap, 0, True) if is_vid else N._load_photo_file("input", enc_rel, "default")
            return r[0].shape[0]
        if op == "pil_plain":
            with open(plain, "rb") as fh:
                return N.decode_photo(fh)[0].shape[0]
        if op == "fmt_save_plain":
            m = N.encode_frames(prep[0], FPS, fmt, 19, prep[1]); p = outp(N.media.VIDEO_OUT[fmt]["ext"])
            with m.reader() as src, open(p, "wb") as fo:
                shutil.copyfileobj(src, fo); fo.flush(); os.fsync(fo.fileno())
            m.close(); return p.stat().st_size
        if op == "fmt_save_lfme":
            return N.LFMESaveVideoEncrypted().save(prep[0], float(FPS), "bfmt", 19, "default", audio=prep[1], format=fmt)["result"][0]
        if op == "core_vid":
            v = VideoFromFile(str(plain))
            return (v.as_trimmed(0, cap / FPS) if cap else v).get_components().images.shape[0]
        if op == "lfme_vid":
            v = N._load_video_any("input", enc_rel, "default", 0, 0, False)[4]
            return (v.as_trimmed(0, cap / FPS) if cap else v).get_components().images.shape[0]
        if op == "ff_plain":
            fd = os.open(plain, os.O_RDONLY)
            try:
                return N.decode_video(N._Src(fd), cap)[3]
            finally:
                os.close(fd)
        if op == "lfme_ff":
            return N._load_video_any("input", enc_rel, "default", cap, 0, True, decoder="ffmpeg")[3]
        if op == "save_vid_core":
            p = outp("mp4"); VideoFromFile(str(plain)).save_to(str(p), format=VideoContainer.MP4); return p.stat().st_size
        if op == "save_vid_lfme":
            r = N.LFMESaveVideoEncrypted().save(None, float(FPS), "bv", 19, "default", video=VideoFromFile(str(plain))); return r["result"][0]
        if op == "save_frames_core":
            p = outp("mp4")
            VideoFromComponents(VideoComponents(images=prep[0], audio=prep[1], frame_rate=Fraction(FPS))).save_to(str(p), format=VideoContainer.MP4)
            return p.stat().st_size
        if op == "save_frames_lfme":
            return N.LFMESaveVideoEncrypted().save(prep[0], float(FPS), "bf", 19, "default", audio=prep[1])["result"][0]
        if op == "save_img_core":
            from PIL import Image
            p = outp("png")
            Image.fromarray(np.clip(255.0 * prep[0].cpu().numpy(), 0, 255).astype(np.uint8)).save(p, compress_level=4)
            return p.stat().st_size
        if op == "save_img_lfme":
            return N.LFMESavePhotoEncrypted().save(prep, "bp", "png", 95, "default")["result"][0]
        if op in ("wf_core", "wf_core_decodecut"):
            if op == "wf_core_decodecut":
                v = VideoFromFile(str(plain), start_time=cut_s, duration=cut_d)
            else:
                v = VideoFromFile(str(plain)).as_trimmed(cut_s, cut_d, strict_duration=False)
                if v is None:
                    v = VideoFromFile(str(plain), start_time=cut_s, duration=cut_d)
            c = v.get_components()
            video = VideoFromComponents(VideoComponents(images=c.images, audio=c.audio, frame_rate=c.frame_rate or Fraction(FPS)))
            prev = WORK / "temp" / f"wf_{os.getpid()}.mp4"
            video.save_to(str(prev), format=VideoContainer.MP4)
            dest = outp("mp4")
            video.save_to(str(dest), format=VideoContainer.MP4)
            return dest.stat().st_size
        if op in ("wf_lfme", "wf_lfme_imgs", "wf_lfme_decodecut"):
            if op == "wf_lfme_decodecut":
                r = N._load_video_full("input", enc_rel, "default", start_time=cut_s, duration=cut_d)
                images, audio, fps = r["images"], r["audio"], r["fps"]
            else:
                # 기본값 auto: hidden PROMPT 로 연결을 흉내 낸다. wf_lfme=IMAGE 비연결(VIDEO 만), wf_lfme_imgs=IMAGE 연결
                names = [n for _, n in N._V_OUT]
                uid = "L"
                prompt = {uid: {"class_type": "LFMELoadEncryptedVideo", "inputs": {}}}
                if "video" in names:
                    prompt["T"] = {"class_type": "Video Slice", "inputs": {"video": [uid, names.index("video")]}}
                if op == "wf_lfme_imgs":
                    prompt["I"] = {"class_type": "Preview", "inputs": {"images": [uid, names.index("images")]}}
                _t0 = time.perf_counter(); _lap = []
                out = N.LFMELoadEncryptedVideo().run(enc_rel, "default", decode_frames="auto", prompt=prompt, unique_id=uid)
                got = dict(zip(names, out))
                _lap.append(("load", time.perf_counter() - _t0)); _t0 = time.perf_counter()
                tv = got["video"].as_trimmed(cut_s, cut_d, strict_duration=False)      # 코어 Trim Video(Video Slice) 와 같은 호출
                c = tv.get_components()
                images, audio, fps = c.images, c.audio, c.frame_rate
                _lap.append(("trim", time.perf_counter() - _t0))
            _t0 = time.perf_counter(); _lap = _lap if op != "wf_lfme_decodecut" else []
            cr = N.LFMECreateVideo().run(images, float(fps), audio=audio, key_id="default")
            video = cr["result"][0]; _lap.append(("create", time.perf_counter() - _t0)); _t0 = time.perf_counter()
            N.LFMEPreviewVideo().run(video=video, key_id="default"); _lap.append(("preview", time.perf_counter() - _t0)); _t0 = time.perf_counter()
            rr = N.LFMESaveVideoEncrypted().save(None, float(fps), "bwf", 19, "default", video=video)["result"][0]
            _lap.append(("save", time.perf_counter() - _t0))
            if os.environ.get("LFME_BENCH_STAGES"):
                open(os.environ["LFME_BENCH_STAGES"], "a").write(f"STAGES {op} {({k: round(v, 3) for k, v in _lap})}\n")
            return rr
        raise SystemExit("op?")

    base = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    ts = []
    for _ in range(args.reps):
        t = time.perf_counter(); run(); ts.append(time.perf_counter() - t)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(json.dumps({"t": ts, "base_mb": base / 1024, "peak_mb": peak / 1024}))


if args.worker:
    worker(*args.worker)
    sys.exit(0)


# ---------- main ----------
def prepare():
    for d in ("plain", "input/encrypted/video", "input/encrypted/image", "output", "temp", "cred"):
        (WORK / d).mkdir(parents=True, exist_ok=True)
    (WORK / "cred").chmod(0o700)
    (WORK / "cred" / "lfme.key").write_bytes(Path(args.key).read_bytes())
    sys.path.insert(0, args.pkg)
    import lfme
    key = lfme.Key(lfme.parse_master(Path(args.key).read_bytes()))
    for name, (size, dur, _) in VIDEOS.items():
        p = WORK / "plain" / (name + ".mp4")
        if not p.exists():
            sh("ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={FPS}:duration={dur}", "-f", "lavfi", "-i",
               f"sine=frequency=330:duration={dur}", "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-shortest", str(p))
    for name, fmt in PHOTOS.items():
        p = WORK / "plain" / name
        if not p.exists():
            sh("ffmpeg", "-y", "-f", "lavfi", "-i", "mandelbrot=size=4000x3000", "-frames:v", "1", *(["-q:v", "3"] if fmt == "jpg" else []), str(p))
    for p in (WORK / "plain").iterdir():
        sub = "video" if p.suffix == ".mp4" else "image"
        q = WORK / "input" / "encrypted" / sub / (p.name + ".lfme")
        if not q.exists():
            q.write_bytes(lfme.seal(p.read_bytes(), key)); q.chmod(0o600)


def measure(case, op):
    r = subprocess.run([sys.executable, __file__, "--comfy", args.comfy, "--pkg", args.pkg, "--key", args.key, "--work", str(WORK),
                        "--reps", str(args.reps), *(["--quick"] if args.quick else []), "--worker", case, op], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{case}/{op}: {r.stderr[-800:]}")
    d = json.loads(r.stdout.strip().splitlines()[-1])
    d["med"] = statistics.median(d["t"])
    return d


prepare()
rows = []


def pair(label, case, base_op, lf_op, n_files=1):
    if args.only and not any(o in label for o in args.only.split(",")):
        return
    b, l = measure(case, base_op), measure(case, lf_op)
    extra = l["med"] - b["med"]
    rows.append({"항목": label, "평문(s)": b["med"], "LFME(s)": l["med"], "추가(s)": extra,
                 "추가(%)": 100 * extra / b["med"] if b["med"] else 0, "평문 최대RSS(MB)": b["peak_mb"],
                 "LFME 최대RSS(MB)": l["peak_mb"], "목표": "OK" if (extra <= 0.2 * n_files or extra <= 0.05 * b["med"]) else "초과"})
    print(json.dumps(rows[-1], ensure_ascii=False), flush=True)


for name, (_, _, cap) in VIDEOS.items():
    c = name + ".mp4"
    capnote = f", IMAGE {cap}프레임" if cap else ""
    sz = (WORK / "plain" / c).stat().st_size / 2**20
    if args.only:
        pair(f"{name} IMAGE: LoadVideo→GetVideoComponents vs LFME(auto){capnote}", c, "core_img", "lfme_img")
        pair(f"{name} ffmpeg 경로(VHS 식): 평문 fd vs LFME(decoder=ffmpeg){capnote}", c, "ff_plain", "lfme_ff")
        continue
    d = measure(c, "decrypt")
    rows.append({"항목": f"{name} 복호화만 ({sz:.1f} MB)", "평문(s)": 0.0, "LFME(s)": d["med"], "추가(s)": d["med"], "추가(%)": float("nan"),
                 "평문 최대RSS(MB)": d["base_mb"], "LFME 최대RSS(MB)": d["peak_mb"], "목표": "OK" if d["med"] <= 0.2 else "초과"})
    print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    pair(f"{name} IMAGE: LoadVideo→GetVideoComponents vs LFME(auto){capnote}", c, "core_img", "lfme_img")
    pair(f"{name} VIDEO: LoadVideo vs LFME VIDEO → GetVideoComponents{capnote}", c, "core_vid", "lfme_vid")
    pair(f"{name} ffmpeg 경로(VHS 식): 평문 fd vs LFME(decoder=ffmpeg){capnote}", c, "ff_plain", "lfme_ff")
for name in PHOTOS:
    pair(f"{name} IMAGE: LoadImage vs LFME Photo", name, "core_img", "lfme_img")
first = list(VIDEOS)[0] + ".mp4"
pair(f"{first} 저장 VIDEO(스트림 복사): SaveVideo vs Save Video Encrypted", first, "save_vid_core", "save_vid_lfme")
pair(f"{first} 저장 IMAGE 120프레임: CreateVideo+SaveVideo vs Save Video Encrypted(images)", first, "save_frames_core", "save_frames_lfme")
pair("photo-4000x3000 저장: SaveImage(PNG) vs Save Photo Encrypted(PNG)", "photo-4000x3000.png", "save_img_core", "save_img_lfme")
pair(f"{first} 저장 IMAGE 120프레임: 같은 ffmpeg 인코딩 평문 파일 vs 암호화(순수 암호화 비용)", "fmt-mp4.mp4", "fmt_save_plain", "fmt_save_lfme")
_cut = "0.25+0.5s" if args.quick else "1+2s"
pair(f"{first} 워크플로(load[auto, IMAGE 비연결]→코어 Trim Video {_cut}→Create Video→preview→save): 코어 vs LFME", first, "wf_core", "wf_lfme")
pair(f"{first} 워크플로(load[auto, IMAGE 연결]→코어 Trim Video {_cut}→Create Video→preview→save): 코어 vs LFME", first, "wf_core", "wf_lfme_imgs")
pair(f"{first} 워크플로(디코딩 단계 cut {_cut}→Create Video→preview→save): 코어 vs LFME", first, "wf_core_decodecut", "wf_lfme_decodecut")
if not args.only:
    measure(list(VIDEOS)[1] + ".mp4", "mkfmt")
SZ = list(VIDEOS)[1].split("-")[0]
import importlib.util as _iu
_sp = _iu.spec_from_file_location("lfme_media", Path(args.pkg) / "media.py"); _md = _iu.module_from_spec(_sp); _sp.loader.exec_module(_md)
for f, sp in _md.VIDEO_OUT.items():
    c = f"fmt-{f}.{sp['ext']}"
    pair(f"포맷 {f}: 저장 48프레임 {SZ} (평문 같은 인코딩 vs 암호화)", c, "fmt_save_plain", "fmt_save_lfme")
    base = "pil_plain" if sp["ext"] in _md.ANIM_EXT else "core_img"
    pair(f"포맷 {f}: 불러오기 ({'PIL' if base == 'pil_plain' else 'LoadVideo→GetVideoComponents'} 평문 vs LFME)", c, base, "lfme_img")


def fmt(v):
    return f"{v:.3f}" if isinstance(v, float) and v == v else ("—" if isinstance(v, float) else str(v))


if not rows:
    sys.exit(0)
hdr = list(rows[0])
md = ["| " + " | ".join(hdr) + " |", "|" + "---|" * len(hdr)]
for r in rows:
    md.append("| " + " | ".join(fmt(r[h]) if not h.endswith("(%)") else (f"{r[h]:+.1f}%" if r[h] == r[h] else "—") for h in hdr) + " |")
txt = "\n".join(md)
print("\n" + txt)
if args.out:
    Path(args.out).write_text(f"# LFME 벤치마크 ({time.strftime('%Y-%m-%d %H:%M %Z')}, {os.cpu_count()} CPU, reps={args.reps}, 중앙값)\n\n{txt}\n")
