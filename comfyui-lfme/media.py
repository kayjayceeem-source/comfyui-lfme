"""파일 종류 판별·이름 정리(순수 함수, ComfyUI 없이 CLI 에서도 씀)."""
from __future__ import annotations

import os
import unicodedata
import re

IMAGE_EXT = {"png", "jpg", "jpeg", "webp", "gif", "heic", "heif", "avif", "bmp"}
VIDEO_EXT = {"mp4", "mov", "m4v", "mkv", "webm", "avi"}
MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif",
        "bmp": "image/bmp", "avif": "image/avif", "heic": "image/heic", "heif": "image/heif",
        "mp4": "video/mp4", "m4v": "video/mp4", "mov": "video/quicktime", "webm": "video/webm",
        "mkv": "video/x-matroska", "avi": "video/x-msvideo"}
ANIM_EXT = {"gif", "webp"}                 # 사진이면서 움직일 수 있음 → 영상 로더도 받는다
VIDEO_IN_EXT = VIDEO_EXT | ANIM_EXT

# 저장 포맷 표(영상). 코드는 이 표 하나로 ffmpeg 명령을 만든다. {crf}/{q} 는 노드 값으로 채움.
_AAC = ["-c:a", "aac", "-b:a", "192k"]
_FAST = ["-movflags", "+faststart"]
VIDEO_OUT = {
    #  이름        확장자   muxer   영상 인코더 인자                                                                 pix_fmt     오디오          추가 인자   필터
    "mp4":      {"ext": "mp4", "mux": "mp4", "v": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "{crf}"], "pix": "yuv420p", "a": _AAC, "x": _FAST},
    "mp4-h265": {"ext": "mp4", "mux": "mp4", "v": ["-c:v", "libx265", "-preset", "medium", "-crf", "{crf}", "-tag:v", "hvc1",
                                                   "-x265-params", "log-level=error"], "pix": "yuv420p", "a": _AAC, "x": _FAST},
    "webm":     {"ext": "webm", "mux": "webm", "v": ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "{crf}", "-row-mt", "1",
                                                     "-deadline", "good", "-cpu-used", "4"], "pix": "yuv420p", "a": ["-c:a", "libopus", "-b:a", "128k"], "x": []},
    "mov":      {"ext": "mov", "mux": "mov", "v": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "{crf}"], "pix": "yuv420p", "a": _AAC, "x": _FAST},
    "gif":      {"ext": "gif", "mux": "gif", "v": ["-c:v", "gif", "-loop", "0"], "pix": None, "a": None, "x": [],
                 "vf": "split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=3"},
    "webp":     {"ext": "webp", "mux": "webp", "v": ["-c:v", "libwebp_anim", "-quality", "{q}", "-loop", "0"], "pix": "yuv420p", "a": None, "x": []},
}
PHOTO_OUT = {"png": ("PNG", {"compress_level": 4}), "jpg": ("JPEG", {"quality": "{q}", "optimize": False}),
             "webp": ("WEBP", {"quality": "{q}", "method": 4})}


def inner_ext(name: str) -> str:
    n = os.path.basename(name)
    if n.endswith(".lfme"):
        n = n[:-5]
    return n.rsplit(".", 1)[-1].lower() if "." in n else ""


def kind_of_name(name: str) -> str | None:
    e = inner_ext(name)
    return "image" if e in IMAGE_EXT else "video" if e in VIDEO_EXT else None


def sniff(head: bytes, name: str) -> str | None:
    """확장자와 내용 앞부분(매직)이 둘 다 맞아야 종류를 정한다."""
    e = inner_ext(name)
    h = head[:64]
    ftyp = h[4:8] == b"ftyp"
    brand = h[8:12]
    if e == "png" and h.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image"
    if e in ("jpg", "jpeg") and h.startswith(b"\xff\xd8\xff"):
        return "image"
    if e == "gif" and h[:6] in (b"GIF87a", b"GIF89a"):
        return "image"
    if e == "webp" and h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        return "image"
    if e == "bmp" and h[:2] == b"BM":
        return "image"
    if e in ("heic", "heif", "avif") and ftyp and brand in (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"avif", b"avis"):
        return "image"
    if e in ("mp4", "mov", "m4v") and (ftyp or h[4:8] in (b"moov", b"mdat", b"wide", b"free")):
        return "video"
    if e in ("mkv", "webm") and h[:4] == b"\x1a\x45\xdf\xa3":
        return "video"
    if e == "avi" and h[:4] == b"RIFF" and h[8:12] == b"AVI ":
        return "video"
    return None


def sniff_video_in(head: bytes, name: str) -> bool:
    """영상 로더가 받는 파일인지: 영상 컨테이너, 또는 gif/webp(움직이는 이미지)."""
    k = sniff(head, name)
    return k == "video" or (k == "image" and inner_ext(name) in ANIM_EXT)


_CTRL_RE = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")   # 경로 검사용(구분자는 split_rel 이 따로)
# 이름에서 막는 글자: 경로 구분자(/ \)·NUL·제어문자(C0/C1)·보이지 않는 방향 바꾸기 글자(파일 이름 위장). 한글·공백·이모지는 그대로.
# 눈에 안 보이는 글자: 형식 문자(ZWSP·ZWJ·BOM 등)·줄/문단 구분자 + 방향 바꾸기 글자. 저장 이름과 노드 저장 접두사가 같이 쓴다.
_INVISIBLE_RE = re.compile("[\u061c\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u2069\ufeff]")
_NAME_BAD = re.compile("[/\\\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u2069\ufeff]")   # W-I2: 눈에 안 보이는 형식 문자(ZWSP·ZWJ·BOM 등)·줄/문단 구분자도 '_' 
NAME_MAX_BYTES = 250          # 디스크 이름 = 이 이름 + ".lfme"(5바이트) → 리눅스 한 칸 255바이트(NAME_MAX) 꽉 채움.
                              # 같은 이름이 겹쳐 "_N" 을 붙일 때는 vault.write_encrypted 가 앞부분을 줄여 255바이트 안에 맞춤.
                              # 임시 파일은 짧은 무작위 이름(.lfme-tmp-<hex>)이라 긴 이름 때문에 ENAMETOOLONG 이 나지 않음.


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _cut_bytes(s: str, n: int) -> str:
    b = s.encode("utf-8")
    return s if len(b) <= n else b[:n].decode("utf-8", "ignore")


def clean_name(name) -> str:
    """업로드·저장 이름 정리: NFC, 경로의 마지막 칸만, 위험 글자는 '_', 앞의 점·공백 제거(숨김 파일 방지), 바이트 길이 상한.
    한글·공백·이모지·특수문자(!@#$%^&()[]{}+=,;'~" 등)는 그대로 둔다. 너무 길면 확장자는 남기고 앞부분을 UTF-8 글자 경계에서 자른다."""
    # 짝 없는 서로게이트(깨진 입력)는 UTF-8 로 쓸 수 없어 U+FFFD 로 바꿈. 보통 이름은 그대로.
    n = nfc(str(name or "").encode("utf-8", "replace").decode("utf-8")).replace("\\", "/").split("/")[-1]
    n = _NAME_BAD.sub("_", n).strip().lstrip("._ ") or "file"
    if "." in n:
        stem, ext = n.rsplit(".", 1)
        ext = _cut_bytes(ext.lower(), 16)
        n = f"{_cut_bytes(stem, NAME_MAX_BYTES - len(ext.encode()) - 1) or 'file'}.{ext}"
    else:
        n = _cut_bytes(n, NAME_MAX_BYTES)
    return n


def safe_name(name: str) -> str:
    return clean_name(name)
