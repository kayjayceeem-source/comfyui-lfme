#!/usr/bin/env python3
"""이미 있는 평문 사진·영상(ComfyUI input/, output/)을 LFMEv2 로 암호화해 encrypted/ 로 옮긴다.

기본은 dry-run(목록만). --apply 를 줘야 암호화 → 복호화로 SHA-256 검증 → 원본 삭제.
  input/a/b.png  → input/encrypted/image/a/b.png.lfme   (영상은 video/)
  output/x.mp4   → output/encrypted/x.mp4.lfme
건너뜀: encrypted/, 숨김 파일, 심볼릭 링크, 사진·영상이 아닌 파일, 내용(매직)이 확장자와 안 맞는 파일.
키: $CREDENTIALS_DIRECTORY 의 lfme.key 또는 comfyui-lfme.key (systemd-run 으로 credential 을 넘겨 실행) 또는 --key-file.
--apply 는 키 지문이 mode 파일과 같고 backup=confirmed 일 때만(아니면 --i-understand-key-risk).
주의: 삭제한 원본은 SSD 에서 물리적으로 바로 지워지지 않을 수 있다. input/ 원본을 쓰던 워크플로는 새 노드로 바꿔야 한다.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import stat
import sys

sys.dont_write_bytecode = True
from _common import lfme, media  # noqa: E402

SKIP_DIRS = {"encrypted", "lfme-manifests"}


def _key_paths(a) -> list[str]:
    if a.key_file:
        return [a.key_file]
    d = os.environ.get("CREDENTIALS_DIRECTORY", "/nonexistent")
    return [os.path.join(d, n) for n in ("lfme.key", "comfyui-lfme.key")]


def load_key(a) -> lfme.Key:
    for pth in _key_paths(a):
        try:
            fd = os.open(pth, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                raw = os.read(fd, 256)
            finally:
                os.close(fd)
            return lfme.Key(lfme.parse_master(raw))
        except OSError:
            continue
    raise SystemExit("키를 읽을 수 없어요(README '기존 파일 옮기기'의 systemd-run 명령으로 실행)") from None


DEFAULT_MODE_FILE = "/etc/credstore.encrypted/comfyui-lfme.mode"
MODE_MIRROR = "/var/lib/comfyui-lfme/comfyui-lfme.mode"      # 설치·keytool 이 만드는 읽기용 사본(지문·backup 만, 비밀 아님)


def _read_mode(path: str) -> dict:
    """mode 파일 → 값. 읽을 수 없으면 OSError 를 그대로 던진다(C-L3: 조용히 빈 값으로 만들지 않음)."""
    out = {}
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        text = os.read(fd, 4096).decode()
    finally:
        os.close(fd)
    for line in text.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def check_apply_key(key, a) -> None:
    """--apply 는 기록된 지문과 backup=confirmed 가 필요(B-M2)."""
    if getattr(a, "i_understand_key_risk", False):
        print("경고: --i-understand-key-risk 로 지문·백업 확인을 건너뜁니다.", file=sys.stderr)
        return
    path = a.mode_file or os.environ.get("LFME_MODE_FILE") or DEFAULT_MODE_FILE
    cands = [path] + ([MODE_MIRROR] if os.path.abspath(path) == DEFAULT_MODE_FILE else [])
    mode, errs = None, []
    for c in cands:
        try:
            mode = _read_mode(c)
            path = c
            break
        except OSError as e:
            errs.append(f"{c}: {e.strerror}")
    if mode is None:
        # C-L3: '지문이 달라요' 로 뭉개지 않고 읽기 실패라고 말한다. 서비스 사용자(comfyui)는 /etc/credstore.encrypted(0700 root)를 못 읽는다.
        raise SystemExit("--apply 거부: mode 파일을 읽을 수 없어요(권한·경로: " + "; ".join(errs) + "). "
                         f"서비스 사용자가 읽을 수 있는 사본({MODE_MIRROR}, 설치가 만듦)을 --mode-file 로 주세요. "
                         "원본 영구 손실 위험을 알고도 건너뛰려면 --i-understand-key-risk")
    fp = key.fingerprint()
    if mode.get("fingerprint") != fp:
        raise SystemExit(f"--apply 거부: 키 지문이 mode 파일({path})과 같지 않아요. 백업을 확인한 서비스 키로 실행하거나 --i-understand-key-risk")
    if mode.get("backup") != "confirmed":
        raise SystemExit(f"--apply 거부: mode 파일에 backup=confirmed 가 없어요({path}). 문구를 적어 두었으면 keytool phrase 로 확인하거나 --i-understand-key-risk")


def _fsync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def plan(root: str) -> list[dict]:
    items = []
    for top in ("input", "output"):
        base = os.path.join(root, top)
        if not os.path.isdir(base):
            continue
        for r, dirs, files in os.walk(base):
            rel_dir = os.path.relpath(r, base)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not os.path.islink(os.path.join(r, d))
                             and not (rel_dir == "." and d in SKIP_DIRS))
            for n in sorted(files):
                if n.startswith(".") or n.endswith(".lfme"):
                    continue
                p = os.path.join(r, n)
                st = os.lstat(p)
                if not stat.S_ISREG(st.st_mode):
                    continue
                k = media.kind_of_name(n)
                if not k:
                    continue
                with open(p, "rb") as f:
                    head = f.read(64)
                if media.sniff(head, n) != k:
                    continue
                rel = os.path.relpath(p, base)
                dst = os.path.join(base, "encrypted", k, rel + ".lfme") if top == "input" else \
                    os.path.join(base, "encrypted", rel + ".lfme")
                items.append({"src": p, "dst": dst, "kind": k, "size": st.st_size, "mtime": st.st_mtime_ns})
    return items


class _Hash:
    def __init__(self, f):
        self.f, self.h = f, hashlib.sha256()

    def read(self, n):
        b = self.f.read(n)
        self.h.update(b)
        return b


class _HashOut:
    def __init__(self):
        self.h = hashlib.sha256()

    def write(self, b):
        self.h.update(b)


def migrate_one(it: dict, key) -> str:
    d = os.path.dirname(it["dst"])
    os.makedirs(d, mode=0o700, exist_ok=True)
    fd = lfme.open_ro(it["src"])
    with os.fdopen(fd, "rb") as src:
        st = os.fstat(src.fileno())
        if st.st_size != it["size"] or st.st_mtime_ns != it["mtime"]:
            raise RuntimeError("목록을 만든 뒤 원본이 바뀌었어요")
        tmp = os.path.join(d, ".lfme-tmp-" + secrets.token_hex(8))
        hs = _Hash(src)
        ofd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(ofd, "wb") as f:
                for x in lfme.seal_iter(hs, st.st_size, key):
                    f.write(x)
                f.flush()
                os.fsync(f.fileno())
            final, i = it["dst"], 1
            while True:
                try:
                    os.link(tmp, final)
                    break
                except FileExistsError:
                    stem = it["dst"][:-5]
                    b, dot, ext = stem.rpartition(".")
                    final = (f"{b}_{i}.{ext}" if dot else f"{stem}_{i}") + ".lfme"
                    i += 1
            dirfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)    # B-L3: 원본을 지우기 전 대상 폴더 fsync
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
            os.unlink(tmp)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    chk = _HashOut()
    lfme.unseal_file_to(final, chk, key)
    if chk.h.digest() != hs.h.digest():
        os.unlink(final)
        raise RuntimeError("검증 실패(복호화 결과가 원본과 다름) — 원본은 그대로 둠")
    st2 = os.lstat(it["src"])
    if st2.st_size != it["size"] or st2.st_mtime_ns != it["mtime"]:
        raise RuntimeError("암호화 중 원본이 바뀌었어요 — 원본은 그대로 둠")
    _fsync_dir(d)
    os.unlink(it["src"])
    return final


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True, help="ComfyUI 폴더(input/, output/ 가 있는 곳)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--key-file")
    ap.add_argument("--mode-file", default=os.environ.get("LFME_MODE_FILE") or DEFAULT_MODE_FILE)
    ap.add_argument("--i-understand-key-risk", action="store_true",
                    help="기록된 지문·backup=confirmed 검사를 건너뜀(원본 영구 손실 위험)")
    a = ap.parse_args(argv)
    items = plan(os.path.realpath(a.root))
    total = sum(x["size"] for x in items)
    for x in items:
        print(f"{'옮김' if a.apply else '예정'}: {os.path.relpath(x['src'], a.root)} → {os.path.relpath(x['dst'], a.root)} ({x['size'] >> 10} KB)")
    print(f"{len(items)}개, {total / 1048576:.1f} MB" + ("" if a.apply else " (dry-run: 아무것도 바꾸지 않음. 실행하려면 --apply)"))
    if not a.apply or not items:
        return 0
    key = load_key(a)
    check_apply_key(key, a)
    ok = bad = 0
    for x in items:
        try:
            migrate_one(x, key)
            ok += 1
        except (RuntimeError, OSError, lfme.LFMEError) as e:
            bad += 1
            print(f"실패: {os.path.relpath(x['src'], a.root)}: {e}", file=sys.stderr)
    print(f"암호화·검증·원본 삭제 {ok}개, 실패 {bad}개")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
