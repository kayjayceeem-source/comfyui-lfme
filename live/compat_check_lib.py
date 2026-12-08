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
args, _ = A.parse_known_args()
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



def saved(h):
    fs = outputs_files(h, "images") + outputs_files(h, "videos") + outputs_files(h, "gifs")
    return [BASE / "output" / f.get("subfolder", "") / f["filename"] for f in fs if f.get("type") == "output"]
