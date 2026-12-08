#!/usr/bin/env python3
"""실제 ComfyUI(별도 포트)에서 코어 노드 호환 검사. 합성 미디어·테스트 키만.

평문 로드(LoadVideo/LoadImage) 워크플로와, 로더만 LFME 로 바꾼 같은 워크플로를 돌려
결과를 프레임 해시(ffmpeg framemd5)/픽셀 해시로 비교한다. 라우트(목록·보기·업로드·zip·삭제·출처 검사)도 확인.
사용: compat_check.py --url http://127.0.0.1:8197 --base <ComfyUI base-directory> [--examples DIR]
"""
from __future__ import annotations
import argparse, copy, hashlib, io, json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error, uuid, zipfile
from pathlib import Path

A = argparse.ArgumentParser()
A.add_argument("--url", default="http://127.0.0.1:8197")
A.add_argument("--base", required=True)
A.add_argument("--examples", default=None)
args = A.parse_args()
URL, BASE = args.url.rstrip("/"), Path(args.base)
RESULTS = []


COOKIE = None


def _login():
    """보관함 비밀번호 세션(HttpOnly 쿠키). 시험용 비밀번호는 환경변수 LFME_TEST_PASSWORD 로만 받는다(출력 안 함)."""
    global COOKIE
    pw = os.environ.get("LFME_TEST_PASSWORD")
    if not pw:
        return
    r = urllib.request.Request(URL + "/lfme/login", data=json.dumps({"password": pw}).encode(), method="POST",
                               headers={"X-LFME": "1", "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=30) as resp:
        COOKIE = (resp.headers.get("Set-Cookie") or "").split(";")[0] or None


def req(method, path, data=None, headers=None, raw=False):
    h = {"X-LFME": "1"} | ({"Cookie": COOKIE} if COOKIE else {}) | (headers or {})
    if isinstance(data, (dict, list)):
        data = json.dumps(data).encode(); h.setdefault("Content-Type", "application/json")
    r = urllib.request.Request(URL + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=600) as resp:
            b = resp.read()
            return resp.status, dict(resp.headers), (b if raw else (json.loads(b) if b[:1] in (b"{", b"[") else b))
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


_login()


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""), flush=True)


def multipart(files):
    b = uuid.uuid4().hex
    out = io.BytesIO()
    for name, data in files:
        out.write(f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode())
        out.write(data); out.write(b"\r\n")
    out.write(f"--{b}--\r\n".encode())
    return out.getvalue(), {"Content-Type": f"multipart/form-data; boundary={b}"}


def run(prompt, tag):
    st, _, r = req("POST", "/prompt", {"prompt": prompt, "client_id": "lfme-compat"})
    if st != 200:
        check(f"{tag}: 큐 등록", False, str(r)[:300]); return None
    pid = r["prompt_id"]
    for _ in range(2400):
        _, _, h = req("GET", f"/history/{pid}")
        if isinstance(h, dict) and pid in h and h[pid].get("status", {}).get("completed") is not None:
            s = h[pid]["status"]
            if s.get("status_str") != "success":
                msg = [m for m in s.get("messages", []) if m[0] == "execution_error"]
                check(f"{tag}: 실행", False, json.dumps(msg, ensure_ascii=False)[:400]); return None
            return h[pid]
        time.sleep(0.25)
    check(f"{tag}: 실행", False, "timeout"); return None


def outputs_files(h, key):
    return [it for o in h["outputs"].values() for it in o.get(key, [])]


def framemd5(path_or_bytes, stream="v"):
    t = None
    if isinstance(path_or_bytes, (bytes, bytearray)):
        t = tempfile.NamedTemporaryFile(suffix=".mp4", dir="/dev/shm", delete=False); t.write(path_or_bytes); t.close(); p = t.name
    else:
        p = str(path_or_bytes)
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-map", f"0:{stream}:0", "-f", "framemd5", "-"], capture_output=True, check=True)
        lines = [l.split(",")[-1].strip() for l in r.stdout.decode().splitlines() if l and not l.startswith("#")]
        return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16], len(lines)
    finally:
        if t: os.unlink(p)


def pixhash(p):
    from PIL import Image
    im = Image.open(p); im.load()
    return hashlib.sha256(im.convert("RGBA").tobytes()).hexdigest()[:16], im.size


def snapshot():
    return {str(p.relative_to(BASE)) for d in ("input", "output", "temp") for p in (BASE / d).rglob("*") if p.is_file()}


# ---------- 합성 미디어 ----------
tmp = Path(tempfile.mkdtemp(prefix="lfme-compat-", dir="/dev/shm"))
vid = tmp / "clip.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=3",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(vid)], check=True)
png = tmp / "photo.png"
from PIL import Image
import numpy as np
rng = np.random.default_rng(7)
arr = rng.integers(0, 255, (480, 640, 3), dtype=np.uint8); arr[100:200, 100:300] = (255, 64, 0)
Image.fromarray(arr).save(png)
rgba = tmp / "alpha.png"
Image.fromarray(np.dstack([arr, np.tile(np.linspace(0, 255, 640, dtype=np.uint8), (480, 1))]), "RGBA").save(rgba)

jpg = tmp / "photo2.jpg"; Image.fromarray(arr).save(jpg, quality=88)
for p in (vid, png, rgba, jpg):
    (BASE / "input" / p.name).write_bytes(p.read_bytes())      # 코어 로더용 평문 사본(비교 기준)
body, h = multipart([(p.name, p.read_bytes()) for p in (vid, png, rgba, jpg)])
st, _, r = req("POST", "/api/lfme/upload?mode=store", body, h)
check("라우트: 암호화 업로드(store)", st == 200 and len(r["ok"]) == 4 and not r["errors"], json.dumps(r, ensure_ascii=False)[:200])
ENC = {Path(x["file"]).name.removesuffix(".lfme"): x["file"] for x in r["ok"]}
check("업로드 위치: image/·video/", ENC.get("clip.mp4") == "video/clip.mp4.lfme" and ENC.get("photo.png") == "image/photo.png.lfme", str(ENC))
for rel in ENC.values():
    p = BASE / "input" / "encrypted" / rel
    check(f"암호문 파일 0600: {rel}", (p.stat().st_mode & 0o777) == 0o600)

st, hd, r = req("GET", "/api/lfme/list")
check("라우트: 목록", st == 200 and any(f.get("file") == ENC["clip.mp4"] for f in r["input"]), str(r)[:200] if st == 200 else str(st))
check("라우트: no-store", "no-store" in hd.get("Cache-Control", ""))
st, hd, b = req("GET", f"/api/lfme/view?type=input&file={ENC['photo.png']}&thumb=1", raw=True)
check("라우트: 썸네일", st == 200 and len(b) > 100, f"{hd.get('Content-Type')} {len(b)}B")
st, hd, b = req("GET", f"/api/lfme/view?type=input&file={ENC['clip.mp4']}&thumb=1", raw=True)
check("라우트: 영상 썸네일", st == 200 and len(b) > 100, f"{hd.get('Content-Type')} {len(b)}B")
st, hd, b = req("GET", f"/api/lfme/view?type=input&file={ENC['clip.mp4']}&dl=1", raw=True)
check("라우트: 평문 다운로드 = 원본", st == 200 and b == vid.read_bytes() and "no-store" in hd.get("Cache-Control", ""))
st, hd, b = req("GET", f"/api/lfme/view?type=input&file={ENC['clip.mp4']}", headers={"Range": "bytes=100-199"}, raw=True)
check("라우트: Range", st == 206 and b == vid.read_bytes()[100:200], str(st))
st, _, _ = req("GET", "/api/lfme/view?type=input&file=../clip.mp4", raw=True)
check("라우트: 경로 탈출 거부", st in (400, 403, 404), str(st))
st, _, _ = req("GET", "/api/lfme/list", headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
check("라우트: 다른 출처 거부(GET)", st == 403, str(st))
body2, h2 = multipart([("x.png", png.read_bytes())])
st, _, _ = req("POST", "/api/lfme/upload?mode=store", body2, h2 | {"X-LFME": ""})
check("라우트: X-LFME 없는 POST 거부", st == 403, str(st))
st, hd, b = req("POST", "/api/lfme/zip", {"files": [{"type": "input", "file": ENC["clip.mp4"]}, {"type": "input", "file": ENC["photo.png"]}]}, raw=True)
ok = False
if st == 200:
    z = zipfile.ZipFile(io.BytesIO(b)); names = z.namelist()
    ok = any(n.endswith("clip.mp4") for n in names) and z.read([n for n in names if n.endswith("clip.mp4")][0]) == vid.read_bytes()
check("라우트: 여러 파일 복호화 zip 스트림", ok and "no-store" in hd.get("Cache-Control", ""), str(st))

# ---------- 워크플로 ----------
SAVEV = lambda src, prefix: {"class_type": "SaveVideo", "inputs": {"video": src, "filename_prefix": prefix, "format": "mp4", "format.codec": "auto"}}
CORE_V = {"1": {"class_type": "LoadVideo", "inputs": {"file": "clip.mp4"}}}
LFME_V = {"1": {"class_type": "LFMELoadEncryptedVideo", "inputs": {"file": ENC["clip.mp4"], "key_id": "default", "frame_load_cap": 0, "skip_first_frames": 0, "source": "input", "decode_frames": False}}}
VOUT = {"LoadVideo": 0, "LFMELoadEncryptedVideo": 4}


def wf_video(loader, prefix, mode):
    w = copy.deepcopy(loader); o = VOUT[w["1"]["class_type"]]
    if mode == "save":
        w["2"] = SAVEV(["1", o], prefix)
    else:
        w["2"] = {"class_type": "GetVideoComponents", "inputs": {"video": ["1", o]}}
        w["3"] = {"class_type": "CreateVideo", "inputs": {"images": ["2", 0], "audio": ["2", 1], "fps": ["2", 2]}}
        w["4"] = SAVEV(["3", 0], prefix)
        w["5"] = {"class_type": "PreviewImage", "inputs": {"images": ["2", 0]}}
    return w


def saved(h):
    fs = outputs_files(h, "images") + outputs_files(h, "videos") + outputs_files(h, "gifs")
    return [BASE / "output" / f.get("subfolder", "") / f["filename"] for f in fs if f.get("type") == "output"]


for mode in ("save", "components"):
    hs = {}
    for name, loader in (("core", CORE_V), ("lfme", LFME_V)):
        w = wf_video(loader, f"compat/{mode}-{name}", mode)
        if args.examples and mode == "components":
            Path(args.examples).mkdir(parents=True, exist_ok=True)
            (Path(args.examples) / f"video-{name}.api.json").write_text(json.dumps(w, indent=1, ensure_ascii=False))
        h = run(w, f"{mode}/{name}")
        hs[name] = h and [p for p in saved(h) if p.suffix == ".mp4"]
    if hs.get("core") and hs.get("lfme"):
        a, b = hs["core"][0], hs["lfme"][0]
        fa, fb = framemd5(a), framemd5(b)
        aa, ab = framemd5(a, "a"), framemd5(b, "a")
        same_bytes = a.read_bytes() == b.read_bytes()
        check(f"VIDEO {mode}: LoadVideo vs LFME 영상 프레임 동일", fa == fb, f"{fa} vs {fb}, 파일 바이트 동일={same_bytes}")
        check(f"VIDEO {mode}: 오디오 프레임 동일", aa == ab, f"{aa} vs {ab}")

w_core = {"1": CORE_V["1"], "2": {"class_type": "GetVideoComponents", "inputs": {"video": ["1", 0]}},
          "3": {"class_type": "ImageFromBatch", "inputs": {"image": ["2", 0], "batch_index": 10, "length": 1}},
          "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": "compat/frame-core"}}}
w_lf = {"1": {"class_type": "LFMELoadEncryptedVideo", "inputs": dict(LFME_V["1"]["inputs"], decode_frames=True)},
        "3": {"class_type": "ImageFromBatch", "inputs": {"image": ["1", 0], "batch_index": 10, "length": 1}},
        "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": "compat/frame-lfme"}}}
hc, hl = run(w_core, "frames/core"), run(w_lf, "frames/lfme")
if hc and hl:
    da = np.asarray(Image.open(saved(hc)[0]).convert("RGB"), dtype=np.int16); db = np.asarray(Image.open(saved(hl)[0]).convert("RGB"), dtype=np.int16)
    diff = int(np.abs(da - db).max()) if da.shape == db.shape else -1
    check("IMAGE 프레임: GetVideoComponents(LoadVideo) vs LFME images", 0 <= diff <= 3,
          f"최대 픽셀차={diff}/255, 평균={float(np.abs(da-db).mean()) if diff>=0 else 0:.3f} (decoder=auto: 코어 디코더)")

for src in ("photo.png", "alpha.png", "photo2.jpg"):
    enc = ENC[src]; stem = src.split(".")[0]
    core = {"1": {"class_type": "LoadImage", "inputs": {"image": src}},
            "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0], "filename_prefix": f"compat/{stem}-core"}},
            "3": {"class_type": "MaskToImage", "inputs": {"mask": ["1", 1]}},
            "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": f"compat/{stem}-mask-core"}},
            "5": {"class_type": "PreviewImage", "inputs": {"images": ["1", 0]}}}
    lf = copy.deepcopy(core)
    lf["1"] = {"class_type": "LFMELoadEncryptedPhoto", "inputs": {"file": enc, "key_id": "default", "source": "input"}}
    for k in ("2", "4"):
        lf[k]["inputs"]["filename_prefix"] = lf[k]["inputs"]["filename_prefix"].replace("-core", "-lfme")
    if args.examples and src == "photo.png":
        (Path(args.examples) / "photo-core.api.json").write_text(json.dumps(core, indent=1, ensure_ascii=False))
        (Path(args.examples) / "photo-lfme.api.json").write_text(json.dumps(lf, indent=1, ensure_ascii=False))
    hc, hl = run(core, f"photo {src}/core"), run(lf, f"photo {src}/lfme")
    if hc and hl:
        sc, sl = sorted(saved(hc)), sorted(saved(hl))
        img_c = [p for p in sc if "-mask-" not in p.name][0]; img_l = [p for p in sl if "-mask-" not in p.name][0]
        check(f"IMAGE {src}: LoadImage vs LFME 픽셀 동일", pixhash(img_c) == pixhash(img_l), f"{pixhash(img_c)} vs {pixhash(img_l)}")
        mc = [p for p in sc if "-mask-" in p.name][0]; ml = [p for p in sl if "-mask-" in p.name][0]
        same = pixhash(mc) == pixhash(ml)
        check(f"MASK {src}: LoadImage vs LFME", same,
              f"{'동일' if same else '다름'} {pixhash(mc)[1]} vs {pixhash(ml)[1]}" + ("" if same else ""))

before = snapshot()
w = copy.deepcopy(LFME_V)
w["2"] = {"class_type": "LFMESaveVideoEncrypted", "inputs": {"video": ["1", 4], "fps": 24.0, "filename_prefix": "rt", "crf": 19, "key_id": "default"}}
w["4"] = {"class_type": "LFMELoadEncryptedPhoto", "inputs": {"file": ENC["photo.png"], "key_id": "default", "source": "input"}}
w["3"] = {"class_type": "LFMESavePhotoEncrypted", "inputs": {"images": ["4", 0], "filename_prefix": "rtphoto", "key_id": "default"}}
st, _, oi = req("GET", "/object_info/LFMESavePhotoEncrypted")
for k, v in oi["LFMESavePhotoEncrypted"]["input"]["required"].items():
    if k not in w["3"]["inputs"]:
        d = v[1].get("default") if len(v) > 1 and isinstance(v[1], dict) else None
        w["3"]["inputs"][k] = d if d is not None else v[0][0]
h = run(w, "LFME VIDEO→Save Video Encrypted / Save Photo Encrypted")
if h:
    new = snapshot() - before
    plain = [p for p in new if not p.endswith(".lfme")]
    check("LFME 전용 워크플로: 새 평문 파일 없음", not plain, f"새 파일 {sorted(new)}")
    ui = [it for o in h["outputs"].values() for it in o.get("lfme", [])]
    check("Save 노드 UI 미리보기 항목(ui.lfme)", len(ui) >= 2, json.dumps(ui, ensure_ascii=False)[:200])
    vfile = [it["file"] for it in ui if it.get("kind") == "video"][0]
    st, hd, b = req("GET", f"/api/lfme/view?type=output&file={vfile}&dl=1", raw=True)
    check("Save Video Encrypted(VIDEO 입력) 결과 = 원본 프레임(스트림 복사)", st == 200 and framemd5(b) == framemd5(vid), f"{framemd5(b)} vs {framemd5(vid)}")
    w2 = {"1": {"class_type": "LFMELoadEncryptedVideo", "inputs": {"file": vfile, "key_id": "default", "frame_load_cap": 0, "skip_first_frames": 0, "source": "output", "decode_frames": False}},
          "2": SAVEV(["1", 4], "compat/from-output")}
    h2 = run(w2, "source=output 로드 → 코어 SaveVideo")
    if h2:
        check("source=output VIDEO → SaveVideo 프레임 동일", framemd5([p for p in saved(h2) if p.suffix == '.mp4'][0]) == framemd5(vid))

st, _, oi = req("GET", "/object_info/LFMELoadEncryptedBatch")
bi = oi["LFMELoadEncryptedBatch"]["input"]
inp = {}
for sec in ("required", "optional"):
    for k, v in bi.get(sec, {}).items():
        d = v[1].get("default") if len(v) > 1 and isinstance(v[1], dict) else None
        val = d if d is not None else (v[0][0] if isinstance(v[0], list) else None)
        if val is not None:
            inp[k] = val
print("batch inputs:", json.dumps(inp, ensure_ascii=False))
inp["source"] = "input"
for k in ("pattern", "glob"):
    if k in inp: inp[k] = "image/*.png.lfme"
wb = {"1": {"class_type": "LFMELoadEncryptedBatch", "inputs": inp}, "2": {"class_type": "PreviewImage", "inputs": {"images": ["1", 0]}}}
h = run(wb, "배치 로드(glob) → PreviewImage")
check("배치 로드 → 코어 PreviewImage", bool(h))

# 저장 포맷 × VIDEO 입력(코어 VIDEO → 각 포맷)
_, _, oi = req("GET", "/object_info/LFMESaveVideoEncrypted")
FMTS = oi["LFMESaveVideoEncrypted"]["input"]["optional"]["format"][0]
for fmt in FMTS:
    w = copy.deepcopy(LFME_V)
    w["2"] = {"class_type": "LFMESaveVideoEncrypted", "inputs": {"video": ["1", 4], "fps": 24.0, "filename_prefix": f"f-{fmt}", "crf": 23,
              "key_id": "default", "format": fmt}}
    h = run(w, f"VIDEO → Save {fmt}")
    if h:
        f = [it["file"] for o in h["outputs"].values() for it in o.get("lfme", [])][0]
        st, _, b = req("GET", f"/api/lfme/view?type=output&file={f}&dl=1", raw=True)
        t = tempfile.NamedTemporaryFile(suffix="." + f.split(".")[-2], dir="/dev/shm", delete=False); t.write(b); t.close()
        pr = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames,codec_name",
                             "-of", "json", t.name], capture_output=True, text=True)
        s0 = (json.loads(pr.stdout or "{}").get("streams") or [{}])[0]
        if f.endswith(".webp.lfme"):          # ffmpeg 7.x 는 움직이는 webp 를 못 풂 → PIL 로 셈
            with Image.open(t.name) as im:
                s0 = {"codec_name": "webp(PIL)", "nb_read_frames": getattr(im, "n_frames", 1)}
        os.unlink(t.name)
        check(f"VIDEO → Save Video Encrypted format={fmt}", int(s0.get("nb_read_frames", 0)) >= 70, f"{f} codec={s0.get('codec_name')} frames={s0.get('nb_read_frames')}")

st, _, r = req("POST", "/api/lfme/delete", {"files": [{"type": "input", "file": ENC["alpha.png"]}]})
check("라우트: 삭제", st == 200 and not (BASE / "input/encrypted" / ENC["alpha.png"]).exists(), str(r)[:200])

n_ok = sum(1 for r in RESULTS if r[1])
print(f"\n== {n_ok}/{len(RESULTS)} PASS")
for f in tmp.iterdir(): f.unlink()
tmp.rmdir()
sys.exit(0 if n_ok == len(RESULTS) else 1)
