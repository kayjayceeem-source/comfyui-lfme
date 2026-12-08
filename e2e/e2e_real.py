#!/usr/bin/env python3
"""실제 ComfyUI(0.47, CPU) 에서 전체 워크플로 실행: 로그인 → 업로드(암호화 저장) → Load → 코어 Trim Video(Video Slice) → Create Video →
Preview(영상/이미지) → Save, 그 뒤 tools/verify-no-plaintext 로 temp/input/output 평문 0 확인.
합성 미디어·시험 키만 씀. 키·비밀번호·내용은 출력하지 않음.
usage: e2e_real.py <comfy_dir> <python> <out_dir>"""
from __future__ import annotations
import asyncio, importlib.util, json, os, shutil, subprocess, sys, time
from pathlib import Path
import aiohttp

HERE = Path(__file__).resolve().parent
PKG = next(p for p in (HERE.parent / "comfyui-lfme", HERE.parent / "src") if (p / "lfme.py").exists())
COMFY, PY, OUT = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
PORT = 8198
PW = "e2e-test-password-1"
BASE = Path(os.environ.get("LFME_E2E_BASE", "/tmp/lfme-e2e-run"))
URL = f"http://127.0.0.1:{PORT}"
H = {"X-LFME": "1"}


def setup():
    if BASE.exists():
        shutil.rmtree(BASE)
    for d in ("input", "output", "temp", "user", "models", "custom_nodes", "creds", "pw"):
        (BASE / d).mkdir(parents=True)
    (BASE / "custom_nodes" / "comfyui-lfme").symlink_to(PKG)
    shutil.copy(HERE.parent / "fixtures" / "test.key", BASE / "creds" / "lfme.key")
    os.chmod(BASE / "creds" / "lfme.key", 0o600)
    spec = importlib.util.spec_from_file_location("lfme_auth", PKG / "auth.py")
    a = importlib.util.module_from_spec(spec); spec.loader.exec_module(a)
    a.write_password_file(str(BASE / "pw" / "route-password"), PW)
    src = BASE / "synth"; src.mkdir()
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=3",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(src / "e2e-clip.mp4")], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "mandelbrot=size=256x192:rate=1", "-frames:v", "1",
                    str(src / "e2e-photo.png")], check=True)
    return src


def start():
    env = dict(os.environ, CREDENTIALS_DIRECTORY=str(BASE / "creds"), LFME_PASSWORD_FILE=str(BASE / "pw" / "route-password"))
    env.pop("LFME_ROUTES", None)
    log = open(OUT / "e2e-server.log", "wb")
    p = subprocess.Popen([PY, "main.py", "--base-directory", str(BASE), "--listen", "127.0.0.1", "--port", str(PORT), "--cpu"],
                         cwd=COMFY, env=env, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(120):
        time.sleep(1)
        try:
            import urllib.request
            urllib.request.urlopen(URL + "/lfme/auth", timeout=2).read(); return p
        except Exception:
            if p.poll() is not None:
                raise SystemExit("server exited")
    raise SystemExit("server timeout")


async def main():
    src = setup(); OUT.mkdir(parents=True, exist_ok=True)
    steps = []
    def ok(name, cond, extra=""):
        steps.append((name, bool(cond), extra)); print(("PASS " if cond else "FAIL ") + name + (" " + extra if extra else ""), flush=True)
    srv = start()
    try:
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
            # 0 잠김 확인
            async with s.get(URL + "/lfme/list", headers=H) as r: ok("locked before login: /lfme/list 401", r.status == 401, str(r.status))
            async with s.post(URL + "/lfme/login", json={"password": "wrong"}, headers=H) as r: ok("wrong password rejected", r.status in (401, 403), str(r.status))
            async with s.post(URL + "/lfme/login", json={"password": PW}, headers=H) as r: ok("login", r.status == 200, str(r.status))
            # 1 업로드(암호화 저장)
            for fn in ("e2e-clip.mp4", "e2e-photo.png"):
                fd = aiohttp.FormData(); fd.add_field("file", (src / fn).read_bytes(), filename=fn)
                async with s.post(URL + "/lfme/upload?mode=store", data=fd, headers=H) as r:
                    j = await r.json(); ok(f"upload {fn} → encrypted", r.status == 200 and not j.get("errors"), f"{r.status} saved={[x.get('file') or x for x in j.get('saved', j.get('files', []))]}")
            enc = sorted(p.relative_to(BASE).as_posix() for p in (BASE / "input" / "encrypted").rglob("*.lfme"))
            ok("input/encrypted has .lfme only", len(enc) == 2 and not [p for p in (BASE / "input").rglob("*") if p.is_file() and p.suffix != ".lfme"], str(enc))
            # 2 워크플로
            wf = {
                "1": {"class_type": "LFMELoadEncryptedVideo", "inputs": {"file": "video/e2e-clip.mp4.lfme", "key_id": "default", "frame_load_cap": 0,
                      "skip_first_frames": 0, "start_time": 0.0, "duration": 2.0, "source": "input", "decode_frames": "auto"}},
                "2": {"class_type": "Video Slice", "inputs": {"video": ["1", 4], "start_time": 0.5, "duration": 1.0, "strict_duration": False}},
                "14": {"class_type": "GetVideoComponents", "inputs": {"video": ["2", 0]}},
                "3": {"class_type": "LFMECreateVideo", "inputs": {"images": ["14", 0], "fps": ["14", 2], "audio": ["14", 1], "bit_depth": "auto",
                      "color_space": "sRGB", "chroma_subsampling": "auto", "codec": "none", "key_id": "default"}},
                "4": {"class_type": "LFMEPreviewVideo", "inputs": {"video": ["3", 0], "key_id": "default"}},
                "7": {"class_type": "ImageFromBatch", "inputs": {"image": ["14", 0], "batch_index": 0, "length": 1}},
                "5": {"class_type": "LFMEPreviewImage", "inputs": {"images": ["7", 0], "key_id": "default"}},
                "6": {"class_type": "LFMESaveVideoEncrypted", "inputs": {"video": ["3", 0], "fps": 24.0, "filename_prefix": "e2e-cut", "crf": 19, "key_id": "default"}},
                "8": {"class_type": "LFMELoadEncryptedPhoto", "inputs": {"file": "image/e2e-photo.png.lfme", "key_id": "default", "source": "input"}},
                "9": {"class_type": "LFMEPreviewImage", "inputs": {"images": ["8", 0], "key_id": "default"}},
                "10": {"class_type": "LFMELoadImageGallery", "inputs": {"file": "image/e2e-photo.png.lfme", "key_id": "default", "source": "input"}},
                "11": {"class_type": "LFMELoadVideoGallery", "inputs": {"file": "video/e2e-clip.mp4.lfme", "key_id": "default", "frame_load_cap": 4,
                       "skip_first_frames": 0, "start_time": 0.0, "duration": 0.0, "source": "input"}},
                "12": {"class_type": "LFMEPreviewImage", "inputs": {"images": ["10", 0], "key_id": "default"}},
                "13": {"class_type": "LFMEPreviewVideo", "inputs": {"video": ["11", 4], "key_id": "default"}},
            }
            t0 = time.time()
            async with s.post(URL + "/prompt", json={"prompt": wf, "client_id": "e2e"}) as r:
                j = await r.json(); ok("queue prompt", r.status == 200 and "prompt_id" in j, f"{r.status} {str(j.get('node_errors', ''))[:200]}")
            pid = j.get("prompt_id")
            if not pid: raise SystemExit("prompt rejected: " + json.dumps(j)[:500])
            hist = {}
            for _ in range(240):
                await asyncio.sleep(1)
                async with s.get(URL + f"/history/{pid}") as r: h = await r.json()
                if pid in h and h[pid].get("status", {}).get("completed") is not None:
                    hist = h[pid]; break
            st = hist.get("status", {})
            ok("workflow completed", st.get("status_str") == "success", f"{st.get('status_str')} {time.time()-t0:.1f}s")
            outs = hist.get("outputs", {})
            print("outputs:", {nid: list(o.keys()) for nid, o in outs.items()})
            # 미리보기/저장 결과를 /lfme/view 로 받아 (로그인 상태에서만) 복호화되어 나오는지 확인
            viewed = 0; total = 0
            for nid, o in outs.items():
                for it in o.get("lfme", []):
                    total += 1
                    async with s.get(URL + "/lfme/view", params={"type": it["type"], "file": it["file"]}, headers=H) as r:
                        b = await r.read()
                        viewed += (r.status == 200 and len(b) > 1000)
                        print("view", nid, it["type"], it["file"], r.status, len(b))
            ok("previews/saves viewable after login", total >= 7 and viewed == total, f"{viewed}/{total}")
            # 로그아웃 후 view 는 거부
            async with s.post(URL + "/lfme/logout", headers=H) as r: ok("logout", r.status == 200, str(r.status))
            async with s.get(URL + "/lfme/list", headers=H) as r: ok("locked after logout", r.status == 401, str(r.status))
        # 3 평문 확인
        time.sleep(1)
        v = subprocess.run([str(PKG / "tools" / "verify-no-plaintext"), "--input", str(BASE / "input"), "--output", str(BASE / "output"),
                            "--temp", str(BASE / "temp"), "--key-dir", str(BASE / "creds"), "--require-gcm"], capture_output=True, text=True)
        (OUT / "verify-no-plaintext.txt").write_text(v.stdout + v.stderr)
        ok("verify-no-plaintext exit 0 (구조+GCM 태그)", v.returncode == 0 and "gcm=verified(" in v.stdout, v.stdout.strip().replace("\n", " | ")[:300])
        tree = subprocess.run(["find", "input", "output", "temp", "-type", "f", "-printf", "%p\t%s\n"], cwd=BASE, capture_output=True, text=True).stdout
        (OUT / "e2e-files.txt").write_text(tree)
        print(tree)
    finally:
        srv.terminate()
        try: srv.wait(15)
        except Exception: srv.kill()
    (OUT / "e2e-result.json").write_text(json.dumps([{"step": a, "ok": b, "info": c} for a, b, c in steps], ensure_ascii=False, indent=1))
    bad = [a for a, b, c in steps if not b]
    print("RESULT", "OK" if not bad else f"FAIL {bad}")
    sys.exit(1 if bad else 0)

asyncio.run(main())
