"""ComfyUI LFMEv2 노드: 암호화 사진·영상 불러오기(입력/출력 폴더, 단일·대량), 암호화 저장(영상·사진), 대량 업로드→암호화.

평문 규칙:
- 복호화 평문은 메모리(memfd)에만. ffmpeg 에는 /proc/self/fd/N 으로 넘김. input/·temp/·output/ 에 평문을 쓰지 않음.
- 미리보기·다운로드는 routes.py 가 요청 때 메모리에서 복호화해 보냄(no-store). 노드 실행 경로에서는 미리보기를 만들지 않음.
- 키는 $CREDENTIALS_DIRECTORY 또는 로컬 키 폴더에서만(vault.load_key). 노드 입력으로 받지 않음(웹은 첫 실행 설정 때만).
- M-1: 불러올 때 코어 덤프 끔(RLIMIT_CORE=0, PR_SET_DUMPABLE=0). 키·평문이 덤프로 디스크에 남지 않게.
"""
from __future__ import annotations

import ctypes
import fnmatch
import io
import json
import os
import re
import resource
import shutil
import subprocess
import threading
import unicodedata

import numpy as np
import torch

import folder_paths

from . import events, lfme, media, vault
from .vault import (_SHM, MemFile, key_ids, load_key, STAGE, KINDS)  # noqa: F401  (테스트·다른 모듈에서 씀)

IN_SUB = OUT_SUB = vault.SUB

# ComfyUI 코어 VIDEO 타입(있을 때만). 없으면 VIDEO 입출력만 숨기고 나머지는 그대로.
try:
    from comfy_api.input_impl import VideoFromFile as _VideoFromFile
    from comfy_api.util import VideoContainer as _VideoContainer
    HAS_VIDEO = True
except Exception:
    _VideoFromFile = _VideoContainer = None
    HAS_VIDEO = False


# ---------- M-1 코어 덤프 끄기 ----------
def _harden_process() -> dict:
    r = {"rlimit_core": False, "dumpable": False}
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        r["rlimit_core"] = True
    except (OSError, ValueError):
        pass
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        PR_SET_DUMPABLE = 4
        r["dumpable"] = libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except Exception:
        pass
    return r


HARDEN = _harden_process()


def _startup_cleanup():
    vault.startup_cleanup()


try:
    _startup_cleanup()
    vault.ensure_dirs()
except Exception:      # M-4: 폴더 문제로 ComfyUI 전체가 멈추지 않게
    pass


# ---------- 상한(L-3, L-4) ----------
def _env_int(n, d):
    try:
        return int(os.environ.get(n, d))
    except ValueError:
        return d


MAX_SIDE = _env_int("LFME_MAX_SIDE", 8192)
MAX_PIXELS = _env_int("LFME_MAX_PIXELS", 8192 * 8192)
MAX_DECODED = _env_int("LFME_MAX_DECODED_MB", 6144) * 1024 * 1024      # 디코드된 프레임 텐서(float32) 총량
DECODED_BPP = 3 * 4                                                        # 프레임 한 화소당 float32 RGB 바이트(예상 크기 계산용)
MAX_IMG_FRAMES = _env_int("LFME_MAX_IMAGE_FRAMES", 300)
MAX_BATCH_FILES = _env_int("LFME_MAX_BATCH_FILES", 500)
PIL_FORMATS = ("PNG", "JPEG", "MPO", "WEBP", "GIF", "BMP", "HEIF", "AVIF")
FF_FORMATS = "mov,mp4,m4a,3gp,matroska,webm,avi,gif"
FF_IN = ["-protocol_whitelist", "file", "-format_whitelist", FF_FORMATS]     # L-5


# ---------- 경로 ----------
def _input_path(name) -> str:
    return vault.enc_path("input", name)


def _src_path(source: str, name) -> str:
    return vault.enc_path(_source(source), name)


def _source(s) -> str:
    if s not in ("input", "output"):
        raise ValueError("source 는 input 또는 output")
    return s


def _list(kind: str | None) -> list[str]:
    """input 콤보: <kind>/ 하위 + 예전 평면 구조(input/encrypted/*.lfme)."""
    out = []
    for e in vault.list_enc("input"):
        f = e["file"]
        if f.startswith(("image/", "video/")):
            if kind is None or f.startswith(kind + "/"):
                out.append(f)
        elif kind is None or e["kind"] in (kind, None):
            out.append(f)
    return out or ["(input/encrypted 폴더가 비어 있음)"]


def _list_out(kind: str | None) -> list[str]:
    return [e["file"] for e in vault.list_enc("output") if kind is None or e["kind"] in (kind, None)]


def _combo(kind):
    return sorted(set(_list(kind) + _list_out(kind)), key=lambda x: (x.startswith("("), x))


def _combo_video():
    """영상 로더: 영상 + 움직일 수 있는 gif/webp."""
    v = [x for x in _combo("video") if not x.startswith("(")]
    a = [x for x in _combo("image") if media.inner_ext(x) in media.ANIM_EXT]
    return sorted(set(v + a)) or _combo("video")


# ---------- ffmpeg ----------
def _ffmpeg() -> str:
    p = os.environ.get("LFME_FFMPEG") or shutil.which("ffmpeg")
    if not p:
        try:
            import imageio_ffmpeg
            p = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            p = None
    if not p:
        raise RuntimeError("ffmpeg 를 찾을 수 없어요")
    return p


def _ffprobe() -> str | None:
    return os.environ.get("LFME_FFPROBE") or shutil.which("ffprobe")


def _child_env() -> dict:
    """I-2: 하위 프로세스에 자격증명 폴더 경로를 넘기지 않음."""
    env = dict(os.environ)
    for k in ("CREDENTIALS_DIRECTORY", "LFME_KEY_FILE", "LFME_KEY_DIR"):
        env.pop(k, None)
    return env


_FD_RE = re.compile(r"/proc/self/fd/\d+|pipe:\d")


def _err(stderr: bytes) -> str:
    """I-1: ffmpeg 오류 마지막 줄에서 fd 경로를 지움."""
    if not stderr or not stderr.strip():
        return "알 수 없는 오류"
    line = stderr.decode("utf-8", "replace").strip().splitlines()[-1][:300]
    return _FD_RE.sub("<입력>", line)


def _probe(m) -> dict:
    fp = _ffprobe()
    if not fp:
        raise RuntimeError("ffprobe 를 찾을 수 없어요")
    r = subprocess.run([fp, "-v", "error", *FF_IN, "-show_streams", "-show_format", "-of", "json", m.path],
                       capture_output=True, pass_fds=(m.fd,), timeout=120, env=_child_env())
    if r.returncode != 0:
        raise RuntimeError(f"영상 정보를 읽을 수 없어요: {_err(r.stderr)}")
    return json.loads(r.stdout or b"{}")


def _rate(s: str | None) -> float:
    try:
        a, b = (s or "0/1").split("/")
        return float(a) / float(b) if float(b) else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def _rotation(st: dict) -> int:
    r = st.get("tags", {}).get("rotate")
    for sd in st.get("side_data_list", []) or []:
        if "rotation" in sd:
            r = sd["rotation"]
    try:
        return int(float(r or 0)) % 360
    except ValueError:
        return 0


_ENC_CACHE: dict = {}


def _has_encoder(name: str) -> bool:
    if name not in _ENC_CACHE:
        r = subprocess.run([_ffmpeg(), "-hide_banner", "-encoders"], capture_output=True, timeout=60, env=_child_env())
        _ENC_CACHE[name] = re.search(rf"^\s*\S+\s+{re.escape(name)}\s", r.stdout.decode("utf-8", "replace"), re.M) is not None
    return _ENC_CACHE[name]


class _Src:
    """ffmpeg 에 넘길 fd(복호화 memfd 또는 벤치마크용 평문 파일 fd)."""

    def __init__(self, fd):
        self.fd = fd

    @property
    def path(self):
        return f"/proc/self/fd/{self.fd}"



def _trim_window(start_time=0.0, duration=0.0, skip_first_frames=0, frame_load_cap=0, fps=24.0):
    """초 단위 자르기 + 기존 skip/cap 을 디코딩 창(start, duration)으로 합친다. duration 0 = 상한까지."""
    fps = float(fps) or 24.0
    start = max(0.0, float(start_time or 0.0)) + (int(skip_first_frames) / fps if skip_first_frames else 0.0)
    dur = float(duration or 0.0)
    if frame_load_cap:
        cap_d = int(frame_load_cap) / fps
        dur = cap_d if dur <= 0 else min(dur, cap_d)
    return start, dur


def _cut_av(images, audio, fps, start_time=0.0, duration=0.0, strict_duration=False):
    """IMAGE(+AUDIO) 를 초 단위로 자른다(메모리만). → (images, audio, fps)."""
    fps = float(fps) or 24.0
    n = int(images.shape[0])
    s = int(round(max(0.0, float(start_time or 0.0)) * fps))
    if s >= n:
        if strict_duration:
            raise ValueError(f"start_time({start_time}s) 이 영상 길이({n / fps:.3f}s)보다 커요")
        s = max(0, n - 1)
    if duration and float(duration) > 0:
        e = s + max(1, int(round(float(duration) * fps)))
    else:
        e = n
    sl = images[s:e]
    if sl.shape[0] == 0:
        raise ValueError("잘라낸 뒤 프레임이 없어요")
    got = sl.shape[0] / fps
    if strict_duration and duration and got + 1e-3 < float(duration):
        raise ValueError(f"원하는 길이({duration}s)를 맞출 수 없어요(실제 {got:.3f}s)")
    aud = None
    if isinstance(audio, dict) and audio.get("waveform") is not None:
        sr = int(audio.get("sample_rate") or 0) or 44100
        wf = audio["waveform"]
        a0 = int(round(max(0.0, float(start_time or 0.0)) * sr))
        a1 = int(round((max(0.0, float(start_time or 0.0)) + float(duration)) * sr)) if duration and float(duration) > 0 else None
        if wf.ndim >= 1:
            aud = {"waveform": wf[..., a0:a1] if a1 is not None else wf[..., a0:], "sample_rate": sr}
        else:
            aud = audio
    return sl, aud, fps


def decode_video(m, frame_load_cap=0, skip_first_frames=0, probe=None, start_time=0.0, duration=0.0):
    """m(.fd, .path) → (IMAGE, AUDIO|None, fps, n). 평문 파일 fd 로도 같은 경로(벤치마크 기준선)."""
    info = probe if probe is not None else _probe(m)
    vs = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if vs is None:
        raise RuntimeError("영상 스트림이 없어요")
    aus = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    fps = _rate(vs.get("avg_frame_rate")) or _rate(vs.get("r_frame_rate")) or 24.0
    try:
        w, h = int(vs["width"]), int(vs["height"])
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("영상 크기를 알 수 없어요") from None
    if _rotation(vs) in (90, 270):
        w, h = h, w
    if not (0 < w <= MAX_SIDE and 0 < h <= MAX_SIDE) or w * h > MAX_PIXELS:          # L-3
        raise RuntimeError(f"영상 해상도가 상한을 넘어요({w}x{h}, 최대 변 {MAX_SIDE}, 픽셀 {MAX_PIXELS})")
    fsz = w * h * 3
    cap_frames = MAX_DECODED // fsz
    if cap_frames < 1:
        raise RuntimeError("영상 프레임이 상한보다 커요")
    start, dur = _trim_window(start_time, duration, skip_first_frames, frame_load_cap, fps)
    if dur:
        limit = min(cap_frames, int(dur * fps + 0.999) or 1)
    else:
        limit = min(cap_frames, int(frame_load_cap)) if frame_load_cap else cap_frames
    cmd = [_ffmpeg(), "-v", "error", "-nostdin"]
    if start:
        cmd += ["-ss", f"{start:.6f}"]
    cmd += [*FF_IN, "-i", m.path, "-map", "0:v:0", "-an", "-sn", "-dn"]
    if dur:
        cmd += ["-t", f"{dur:.6f}"]
    cmd += ["-frames:v", str(int(limit) + (0 if (frame_load_cap or dur) else 1))]
    cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(m.fd,), env=_child_env())
    errbuf = []
    t = threading.Thread(target=lambda: errbuf.append(p.stderr.read()), daemon=True)
    t.start()
    buf = bytearray()
    over = False
    try:
        while True:
            b = p.stdout.read(fsz * 8)
            if not b:
                break
            buf += b
            if len(buf) > limit * fsz:
                if frame_load_cap:
                    break
                over = True
                break
    finally:
        p.stdout.close()
        if over or (frame_load_cap and len(buf) >= limit * fsz):
            p.kill()
        p.wait()
        t.join(5)
    if over:
        buf = None
        raise RuntimeError(f"영상이 메모리 상한(LFME_MAX_DECODED_MB)을 넘어요: frame_load_cap 을 {cap_frames} 이하로 주세요")
    n = min(len(buf) // fsz, limit)
    if n == 0 or (p.returncode not in (0, -9) and not frame_load_cap):
        raise RuntimeError(f"영상 디코딩 실패: {_err(errbuf[0] if errbuf else b'')}")
    arr = np.frombuffer(memoryview(buf)[: n * fsz], dtype=np.uint8).reshape(n, h, w, 3)
    images = torch.from_numpy(arr).to(torch.float32).div_(255.0)
    arr = None
    buf = None
    audio = None
    if aus is not None:
        sr = int(aus.get("sample_rate") or 44100)
        ch = max(1, min(8, int(aus.get("channels") or 2)))
        acmd = [_ffmpeg(), "-v", "error", "-nostdin"]
        if start:
            acmd += ["-ss", f"{start:.6f}"]
        acmd += [*FF_IN, "-i", m.path, "-map", "0:a:0", "-vn", "-sn", "-dn"]
        if dur:
            acmd += ["-t", f"{dur:.6f}"]
        else:
            acmd += ["-t", f"{n / fps:.6f}"]
        acmd += ["-f", "f32le", "-ac", str(ch), "-ar", str(sr), "pipe:1"]
        r = subprocess.run(acmd, capture_output=True, pass_fds=(m.fd,), timeout=3600, env=_child_env())
        if r.returncode != 0:
            raise RuntimeError(f"오디오 디코딩 실패: {_err(r.stderr)}")
        a = np.frombuffer(r.stdout, dtype=np.float32)
        a = a[: len(a) - len(a) % ch].reshape(-1, ch).T.copy()
        audio = {"waveform": torch.from_numpy(a).unsqueeze(0), "sample_rate": sr}
    return images, audio, float(fps), n


def decode_photo(data) -> tuple:
    """평문 이미지 bytes/버퍼 → (IMAGE, MASK). L-4: 포맷 허용 목록, 픽셀·프레임 상한."""
    from PIL import Image, ImageOps, ImageSequence
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except Exception:
        pass
    Image.init()
    fmts = [f for f in PIL_FORMATS if f in Image.OPEN]
    buf = data if hasattr(data, "read") else io.BytesIO(data)
    img = Image.open(buf, formats=fmts)
    if img.width * img.height > MAX_PIXELS or img.width > MAX_SIDE * 2 or img.height > MAX_SIDE * 2:
        raise RuntimeError(f"사진 해상도가 상한을 넘어요({img.width}x{img.height})")
    imgs, masks = [], []
    w = h = None
    for k, fr in enumerate(ImageSequence.Iterator(img)):
        if k >= MAX_IMG_FRAMES:
            break
        fr = ImageOps.exif_transpose(fr)
        if fr.mode == "I":
            fr = fr.point(lambda i: i * (1 / 255))
        rgb = fr.convert("RGB")
        if w is None:
            w, h = rgb.size
        if rgb.size != (w, h):
            continue
        imgs.append(torch.from_numpy(np.array(rgb, dtype=np.uint8)).to(torch.float32).div_(255.0)[None])
        if "A" in fr.getbands():
            a = torch.from_numpy(np.array(fr.getchannel("A"), dtype=np.uint8)).to(torch.float32).div_(255.0)
            masks.append((1.0 - a)[None])
        elif fr.mode == "P" and "transparency" in fr.info:
            a = torch.from_numpy(np.array(fr.convert("RGBA").getchannel("A"), dtype=np.uint8)).to(torch.float32).div_(255.0)
            masks.append((1.0 - a)[None])
        else:
            masks.append(torch.zeros((1, 64, 64), dtype=torch.float32))   # 코어 LoadImage 와 같음(알파 없으면 64x64 0)
    if not imgs:
        raise RuntimeError("이미지 프레임이 없어요")
    if len({tuple(m.shape) for m in masks}) > 1:                          # 알파 있는/없는 프레임 섞임 → 원본 크기로 맞춤
        masks = [m if m.shape[-2:] == (h, w) else torch.zeros((1, h, w), dtype=torch.float32) for m in masks]
    return torch.cat(imgs, 0), torch.cat(masks, 0)


def _load_video_file(source, file, key_id, frame_load_cap=0, skip_first_frames=0, owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET,
                    start_time=0.0, duration=0.0):
    fd = vault.open_enc_file(_source(source), file)
    try:
        key = load_key(key_id)
        with vault.decrypt_fd_to_mem(fd, key, owner, asset) as m:
            return decode_video(m, frame_load_cap, skip_first_frames, start_time=start_time, duration=duration)
    finally:
        os.close(fd)


def decode_photo_core(buf) -> tuple | None:
    """코어 LoadImage 와 같은 디코더(VideoFromFile(BytesIO).get_components). 안 되면 None → PIL 경로.
    먼저 PIL 로 머리만 열어 포맷 허용 목록·해상도·프레임 상한을 확인(L-4)."""
    if not HAS_VIDEO:
        return None
    from PIL import Image
    Image.init()
    fmts = [f for f in PIL_FORMATS if f in Image.OPEN]
    buf.seek(0)
    with Image.open(buf, formats=fmts) as img:
        if img.width * img.height > MAX_PIXELS or img.width > MAX_SIDE * 2 or img.height > MAX_SIDE * 2:
            raise RuntimeError(f"사진 해상도가 상한을 넘어요({img.width}x{img.height})")
        if getattr(img, "n_frames", 1) > MAX_IMG_FRAMES or img.format in ("HEIF", "AVIF", "MPO"):
            return None
    buf.seek(0)
    try:
        comp = _VideoFromFile(buf).get_components()
    except Exception:
        return None
    finally:
        buf.seek(0)
    if comp.images.shape[0] == 0:
        return None
    n = comp.images.shape[0]
    mask = (1.0 - comp.alpha[..., -1]) if comp.alpha is not None else torch.zeros((n, 64, 64), dtype=torch.float32)
    return comp.images.to(torch.float32), mask.to(torch.float32)


def _load_photo_file(source, file, key_id, owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET, decoder="auto", keep_plain=False):
    """→ (IMAGE, MASK) 또는 keep_plain 이면 (IMAGE, MASK, 평문 BytesIO)."""
    fd = vault.open_enc_file(_source(source), file)
    try:
        key = load_key(key_id)
        buf = io.BytesIO()
        lfme.unseal_file_to(fd, buf, key, owner, asset)
    finally:
        os.close(fd)
    try:
        r = decode_photo_core(buf) if decoder in ("auto", "core") else None
        if r is None:
            buf.seek(0)
            r = decode_photo(buf)
        return (r[0], r[1], buf) if keep_plain else r
    finally:
        if not keep_plain:
            buf.seek(0)
            buf.truncate(0)


def _is_changed(source, file, key_id, *extra):
    try:
        fd = vault.open_enc_file(_source(source), file)
        try:
            st = os.fstat(fd)
        finally:
            os.close(fd)
        return f"{st.st_mtime_ns}-{st.st_size}-{key_id}-" + "-".join(map(str, extra))
    except Exception:
        return float("nan")


_CTX = {"owner": ("STRING", {"default": lfme.DEFAULT_OWNER, "advanced": True, "tooltip": "LFME 문맥(주인). 보통 그대로"}),
        "asset": ("STRING", {"default": lfme.DEFAULT_ASSET, "advanced": True, "tooltip": "LFME 문맥(자산). ':' 금지"})}
_SOURCE = (["input", "output"], {"default": "input", "tooltip": "input/encrypted 또는 output/encrypted"})


# ---------- 노드: 영상 ----------
_AV_FORMAT = {"mp4": "mov", "mov": "mov", "m4v": "mov", "mkv": "matroska", "webm": "matroska", "avi": "avi"}


def _check_video_magic(buf: io.BytesIO, file: str):
    """코어(PyAV, 프로세스 안) 로 넘기기 전에 확장자+매직이 허용 컨테이너인지 확인(hls/concat 등 차단)."""
    if not media.sniff_video_in(buf.getbuffer()[:64].tobytes(), file):
        raise RuntimeError("영상 파일 형식이 아니에요(mp4/mov/m4v/mkv/webm/avi/gif/webp)")


def _core_meta(buf: io.BytesIO, file: str):
    """PyAV 로 크기·fps·프레임 수 추정(메모리 상한 확인용). 형식은 확장자로 고정."""
    import av
    buf.seek(0)
    with av.open(buf, mode="r", format=_AV_FORMAT.get(media.inner_ext(file))) as c:
        vs = next((s for s in c.streams if s.type == "video"), None)
        if vs is None:
            raise RuntimeError("영상 스트림이 없어요")
        w, h = int(vs.codec_context.width), int(vs.codec_context.height)
        fps = float(vs.average_rate or vs.guessed_rate or 24)
        n = int(vs.frames or 0)
        if not n:
            dur = float(vs.duration * vs.time_base) if vs.duration else (c.duration / 1e6 if c.duration else 0.0)
            n = int(dur * fps + 1)
    buf.seek(0)
    return w, h, fps, n


def decode_video_core(buf: io.BytesIO, file: str, frame_load_cap=0, skip_first_frames=0, meta=None,
                      start_time=0.0, duration=0.0):
    """ComfyUI 코어 디코더(VideoFromFile)로 프레임을 얻는다 → LoadVideo→Get Video Components 와 같은 값.
    start_time/duration(초) 과 cap/skip 은 코어 trim 창으로 넘겨 디코딩 단계에서 자른다(오디오 포함). → (IMAGE, AUDIO, fps, n, alpha|None)
    A-I1/C-I3: 메모리 상한(LFME_MAX_DECODED_MB = float32 프레임 텐서 총량)은 **디코딩 전에** 메타데이터(해상도·fps·길이)로 예상 크기를 계산해 검사한다.
    디코딩 뒤 실제 크기 재검사는 보조(메타가 틀렸을 때)."""
    w, h, fps, est = meta or _core_meta(buf, file)
    if not (0 < w <= MAX_SIDE and 0 < h <= MAX_SIDE) or w * h > MAX_PIXELS:          # L-3
        raise RuntimeError(f"영상 해상도가 상한을 넘어요({w}x{h}, 최대 변 {MAX_SIDE}, 픽셀 {MAX_PIXELS})")
    cap_frames = MAX_DECODED // (w * h * DECODED_BPP)
    if cap_frames < 1:
        raise RuntimeError("영상 프레임이 상한보다 커요")
    start = max(0.0, float(start_time or 0.0)) + ((int(skip_first_frames) - 0.5) / fps if skip_first_frames else 0.0)
    remaining = max(0, int(est - start * fps + 0.5))
    limit = min(cap_frames, int(frame_load_cap)) if frame_load_cap else cap_frames
    if duration and float(duration) > 0:
        want = max(1, int(float(duration) * fps + 0.999))
        if frame_load_cap:
            want = min(want, int(frame_load_cap))
        if want > cap_frames:
            raise RuntimeError(f"영상이 메모리 상한(LFME_MAX_DECODED_MB)을 넘어요: frame_load_cap 을 {cap_frames} 이하로 주세요")
        dur = (want + (0.5 if skip_first_frames else 0.0)) / fps
        limit = min(limit, want)
    elif frame_load_cap:
        want = remaining
        if not remaining:
            want = int(frame_load_cap)
        dur = (min(limit, want) + (0.5 if skip_first_frames else 0.0)) / fps
    else:
        if remaining > cap_frames and est:
            raise RuntimeError(f"영상이 메모리 상한(LFME_MAX_DECODED_MB)을 넘어요: frame_load_cap 을 {cap_frames} 이하로 주세요")
        dur = 0.0
    # 디코딩 전 검사: 예상 프레임 수 × 프레임당 float32 바이트(메타 기준). 길이를 모르면(est=0) 창을 상한으로 막는다.
    n_exp = min(limit, want) if (duration and float(duration) > 0) or frame_load_cap else remaining
    unknown = not est and not (duration and float(duration) > 0) and not frame_load_cap
    if unknown:
        dur = (cap_frames + 1) / fps
        n_exp = cap_frames
    used = int(n_exp) * w * h * DECODED_BPP
    if used > MAX_DECODED:
        raise RuntimeError(f"영상이 메모리 상한(LFME_MAX_DECODED_MB)을 넘어요(예상 {used >> 20} MiB, 디코딩 전 검사): frame_load_cap 을 {cap_frames} 이하로 주세요")
    comp = _VideoFromFile(buf, start_time=start, duration=dur).get_components()
    images, alpha = comp.images, comp.alpha
    if unknown and images.shape[0] > cap_frames:
        raise RuntimeError(f"영상이 메모리 상한(LFME_MAX_DECODED_MB)을 넘어요: frame_load_cap 을 {cap_frames} 이하로 주세요")
    if images.shape[0] > limit:
        images = images[:limit]
        alpha = alpha[:limit] if alpha is not None else None
    n = int(images.shape[0])
    if n == 0:
        raise RuntimeError("영상 디코딩 실패: 프레임이 없어요")
    used = int(getattr(images, "nbytes", 0)) + (int(getattr(alpha, "nbytes", 0)) if alpha is not None else 0)
    if used > MAX_DECODED:  # 보조: 메타 추정이 틀렸을 때 실제 디코딩 결과로 다시 검사
        raise RuntimeError(f"영상이 메모리 상한(LFME_MAX_DECODED_MB)을 넘어요({used >> 20} MiB)")
    audio = dict(comp.audio) if comp.audio is not None else None
    buf.seek(0)
    return images, audio, float(comp.frame_rate), n, alpha


def _anim_fps(buf) -> float:
    from PIL import Image
    buf.seek(0)
    with Image.open(buf, formats=["GIF", "WEBP"]) as im:
        im.load()
        d = im.info.get("duration") or 100
    buf.seek(0)
    return round(1000.0 / max(int(d), 10), 3)


def _decode_anim(buf, frame_load_cap=0, skip_first_frames=0):
    """gif/webp(움직이는 이미지) → 프레임. PIL(허용 목록·상한) 사용. ffmpeg 7.x 는 움직이는 webp 를 못 풂."""
    fps = _anim_fps(buf)
    images, mask = decode_photo(buf)
    s = int(skip_first_frames)
    e = s + int(frame_load_cap) if frame_load_cap else None
    images = images[s:e]
    mask = mask[s:e]
    if images.shape[0] == 0:
        raise RuntimeError("남는 프레임이 없어요(skip_first_frames 확인)")
    return images, mask, fps


def _video_info(src_fps, src_n, src_w, src_h, fps, n, w, h) -> dict:
    """VHS_VIDEOINFO 와 같은 키."""
    return {"source_fps": float(src_fps), "source_frame_count": int(src_n), "source_duration": (src_n / src_fps) if src_fps else 0.0,
            "source_width": int(src_w), "source_height": int(src_h), "loaded_fps": float(fps), "loaded_frame_count": int(n),
            "loaded_duration": (n / fps) if fps else 0.0, "loaded_width": int(w), "loaded_height": int(h)}


def _video_from_frames(images, audio, fps):
    from fractions import Fraction
    from comfy_api.input_impl import VideoFromComponents
    from comfy_api.util import VideoComponents
    return VideoFromComponents(VideoComponents(images=images, audio=audio, frame_rate=Fraction(fps).limit_denominator(1000)))


def _vff(buf, start_time=0.0, duration=0.0):
    """VIDEO 출력: 자르기(start_time/duration 위젯)가 없으면 원본 그대로(스트림 복사 저장 가능), 있으면 코어 trim 창."""
    st, du = float(start_time or 0.0), float(duration or 0.0)
    if st <= 0 and du <= 0:
        return _VideoFromFile(buf)
    return _VideoFromFile(buf, start_time=max(0.0, st), duration=du)


class _LazyVideo:
    """실제로 get_components/save_to/as_trimmed 등이 불릴 때만 VIDEO 를 만든다(IMAGE 만 쓸 때 이중 인코딩·버퍼 유지 방지)."""

    def __init__(self, factory):
        self._factory = factory
        self._inner = None

    def _get(self):
        if self._inner is None:
            self._factory, fac = None, self._factory
            self._inner = fac()
        return self._inner

    def __getattr__(self, name):
        return getattr(self._get(), name)


def _load_video_full(source, file, key_id, frame_load_cap=0, skip_first_frames=0, decode_frames=True,
                     owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET, decoder="auto", want_path=False,
                     start_time=0.0, duration=0.0, lazy_video=False) -> dict:
    """복호화는 프로세스 메모리(BytesIO/memfd) 안에서만, 디스크 X. → dict(images, audio, fps, n, video, mask, w, h, info, plain)
    decoder: auto = 코어가 있으면 코어 디코더(코어 LoadVideo 와 같은 프레임), ffmpeg = 자식 프로세스(VHS 식)."""
    if decoder == "core" and not HAS_VIDEO:
        raise RuntimeError("이 ComfyUI 에는 코어 VIDEO 디코더가 없어요(decoder=ffmpeg)")
    anim = media.inner_ext(file) in media.ANIM_EXT
    use_core = HAS_VIDEO and decoder in ("auto", "core")
    fd = vault.open_enc_file(_source(source), file)
    r = {"video": None, "audio": None, "plain": None}
    try:
        key = load_key(key_id)
        if anim or not decode_frames or use_core:
            buf = io.BytesIO()
            lfme.unseal_file_to(fd, buf, key, owner, asset)
            _check_video_magic(buf, file)
            buf.seek(0)
            r["plain"] = buf
            if anim:
                images, mask, fps = _decode_anim(buf, frame_load_cap, skip_first_frames)
                if start_time or duration:
                    images, _, fps = _cut_av(images, None, fps, start_time, duration)
                    mask = mask[:images.shape[0]] if mask is not None else mask
                n, h, w = images.shape[0], images.shape[1], images.shape[2]
                r.update(images=images, mask=mask, fps=fps, n=n, w=w, h=h, info=_video_info(fps, n + int(skip_first_frames), w, h, fps, n, w, h))
                if HAS_VIDEO:
                    r["video"] = _video_from_frames(images, None, fps)
                return r
            if not HAS_VIDEO:
                raise RuntimeError("이 ComfyUI 에는 VIDEO 타입이 없어요(decode_frames 를 켜세요)")
            meta = _core_meta(buf, file)
            if not decode_frames:
                r["video"] = _vff(buf, start_time, duration)
                w, h, fps, est = meta
                r.update(images=torch.zeros((1, 1, 1, 3)), mask=torch.zeros((1, 64, 64)), fps=fps, n=0, w=w, h=h,
                         info=_video_info(fps, est, w, h, fps, 0, w, h))
                return r
            images, audio, fps, n, alpha = decode_video_core(buf, file, frame_load_cap, skip_first_frames, meta,
                                                            start_time=start_time, duration=duration)
            src = meta
            if HAS_VIDEO and lazy_video:
                r["video"] = _LazyVideo(lambda i=images, a=audio, f=fps: _video_from_frames(i, a, f))
                if not want_path:
                    r["plain"] = None
            elif HAS_VIDEO:
                r["video"] = _vff(buf, start_time, duration)
        else:
            with vault.decrypt_fd_to_mem(fd, key, owner, asset) as m:
                images, audio, fps, n = decode_video(m, frame_load_cap, skip_first_frames, start_time=start_time, duration=duration)
                if want_path or (HAS_VIDEO and not lazy_video):
                    b = io.BytesIO(m.read_all())
                    _check_video_magic(b, file)
                    r["plain"] = b
                    r["video"] = _vff(b, start_time, duration) if HAS_VIDEO else None
                elif HAS_VIDEO:
                    r["video"] = _LazyVideo(lambda i=images, a=audio, f=fps: _video_from_frames(i, a, f))
            alpha, src = None, (images.shape[2], images.shape[1], fps, n + int(skip_first_frames))
        h, w = int(images.shape[1]), int(images.shape[2])
        mask = (1.0 - alpha[..., -1]) if alpha is not None else torch.zeros((n, 64, 64), dtype=torch.float32)
        r.update(images=images, audio=audio, fps=fps, n=n, mask=mask, w=w, h=h,
                 info=_video_info(src[2], src[3], src[0], src[1], fps, n, w, h))
        return r
    finally:
        os.close(fd)


def _load_video_any(source, file, key_id, frame_load_cap=0, skip_first_frames=0, decode_frames=True,
                    owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET, decoder="auto",
                    start_time=0.0, duration=0.0):
    """→ (IMAGE, AUDIO, fps, n, VIDEO|None) (배치 로더·벤치마크용 짧은 형태)."""
    r = _load_video_full(source, file, key_id, frame_load_cap, skip_first_frames, decode_frames, owner, asset, decoder,
                         start_time=start_time, duration=duration)
    return r["images"], r["audio"], r["fps"], r["n"], r["video"]


# ---------- 경로 출력(경로를 요구하는 다른 노드용) ----------
_HIDDEN = {"prompt": "PROMPT", "unique_id": "UNIQUE_ID"}


def _out_slot(name: str) -> int:
    return next(i for i, (_, n) in enumerate(_V_OUT) if n == name)


def _linked(prompt, uid, slot: int) -> bool:
    """이 노드의 slot 번째 출력이 프롬프트의 어떤 입력에 연결돼 있는가."""
    if not isinstance(prompt, dict) or uid is None or slot is None:
        return False
    for node in prompt.values():
        for v in (node.get("inputs") or {}).values() if isinstance(node, dict) else ():
            if isinstance(v, list) and len(v) == 2 and str(v[0]) == str(uid) and v[1] == slot:
                return True
    return False


def _norm_decode_frames(val) -> str:
    """auto/on/off. 예전 워크플로의 true/false·0/1 도 받는다. 모르는 값은 auto."""
    if val is True or val in (1, "1", "true", "True", "TRUE", "on", "ON", "On"):
        return "on"
    if val is False or val in (0, "0", "false", "False", "FALSE", "off", "OFF", "Off"):
        return "off"
    return "auto"


def _decode_frames_ok(val) -> bool:
    if val is True or val is False or val in (0, 1, None, ""):
        return True
    return str(val).strip().lower() in {"auto", "on", "off", "true", "false", "1", "0"}


def _should_decode_frames(decode_frames, prompt, unique_id) -> bool:
    """auto(기본): IMAGE/MASK 출력이 연결돼 있을 때만 프레임을 디코딩.
    프롬프트가 없으면(직접 호출·PROMPT 없는 API) 안전하게 디코딩한다."""
    mode = _norm_decode_frames(decode_frames)
    if mode == "on":
        return True
    if mode == "off":
        return False
    if not HAS_VIDEO:
        return True  # VIDEO 출력이 없는 예전 ComfyUI 는 IMAGE 를 만들어야 함
    if not isinstance(prompt, dict) or unique_id is None:
        return True
    return _linked(prompt, unique_id, _out_slot("images")) or _linked(prompt, unique_id, _out_slot("mask"))


def _path_out(plain: io.BytesIO | None, file: str, prompt, uid, slot: int) -> str:
    """연결돼 있을 때만: 평문을 memfd 에 담아 '/proc/<pid>/fd/N' 을 준다. 프롬프트가 끝나면 닫힘(디스크 평문 X)."""
    if not _linked(prompt, uid, slot):
        vault.EXPOSED_NODES.discard(str(uid))
        return ""
    if plain is None:
        raise RuntimeError("경로 출력용 평문이 없어요")
    return vault.expose_bytes(plain.getbuffer(), media.inner_ext(file), uid)


def _changed_or_path(uid, base):
    """지난번에 경로를 낸 노드는 캐시를 쓰지 않고 다시 실행(닫힌 fd 를 다시 주지 않게)."""
    return float("nan") if uid is not None and str(uid) in vault.EXPOSED_NODES else base


def _install_prompt_hook():
    """프롬프트 실행이 끝나면(성공·오류·중단) 경로 출력용 memfd 를 닫는다."""
    try:
        from server import PromptServer
        inst = PromptServer.instance
    except Exception:
        return False
    if getattr(inst, "_lfme_hooked", False):
        return True
    orig = inst.send_sync

    def send_sync(event, data, sid=None):
        if event in ("execution_success", "execution_error", "execution_interrupted", "execution_start"):
            try:
                vault.close_exposed()
            except Exception:
                pass
        if event == "execution_start":
            try:
                vault.purge_temp_encrypted()
            except Exception:
                pass
        if event in ("execution_success", "execution_error", "execution_interrupted"):
            # 미리보기 GET 이 끝나도록 잠시 뒤 정리
            def _later():
                try:
                    vault.purge_temp_encrypted()
                except Exception:
                    pass
            threading.Timer(20.0, _later).start()
        return orig(event, data, sid)
    inst.send_sync = send_sync
    inst._lfme_hooked = True
    return True


PROMPT_HOOK = _install_prompt_hook()

_V_OUT = [("IMAGE", "images"), ("AUDIO", "audio"), ("FLOAT", "fps"), ("INT", "frame_count")] + \
         ([("VIDEO", "video")] if HAS_VIDEO else []) + \
         [("MASK", "mask"), ("INT", "width"), ("INT", "height"), ("VHS_VIDEOINFO", "video_info"), ("STRING", "path")]


class LFMELoadEncryptedVideo:
    @classmethod
    def INPUT_TYPES(cls):
        opt = {"source": _SOURCE, **_CTX}
        if HAS_VIDEO:
            opt["decode_frames"] = (["auto", "on", "off"], {"default": "auto",
                              "tooltip": "auto(기본)=IMAGE/MASK 출력이 연결된 때만 프레임을 디코딩. 연결이 없으면 VIDEO·fps·메타만 만듭니다. on/off 로 강제. 예전 true/false 도 그대로 받습니다."})
            opt["decoder"] = (["auto", "core", "ffmpeg"], {"default": "auto", "advanced": True,
                              "tooltip": "auto/core = ComfyUI 코어 디코더(코어 LoadVideo 와 같은 프레임), ffmpeg = 자식 프로세스 디코딩(VHS 식)"})
        # 옛 워크플로(API/저장본)와 호환: start_time/duration 은 선택 입력이고 위젯 맨 끝에 붙인다(옛 widgets_values 순서 그대로)
        opt["start_time"] = ("FLOAT", {"default": 0.0, "min": 0.0, "max": 1e5, "step": 0.001,
                             "tooltip": "디코딩 시작 시각(초). 앞에서부터 건너뛰어 빠르게 자름(오디오 포함)"})
        opt["duration"] = ("FLOAT", {"default": 0.0, "min": 0.0, "max": 1e5, "step": 0.001,
                           "tooltip": "불러올 길이(초). 0 = 끝까지(메모리 상한·frame_load_cap 안)"})
        return {"required": {
            "file": (_combo_video(),),
            "key_id": (key_ids(),),
            "frame_load_cap": ("INT", {"default": 0, "min": 0, "max": 100000, "tooltip": "0 = 메모리 상한까지 전부(IMAGE 출력만 해당)"}),
            "skip_first_frames": ("INT", {"default": 0, "min": 0, "max": 1000000}),
        }, "optional": opt, "hidden": _HIDDEN}

    RETURN_TYPES = tuple(t for t, _ in _V_OUT)
    RETURN_NAMES = tuple(n for _, n in _V_OUT)
    OUTPUT_TOOLTIPS = tuple({"video": "코어 VIDEO(메모리)", "path": "경로가 필요한 노드용 /proc/<pid>/fd/N (연결됐을 때만, 실행 끝나면 닫힘)",
                             "video_info": "VHS_VIDEOINFO 호환 dict"}.get(n, "") for _, n in _V_OUT)
    FUNCTION = "run"
    CATEGORY = "LFME"

    @classmethod
    def IS_CHANGED(cls, file, key_id, frame_load_cap=0, skip_first_frames=0, start_time=0.0, duration=0.0, source="input", owner=lfme.DEFAULT_OWNER,
                   asset=lfme.DEFAULT_ASSET, decode_frames="auto", decoder="auto", unique_id=None, **kw):
        return _changed_or_path(unique_id, _is_changed(source, file, key_id, frame_load_cap, skip_first_frames, start_time, duration, owner, asset,
                                                       _norm_decode_frames(decode_frames), decoder))

    @classmethod
    def VALIDATE_INPUTS(cls, file, source="input", decode_frames="auto", **kw):
        try:
            _src_path(source, file)
        except (ValueError, TypeError) as e:
            return str(e)
        if not _decode_frames_ok(decode_frames):
            return "decode_frames 는 auto, on, off (또는 예전 true/false) 여야 해요"
        # 예전 워크플로의 true/false 는 콤보 목록에 없어도 허용(이 함수가 있으면 콤보 검사가 건너뛰어짐)
        return True

    def run(self, file, key_id, frame_load_cap=0, skip_first_frames=0, start_time=0.0, duration=0.0, source="input", owner=lfme.DEFAULT_OWNER,
            asset=lfme.DEFAULT_ASSET, decode_frames="auto", decoder="auto", prompt=None, unique_id=None):
        slot = len(_V_OUT) - 1
        want = _should_decode_frames(decode_frames, prompt, unique_id)
        # IMAGE 만 연결된 그래프: VIDEO 는 지연 생성(이미 디코딩한 프레임으로), 원본 버퍼를 이중으로 붙잡지 않음
        lazy = bool(want and HAS_VIDEO and isinstance(prompt, dict) and unique_id is not None
                    and not _linked(prompt, unique_id, _out_slot("video") if HAS_VIDEO else None))
        r = _load_video_full(source, file, key_id, frame_load_cap, skip_first_frames, want, owner, asset, decoder,
                             want_path=_linked(prompt, unique_id, slot), start_time=start_time, duration=duration,
                             lazy_video=lazy)
        vals = {"images": r["images"], "audio": r["audio"], "fps": r["fps"], "frame_count": r["n"], "video": r["video"],
                "mask": r["mask"], "width": r["w"], "height": r["h"], "video_info": r["info"],
                "path": _path_out(r["plain"], file, prompt, unique_id, slot)}
        return tuple(vals[n] for _, n in _V_OUT)

    def load(self, file, key_id, frame_load_cap=0, skip_first_frames=0, source="input", owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET,
             start_time=0.0, duration=0.0):
        """예전 API(4개 반환). 코드·테스트용. ComfyUI 는 run() 을 부름."""
        return _load_video_file(source, file, key_id, frame_load_cap, skip_first_frames, owner, asset,
                               start_time=start_time, duration=duration)


# ---------- 노드: 사진 ----------
_P_OUT = [("IMAGE", "image"), ("MASK", "mask"), ("INT", "width"), ("INT", "height"), ("STRING", "path")]


class LFMELoadEncryptedPhoto:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "file": (_combo("image"),),
            "key_id": (key_ids(),),
        }, "optional": {"source": _SOURCE, **_CTX,
                        "decoder": (["auto", "pil"], {"default": "auto", "advanced": True,
                                    "tooltip": "auto = 코어 LoadImage 와 같은 디코더(없거나 안 되면 PIL), pil = 늘 PIL"})},
            "hidden": _HIDDEN}

    RETURN_TYPES = tuple(t for t, _ in _P_OUT)
    RETURN_NAMES = tuple(n for _, n in _P_OUT)
    FUNCTION = "run"
    CATEGORY = "LFME"

    @classmethod
    def IS_CHANGED(cls, file, key_id, source="input", owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET, decoder="auto",
                   unique_id=None, **kw):
        return _changed_or_path(unique_id, _is_changed(source, file, key_id, owner, asset, decoder))

    VALIDATE_INPUTS = LFMELoadEncryptedVideo.VALIDATE_INPUTS

    def load(self, file, key_id, source="input", owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET, decoder="auto"):
        """예전 API(IMAGE, MASK). ComfyUI 는 run() 을 부름."""
        return _load_photo_file(source, file, key_id, owner, asset, decoder)

    def run(self, file, key_id, source="input", owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET, decoder="auto",
            prompt=None, unique_id=None):
        slot = len(_P_OUT) - 1
        im, mk, plain = _load_photo_file(source, file, key_id, owner, asset, decoder, keep_plain=True)
        try:
            path = _path_out(plain, file, prompt, unique_id, slot)
        finally:
            plain.seek(0); plain.truncate(0)
        return im, mk, int(im.shape[2]), int(im.shape[1]), path


# ---------- 노드: 대량 불러오기 ----------
def select_files(source: str, kind: str, pattern: str = "*", files: str = "", limit: int = MAX_BATCH_FILES) -> list[str]:
    """files(줄마다 상대 경로) 가 있으면 그것, 없으면 pattern(glob, encrypted 기준) 에 맞는 kind 파일."""
    source = _source(source)
    names = [x.strip() for x in (files or "").splitlines() if x.strip() and not x.strip().startswith("#")]
    if names:
        for n in names:
            vault.split_rel(n)
        sel = names
    else:
        pat = (pattern or "*").strip()
        vault.split_rel(pat.replace("*", "x").replace("?", "x").replace("[", "x").replace("]", "x"))
        sel = [e["file"] for e in vault.list_enc(source) if e["kind"] == kind and
               (fnmatch.fnmatchcase(e["file"], pat) or fnmatch.fnmatchcase(os.path.basename(e["file"]), pat))]
    if len(sel) > min(limit, MAX_BATCH_FILES):
        raise ValueError(f"파일이 너무 많아요({len(sel)}개, 상한 {min(limit, MAX_BATCH_FILES)})")
    return sel


def manifest_json(entries: list[tuple[str, str]]) -> str:
    """비상 복호화 CLI(tools/lfme_recover.py --manifest) 가 받는 목록. 파일 이름만(평문·키 없음)."""
    return json.dumps({"lfme_manifest": 1, "files": [{"type": t, "file": f} for t, f in entries]}, ensure_ascii=False, indent=1)



def _manifest_dir() -> str:
    """output/ 밖(코어 /view 가 서빙하지 않음). LFME_MANIFEST_DIR 또는 Comfy 루트/lfme-manifests."""
    env = os.environ.get("LFME_MANIFEST_DIR")
    if env:
        return env
    root = os.path.dirname(os.path.abspath(folder_paths.get_output_directory()))
    return os.path.join(root, "lfme-manifests")


class LFMELoadEncryptedBatch:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "source": (["output", "input"], {"default": "output"}),
            "kind": (["image", "video"], {"default": "image"}),
            "pattern": ("STRING", {"default": "*", "tooltip": "encrypted 기준 glob. 예: lfme_*.png.lfme, image/*"}),
            "key_id": (key_ids(),),
            "max_files": ("INT", {"default": 64, "min": 1, "max": MAX_BATCH_FILES}),
        }, "optional": {
            "files": ("STRING", {"default": "", "multiline": True, "tooltip": "줄마다 파일 하나(있으면 pattern 무시)"}),
            "frame_load_cap": ("INT", {"default": 0, "min": 0, "max": 100000}),
            "export_manifest": ("BOOLEAN", {"default": False, "tooltip": "output/ 밖의 lfme-manifests/ 에 비상 복호화용 목록(JSON) 저장(코어 /view 로 안 열림)"}),
            **_CTX}}

    RETURN_TYPES = ("IMAGE", "MASK", "AUDIO", "FLOAT", "STRING", "STRING")
    RETURN_NAMES = ("images", "masks", "audio", "fps", "files", "manifest")
    OUTPUT_IS_LIST = (True, True, True, True, True, False)
    FUNCTION = "load"
    OUTPUT_NODE = True
    CATEGORY = "LFME"

    @classmethod
    def IS_CHANGED(cls, source, kind, pattern, key_id, max_files, files="", frame_load_cap=0, export_manifest=False, **kw):
        try:
            sel = select_files(source, kind, pattern, files, max_files)
            return "|".join(str(_is_changed(source, f, key_id, frame_load_cap)) for f in sel) + str(export_manifest)
        except Exception:
            return float("nan")

    def load(self, source, kind, pattern, key_id, max_files, files="", frame_load_cap=0, export_manifest=False,
             owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET):
        sel = select_files(source, kind, pattern, files, max_files)
        if not sel:
            raise ValueError("고른 파일이 없어요")
        ims, mks, aus, fpss = [], [], [], []
        for f in sel:
            if kind == "image":
                im, mk = _load_photo_file(source, f, key_id, owner, asset)
                ims.append(im); mks.append(mk); aus.append(None); fpss.append(0.0)
            else:
                r = _load_video_full(source, f, key_id, frame_load_cap, 0, True, owner, asset)
                ims.append(r["images"]); mks.append(r["mask"]); aus.append(r["audio"]); fpss.append(r["fps"])
        man = manifest_json([(source, f) for f in sel])
        ui = {"lfme_manifest": [man]}
        if export_manifest:
            d = _manifest_dir()
            os.makedirs(d, mode=0o700, exist_ok=True)
            p = os.path.join(d, _next_name(d, "manifest", ".json"))
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(man)
            ui["lfme_manifest_file"] = [p]
        return {"ui": ui, "result": (ims, mks, aus, fpss, sel, man)}


# ---------- 저장 공통 ----------
def _next_name(d: str, prefix: str, ext: str) -> str:
    rx = re.compile(rf"^{re.escape(prefix)}_(\d{{5,}}){re.escape(ext)}$")
    top = 0
    for n in os.listdir(d):
        mm = rx.match(n)
        if mm:
            top = max(top, int(mm.group(1)))
    return f"{prefix}_{top + 1:05d}{ext}"


def _check_prefix(p):
    """저장 이름 앞부분. 영문·숫자·한글·공백·이모지 등 허용, 경로 구분자·제어문자·숨김(앞의 점)·'..' 는 거부. NFC 로 맞춘다."""
    if not isinstance(p, str):
        raise ValueError("filename_prefix 는 문자열이어야 해요")
    q = unicodedata.normalize("NFC", p).strip()
    if (not q or len(q.encode()) > 180 or q.startswith(".") or ".." in q or "/" in q or "\\" in q
            or media._CTRL_RE.search(q)):
        raise ValueError("filename_prefix 에 경로 구분자(/ \\), 제어문자, 앞의 점, '..' 는 쓸 수 없어요(200바이트 안)")
    q = media._INVISIBLE_RE.sub("_", q)          # X-I2: 눈에 안 보이는 글자(ZWSP·ZWJ·BOM·줄/문단 구분자)는 파일 이름처럼 '_' 로(거부 검사는 그 전에)
    if q.startswith("."):
        raise ValueError("filename_prefix 에 경로 구분자(/ \\), 제어문자, 앞의 점, '..' 는 쓸 수 없어요(200바이트 안)")
    return q


def _save_sealed(src, size: int, prefix: str, ext: str, key, owner, asset, dest: str = "output") -> str:
    """평문(src.read) → <dest>/encrypted/<prefix>_NNNNN<ext>.lfme (0600, 덮어쓰기 없음). 반환 = 'encrypted/이름'."""
    if dest not in ("output", "temp"):
        raise ValueError("dest 는 output 또는 temp")
    efd = vault.open_enc_dir(dest, create=True)
    try:
        tmp = vault.TMP_PREFIX + os.urandom(8).hex()
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=efd)
        try:
            with os.fdopen(fd, "wb") as f:
                for x in lfme.seal_iter(src, size, key, owner, asset):
                    f.write(x)
                f.flush()
                os.fsync(f.fileno())
            outdir = os.path.join(os.path.realpath(vault.root_of(dest)), OUT_SUB)
            os.makedirs(outdir, mode=0o700, exist_ok=True)
            for _ in range(1000):
                name = _next_name(outdir, prefix, ext + ".lfme")
                try:
                    os.link(tmp, name, src_dir_fd=efd, dst_dir_fd=efd, follow_symlinks=False)
                    break
                except FileExistsError:
                    continue
            else:
                raise RuntimeError("저장 이름을 정할 수 없어요")
            os.unlink(tmp, dir_fd=efd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=efd)
            except OSError:
                pass
            raise
    finally:
        os.close(efd)
    if dest == "output":
        events.changed("output")
        from . import dedup
        try:                                   # 같은 내용 찾기 색인(저장 결과도). 실패해도 저장은 그대로.
            if hasattr(src, "seek"):
                pos = src.tell(); src.seek(0)
                h = dedup.hmac_bytes(dedup.dedup_key(key), src.read())
                src.seek(pos)
                dedup.record("output", os.path.basename(name), h, size)
        except Exception:
            pass
    return f"{OUT_SUB}/{name}"


def _ui_temp(rel: str, kind: str):
    return [{"type": "temp", "file": rel[len(OUT_SUB) + 1:] if rel.startswith(OUT_SUB + "/") else rel, "kind": kind}]


# ---------- 노드: 영상 암호화 저장 ----------
def _fill(args, crf):
    q = str(max(1, min(100, 100 - int(crf))))
    return [x.replace("{crf}", str(int(crf))).replace("{q}", q) for x in args]


def encode_frames(images, fps, fmt: str, crf=19, audio=None) -> MemFile:
    """IMAGE(+AUDIO) → media.VIDEO_OUT[fmt] 컨테이너(memfd). 포맷별 분기 없이 표 한 줄로 명령을 만든다."""
    spec = media.VIDEO_OUT[fmt]
    enc = spec["v"][spec["v"].index("-c:v") + 1]
    if enc != "gif" and not _has_encoder(enc):
        raise RuntimeError(f"이 ffmpeg 에 {enc} 인코더가 없어요(format={fmt})")
    if images.ndim != 4 or images.shape[-1] < 3:
        raise ValueError("IMAGE 모양이 [N,H,W,3] 이 아니에요")
    n, h, w = int(images.shape[0]), int(images.shape[1]), int(images.shape[2])
    out, am = MemFile("lfme-out"), MemFile("lfme-aud")
    try:
        fds = [out.fd]
        cmd = [_ffmpeg(), "-v", "error", "-y", "-nostdin", "-protocol_whitelist", "pipe,file",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", f"{float(fps):.6f}", "-i", "pipe:0"]
        has_audio = False
        if spec["a"] and isinstance(audio, dict) and audio.get("waveform") is not None:
            wf = audio["waveform"]
            wf = wf[0] if wf.ndim == 3 else wf
            if wf.numel() > 0:
                am.write(wf.detach().float().cpu().numpy().T.astype(np.float32).tobytes())
                cmd += ["-f", "f32le", "-ar", str(int(audio["sample_rate"])), "-ac", str(int(wf.shape[0])), "-i", am.path]
                fds.append(am.fd)
                has_audio = True
        cmd += ["-map", "0:v:0"] + (["-map", "1:a:0", *spec["a"], "-shortest"] if has_audio else [])
        vf = (["pad=ceil(iw/2)*2:ceil(ih/2)*2"] if spec["pix"] == "yuv420p" else []) + ([spec["vf"]] if spec.get("vf") else [])
        if vf:
            cmd += ["-vf", ",".join(vf)]
        cmd += (["-pix_fmt", spec["pix"]] if spec["pix"] else []) + _fill(spec["v"], crf)
        cmd += ["-map_metadata", "-1", *spec["x"], "-f", spec["mux"], out.path]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=tuple(fds), env=_child_env())
        errbuf = []
        t = threading.Thread(target=lambda: errbuf.append(p.stderr.read()), daemon=True)
        t.start()
        try:
            for i in range(0, n, 32):
                # 예전과 같은 반올림(clamp → ×255 → round). 중간 텐서를 제자리에서 고치고 tobytes() 복사 없이 넘겨 변환 시간을 줄임.
                fr = images[i:i + 32, :, :, :3].clamp(0, 1).mul_(255.0).round_().to(torch.uint8).cpu().numpy()
                p.stdin.write(memoryview(np.ascontiguousarray(fr)).cast("B"))
        except BrokenPipeError:
            pass
        finally:
            try:
                p.stdin.close()
            except BrokenPipeError:
                pass
            p.wait()
            t.join(5)
        if p.returncode != 0 or out.size() == 0:
            raise RuntimeError(f"영상 인코딩 실패({fmt}): {_err(errbuf[0] if errbuf else b'')}")
        return out
    except BaseException:
        out.close()
        raise
    finally:
        am.close()


def _ui_for(rel):
    return {"ui": {"lfme": [{"type": "output", "file": rel[len(OUT_SUB) + 1:], "kind": media.kind_of_name(rel) or "video"}],
                   "lfme_files": [rel]}, "result": (rel,)}


class LFMESaveVideoEncrypted:
    @classmethod
    def INPUT_TYPES(cls):
        opt = {"images": ("IMAGE", {"tooltip": "IMAGE+AUDIO+fps 로 저장(또는 아래 video)"}), "audio": ("AUDIO",)}
        if HAS_VIDEO:
            opt["video"] = ("VIDEO", {"tooltip": "코어 VIDEO 입력. images 가 비어 있으면 이것을 저장(mp4/mov 는 가능하면 재인코딩 없이)"})
        opt["format"] = (list(media.VIDEO_OUT), {"default": "mp4", "tooltip": "mp4(h264)·mp4-h265·webm(vp9)·mov·gif·webp(움직이는). gif/webp 는 소리 없음"})
        return {"required": {
            "fps": ("FLOAT", {"default": 24.0, "min": 0.01, "max": 240.0, "step": 0.01}),
            "filename_prefix": ("STRING", {"default": "lfme"}),
            "crf": ("INT", {"default": 19, "min": 0, "max": 51, "tooltip": "낮을수록 고화질. webp 는 품질 100-crf"}),
            "key_id": (key_ids(),),
        }, "optional": {**opt, **_CTX}}

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("file",)
    FUNCTION = "save"
    OUTPUT_NODE = True
    CATEGORY = "LFME"

    def save(self, images=None, fps=24.0, filename_prefix="lfme", crf=19, key_id="default", audio=None,
             owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET, video=None, format="mp4"):
        filename_prefix = _check_prefix(filename_prefix)
        if format not in media.VIDEO_OUT:
            raise ValueError("format 은 " + "/".join(media.VIDEO_OUT))
        key = load_key(key_id)
        lfme.info(owner, asset)
        ext = "." + media.VIDEO_OUT[format]["ext"]
        if images is None and video is not None:
            if format in ("mp4", "mov"):
                return self._save_video_obj(video, filename_prefix, key, owner, asset, format)
            c = video.get_components()            # 다른 포맷: 프레임으로 풀어서 다시 인코딩
            images, fps = c.images, float(c.frame_rate)
            audio = dict(c.audio) if c.audio is not None and audio is None else audio
        if images is None:
            raise ValueError("images 또는 video 중 하나를 연결하세요")
        out = encode_frames(images, fps, format, crf, audio)
        try:
            with out.reader() as src:
                rel = _save_sealed(src, out.size(), filename_prefix, ext, key, owner, asset)
        finally:
            out.close()
        return _ui_for(rel)


def _save_video_obj(self, video, prefix, key, owner, asset, format="mp4"):
    """코어 VIDEO → mp4/mov(BytesIO, 가능하면 스트림 복사) → 암호화 저장. 평문은 메모리에만."""
    buf = io.BytesIO()
    cont = {"mp4": "MP4", "mov": "MOV"}.get(format, "MP4")
    try:
        video.save_to(buf, format=getattr(_VideoContainer, cont, _VideoContainer.MP4)) if _VideoContainer is not None else video.save_to(buf)
    except TypeError:
        video.save_to(buf)
    size = buf.tell()
    buf.seek(0)
    try:
        rel = _save_sealed(buf, size, prefix, "." + media.VIDEO_OUT[format]["ext"], key, owner, asset)
    finally:
        buf.seek(0); buf.truncate(0)
    return _ui_for(rel)


LFMESaveVideoEncrypted._save_video_obj = _save_video_obj


# ---------- 노드: 사진 암호화 저장 ----------
class LFMESavePhotoEncrypted:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "images": ("IMAGE",),
            "filename_prefix": ("STRING", {"default": "lfme"}),
            "format": (["png", "webp", "jpg"], {"default": "png"}),
            "quality": ("INT", {"default": 95, "min": 1, "max": 100, "tooltip": "webp/jpg 품질(png 는 무손실)"}),
            "key_id": (key_ids(),),
        }, "optional": {"mask": ("MASK", {"tooltip": "있으면 png/webp 알파로 넣음(1=투명, LoadImage 와 같은 뜻)"}), **_CTX}}

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("files",)
    FUNCTION = "save"
    OUTPUT_NODE = True
    CATEGORY = "LFME"

    def save(self, images, filename_prefix, format, quality, key_id, mask=None, owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET):
        from PIL import Image
        filename_prefix = _check_prefix(filename_prefix)
        if format not in ("png", "webp", "jpg"):
            raise ValueError("format 은 png/webp/jpg")
        key = load_key(key_id)
        lfme.info(owner, asset)
        if images.ndim != 4 or images.shape[-1] < 3:
            raise ValueError("IMAGE 모양이 [N,H,W,3] 이 아니에요")
        rels, ui = [], []
        for i in range(int(images.shape[0])):
            arr = (images[i, :, :, :3].clamp(0, 1) * 255.0).round().to(torch.uint8).cpu().numpy()
            im = Image.fromarray(arr, "RGB")
            if mask is not None and format != "jpg":
                mk = mask[min(i, mask.shape[0] - 1)] if mask.ndim == 3 else mask
                if tuple(mk.shape) == arr.shape[:2]:
                    a = ((1.0 - mk.clamp(0, 1)) * 255.0).round().to(torch.uint8).cpu().numpy()
                    im.putalpha(Image.fromarray(a, "L"))
            buf = io.BytesIO()
            # 메타데이터 없음: pnginfo·exif·icc 를 넘기지 않는다(워크플로·프롬프트 안 들어감)
            if format == "png":
                im.save(buf, "PNG", compress_level=4)
            elif format == "webp":
                im.save(buf, "WEBP", quality=int(quality), method=4)
            else:
                im.save(buf, "JPEG", quality=int(quality), optimize=False)
            size = buf.tell()
            buf.seek(0)
            try:
                rel = _save_sealed(buf, size, filename_prefix, "." + format, key, owner, asset)
            finally:
                buf.seek(0); buf.truncate(0)
            rels.append(rel)
            ui.append({"type": "output", "file": rel[len(OUT_SUB) + 1:], "kind": "image"})
        return {"ui": {"lfme": ui, "lfme_files": rels}, "result": ("\n".join(rels),)}


# ---------- 노드: 대량 업로드 → 암호화 ----------
class LFMEUploadBatch:
    """웹 위젯이 /lfme/upload 로 여러 파일을 올림 → 서버 메모리(memfd)에만 잠시 보관 → staged 에 표(token) 목록."""

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"staged": ("STRING", {"default": "[]", "tooltip": "위젯이 채움(업로드 표 목록). 직접 고치지 않음"})}}

    RETURN_TYPES = ("LFME_UPLOADS",)
    RETURN_NAMES = ("uploads",)
    FUNCTION = "run"
    CATEGORY = "LFME"

    @classmethod
    def IS_CHANGED(cls, staged):
        return staged

    def run(self, staged):
        try:
            toks = json.loads(staged or "[]")
        except ValueError:
            raise ValueError("staged 값이 올바르지 않아요") from None
        if not isinstance(toks, list) or not all(isinstance(t, str) for t in toks):
            raise ValueError("staged 값이 올바르지 않아요")
        return (toks,)


class LFMEEncryptUploads:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "uploads": ("LFME_UPLOADS",),
            "key_id": (key_ids(),),
            "name_mode": (["keep", "random"], {"default": "keep", "tooltip": "random = 파일 이름을 무작위로(이름에 개인정보가 있을 때)"}),
        }}

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("files",)
    FUNCTION = "run"
    OUTPUT_NODE = True
    CATEGORY = "LFME"

    def run(self, uploads, key_id, name_mode="keep"):
        key = load_key(key_id)
        STAGE.sweep()
        missing = [t for t in uploads if STAGE.peek(t) is None]
        if missing:
            raise RuntimeError(f"업로드 {len(missing)}개가 만료됐거나 이미 암호화됐어요. 다시 올려 주세요")
        rels = []
        for t in uploads:
            v = STAGE.take(t)
            if v is None:
                continue
            mem, name, kind = v[0], v[1], v[2]
            try:
                rels.append(vault.store_upload(mem, name, kind, key, name_mode))
            finally:
                mem.close()
        return {"ui": {"lfme_encrypted": rels, "lfme_consumed": list(uploads)}, "result": ("\n".join(rels),)}




# ---------- 코어 Create/Preview 대체: 평문 temp 없음 ----------
def _preview_image_sealed(images, key, owner, asset, prefix="preview"):
    from PIL import Image
    rels, ui = [], []
    n = int(images.shape[0])
    for i in range(n):
        arr = (images[i, :, :, :3].clamp(0, 1) * 255.0).round().to(torch.uint8).cpu().numpy()
        im = Image.fromarray(arr, "RGB")
        buf = io.BytesIO()
        im.save(buf, "PNG", compress_level=1)
        size = buf.tell(); buf.seek(0)
        try:
            rel = _save_sealed(buf, size, prefix, ".png", key, owner, asset, dest="temp")
        finally:
            buf.seek(0); buf.truncate(0)
        rels.append(rel)
        ui.extend(_ui_temp(rel, "image"))
    return rels, ui


def _prev_tag(key, owner, asset):
    return (getattr(key, "kid", "default"), owner, asset)


def _preview_video_sealed(video, key, owner, asset, prefix="preview", format="mp4"):
    """같은 VIDEO 에 대한 미리보기는 한 번만 인코딩한다(Create Video 가 만든 것을 Preview Video 가 재사용).
    키·owner·asset 이 같고 temp 의 .lfme 가 아직 있을 때만."""
    tag = _prev_tag(key, owner, asset)
    old = getattr(video, "_lfme_prev", None)
    if old and old[1] == tag and prefix == "preview":
        try:
            if os.path.isfile(os.path.join(os.path.realpath(vault.root_of("temp")), old[0])):
                return old[0]
        except Exception:
            pass
    rel = _preview_video_sealed_new(video, key, owner, asset, prefix, format)
    try:
        video._lfme_prev = (rel, tag)
    except Exception:
        pass
    return rel


def _preview_video_sealed_new(video, key, owner, asset, prefix="preview", format="mp4"):
    buf = io.BytesIO()
    try:
        if _VideoContainer is not None:
            try:
                video.save_to(buf, format=getattr(_VideoContainer, "MP4", _VideoContainer))
            except TypeError:
                video.save_to(buf)
        else:
            video.save_to(buf)
    except Exception:
        c = video.get_components()
        out = encode_frames(c.images, float(c.frame_rate), format, 23, dict(c.audio) if c.audio is not None else None)
        try:
            with out.reader() as src:
                rel = _save_sealed(src, out.size(), prefix, ".mp4", key, owner, asset, dest="temp")
        finally:
            out.close()
        return rel
    size = buf.tell(); buf.seek(0)
    try:
        return _save_sealed(buf, size, prefix, ".mp4", key, owner, asset, dest="temp")
    finally:
        buf.seek(0); buf.truncate(0)


def _video_codec_choices():
    opts = ["none", "auto", "h264", "av1", "prores"]
    try:
        from comfy_api.util import VideoCodec
        opts = ["none", *VideoCodec.as_input()]
    except Exception:
        pass
    return opts


class LFMECreateVideo:
    """코어 Create Video 대체: 입출력 동일(images, fps, audio, bit_depth, color_space, chroma_subsampling, codec → VIDEO).
    VIDEO 는 메모리(VideoFromComponents / VideoFromList, 중간 인코딩은 BytesIO·memfd).
    노드 미리보기만 temp/encrypted/*.lfme 로 쓴다."""

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "images": ("IMAGE", {"tooltip": "The images to create a video from."}),
            "fps": ("FLOAT", {"default": 30.0, "min": 1.0, "max": 120.0, "step": 1.0}),
        }, "optional": {
            "audio": ("AUDIO", {"tooltip": "The audio to add to the video."}),
            "bit_depth": (["auto", 8, 10], {"default": "auto",
                          "tooltip": "Auto uses 8-bit for sRGB and 10-bit for HDR. Explicit 8-bit and 10-bit choices are independent of colorspace."}),
            "color_space": (["sRGB", "HDR", "HDR PQ"], {"default": "sRGB",
                            "tooltip": "Colorspace of the input images. HDR selects BT.2020/HLG and HDR PQ selects BT.2020/PQ."}),
            "chroma_subsampling": (["auto", "444", "422", "420", "none"], {"default": "auto",
                                   "tooltip": "444 keeps full color resolution, 422 halves horizontal color resolution, and 420 halves both axes. Auto uses the codec default."}),
            "codec": (_video_codec_choices(), {"default": "none", "advanced": True,
                      "tooltip": "Optionally encode the video immediately. None keeps the images in tensor form; Auto uses H.264."}),
            "key_id": (key_ids(),), **_CTX}}

    RETURN_TYPES = ("VIDEO",) if HAS_VIDEO else ("IMAGE",)
    RETURN_NAMES = ("video",) if HAS_VIDEO else ("images",)
    FUNCTION = "run"
    OUTPUT_NODE = True
    CATEGORY = "LFME"
    DESCRIPTION = "Create Video 대체(입출력 동일). VIDEO 는 메모리만, 미리보기는 암호화해 temp/encrypted 에만 둡니다."

    def run(self, images, fps, audio=None, bit_depth="auto", color_space="sRGB", chroma_subsampling="auto",
            codec="none", key_id="default", owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET):
        if not HAS_VIDEO:
            raise RuntimeError("이 ComfyUI 에 코어 VIDEO 타입이 없어요")
        from fractions import Fraction
        try:
            from comfy_api.input_impl import VideoFromComponents, VideoFromList
        except ImportError:
            from comfy_api.latest._input_impl import VideoFromComponents, VideoFromList
        from comfy_api.util import VideoComponents, VideoCodec
        if bit_depth == "auto":
            bit_depth = 10 if color_space in ("HDR", "HDR PQ") else 8
        chroma = chroma_subsampling if chroma_subsampling in ("444", "422", "420") else None
        video = VideoFromComponents(
            VideoComponents(images=images, audio=audio, frame_rate=Fraction(fps)),
            bit_depth=bit_depth, color_space=color_space, chroma_subsampling=chroma,
        )
        if codec != "none":
            # VideoFromList 는 중간 결과를 BytesIO 에만 둠(디스크 평문 없음)
            video = VideoFromList([video], codec=VideoCodec(codec))
        key = load_key(key_id)
        lfme.info(owner, asset)
        rel = _preview_video_sealed(video, key, owner, asset)
        return {"ui": {"lfme": _ui_temp(rel, "video")}, "result": (video,)}


class LFMEPreviewImage:
    """코어 Preview Image 대체. 미리보기는 temp/encrypted/*.lfme 만, 평문 temp 없음."""

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"images": ("IMAGE",)}, "optional": {"key_id": (key_ids(),), **_CTX}}

    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("images",)
    FUNCTION = "run"
    OUTPUT_NODE = True
    CATEGORY = "LFME"
    DESCRIPTION = "Preview Image 대체: 평문 temp 없이 암호화 미리보기만 보여 줍니다."

    def run(self, images, key_id="default", owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET):
        key = load_key(key_id)
        lfme.info(owner, asset)
        _, ui = _preview_image_sealed(images, key, owner, asset)
        return {"ui": {"lfme": ui}, "result": (images,)}


class LFMEPreviewVideo:
    """코어 Save/Preview Video 의 미리보기 대체. VIDEO 또는 IMAGE(+fps,+audio). 평문 temp 없음."""

    @classmethod
    def INPUT_TYPES(cls):
        opt = {"video": ("VIDEO",), "images": ("IMAGE",), "audio": ("AUDIO",),
               "fps": ("FLOAT", {"default": 30.0, "min": 1.0, "max": 120.0, "step": 1.0}),
               "key_id": (key_ids(),), **_CTX}
        if not HAS_VIDEO:
            opt.pop("video", None)
        return {"required": {}, "optional": opt}

    RETURN_TYPES = ("VIDEO",) if HAS_VIDEO else ()
    RETURN_NAMES = ("video",) if HAS_VIDEO else ()
    FUNCTION = "run"
    OUTPUT_NODE = True
    CATEGORY = "LFME"
    DESCRIPTION = "Preview/Save Video 대체: 미리보기는 암호화해 temp/encrypted 에만 둡니다."

    def run(self, video=None, images=None, audio=None, fps=30.0, key_id="default",
            owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET):
        if video is None:
            if images is None:
                raise ValueError("video 또는 images 를 연결하세요")
            if not HAS_VIDEO:
                raise RuntimeError("이 ComfyUI 에 코어 VIDEO 타입이 없어요")
            from fractions import Fraction
            from comfy_api.input_impl import VideoFromComponents
            from comfy_api.util import VideoComponents
            video = VideoFromComponents(VideoComponents(images=images, audio=audio, frame_rate=Fraction(float(fps)).limit_denominator(1000)))
        key = load_key(key_id)
        lfme.info(owner, asset)
        rel = _preview_video_sealed(video, key, owner, asset)
        return {"ui": {"lfme": _ui_temp(rel, "video")}, "result": (video,) if HAS_VIDEO else ()}


class LFMELoadImageGallery(LFMELoadEncryptedPhoto):
    """기존 Load encrypted photo 와 같은 입출력. 노드 안 썸네일 격자로 고른다(JS). 평문 썸네일 파일 없음."""
    DESCRIPTION = "암호화 사진 썸네일 격자. 출력은 Load encrypted photo 와 같습니다. 업로드는 /lfme/upload 로만(코어 /upload/image 안 씀)."


class LFMELoadVideoGallery(LFMELoadEncryptedVideo):
    """기존 Load encrypted video 와 같은 입출력. 첫 프레임 썸네일+길이. 평문 썸네일 파일 없음."""
    DESCRIPTION = "암호화 영상 썸네일 격자(첫 프레임+길이). 출력은 Load encrypted video 와 같습니다. 업로드는 /lfme/upload 로만."


NODE_CLASS_MAPPINGS = {
    "LFMELoadEncryptedVideo": LFMELoadEncryptedVideo,
    "LFMELoadEncryptedPhoto": LFMELoadEncryptedPhoto,
    "LFMELoadImageGallery": LFMELoadImageGallery,
    "LFMELoadVideoGallery": LFMELoadVideoGallery,
    "LFMELoadEncryptedBatch": LFMELoadEncryptedBatch,
    "LFMESaveVideoEncrypted": LFMESaveVideoEncrypted,
    "LFMESavePhotoEncrypted": LFMESavePhotoEncrypted,
    "LFMEUploadBatch": LFMEUploadBatch,
    "LFMEEncryptUploads": LFMEEncryptUploads,
    "LFMECreateVideo": LFMECreateVideo,
    "LFMEPreviewImage": LFMEPreviewImage,
    "LFMEPreviewVideo": LFMEPreviewVideo,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "LFMELoadEncryptedVideo": "Load encrypted video (LFMEv2)",
    "LFMELoadEncryptedPhoto": "Load encrypted photo (LFMEv2)",
    "LFMELoadImageGallery": "Load encrypted image (gallery, LFMEv2)",
    "LFMELoadVideoGallery": "Load encrypted video (gallery, LFMEv2)",
    "LFMELoadEncryptedBatch": "Load encrypted batch (LFMEv2)",
    "LFMESaveVideoEncrypted": "Save video (encrypted, LFMEv2)",
    "LFMESavePhotoEncrypted": "Save photo (encrypted, LFMEv2)",
    "LFMEUploadBatch": "Upload files (memory only, LFMEv2)",
    "LFMEEncryptUploads": "Encrypt uploads (LFMEv2)",
    "LFMECreateVideo": "Create Video (LFMEv2)",
    "LFMEPreviewImage": "Preview image (encrypted, LFMEv2)",
    "LFMEPreviewVideo": "Preview video (encrypted, LFMEv2)",
}
