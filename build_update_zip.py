#!/usr/bin/env python3
"""업데이트 zip 만들기: 안에 comfyui-lfme/ 폴더 하나만(시험·venv·로그·fixtures·notes·캐시·키 없음).

받는 쪽:  custom_nodes 에서  unzip -o comfyui-lfme-update-*.zip  →  sudo systemctl restart comfyui
          (예전 install-ws.sh 설치판처럼 custom_nodes/comfyui-lfme 가 /opt 링크면:  sudo unzip -o <zip> -d /opt)
실행:     python3 build_update_zip.py [--out release] [--allow-dirty]
- git 이 추적하는 comfyui-lfme/ 파일만 넣는다(새 파일은 먼저 git add). 아래 EXCLUDE 는 한 번 더 거르는 안전장치.
- 파일 시각은 마지막 커밋 시각으로 고정(같은 커밋 → 같은 zip). 실행 비트(tools/*)는 유지.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = "comfyui-lfme"
EXCLUDE = ("*/__pycache__/*", "*.pyc", "*/tests/*", "*/test_*", "*/tvenv/*", "*/venv/*", "*/.venv/*", "*/logs/*", "*.log",
           "*/fixtures/*", "*/notes/*", "*.key", "*.lfme", "*/.env", "*/.git*", "*.zip")


def git(*a) -> str:
    return subprocess.run(["git", *a], cwd=HERE, check=True, capture_output=True, text=True).stdout


def files() -> list[str]:
    out = [f for f in git("ls-files", "-z", PKG).split("\0") if f]
    return sorted(f for f in out if not any(fnmatch.fnmatch(f, p) for p in EXCLUDE) and os.path.isfile(os.path.join(HERE, f)))


def build(out_dir: str, allow_dirty: bool = False) -> str:
    dirty = git("status", "--porcelain", "--", PKG).strip()
    if dirty and not allow_dirty:
        sys.exit(f"{PKG}/ 에 커밋 안 한 변경이 있어요(먼저 커밋하거나 --allow-dirty):\n{dirty}")
    sha = git("rev-parse", "--short", "HEAD").strip()
    ts = int(git("log", "-1", "--format=%ct").strip())
    dt = time.localtime(ts)[:6]
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{PKG}-update-{time.strftime('%Y%m%d', time.localtime(ts))}-{sha}{'-dirty' if dirty else ''}.zip")
    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in files():
            p = os.path.join(HERE, f)
            zi = zipfile.ZipInfo(f, date_time=dt)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = ((0o755 if os.access(p, os.X_OK) else 0o644) | 0o100000) << 16
            with open(p, "rb") as fh:
                z.writestr(zi, fh.read())
    os.replace(tmp, path)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=os.path.join(HERE, "release"))
    ap.add_argument("--allow-dirty", action="store_true")
    a = ap.parse_args(argv)
    path = build(a.out, a.allow_dirty)
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
    bad = [n for n in names if not n.startswith(PKG + "/")]
    if bad:
        sys.exit(f"zip 안에 {PKG}/ 밖 파일이 있어요: {bad[:5]}")
    h = hashlib.sha256(open(path, "rb").read()).hexdigest()
    print(f"{path}\n파일 {len(names)}개, {os.path.getsize(path)} 바이트, sha256 {h}")


if __name__ == "__main__":
    main()
