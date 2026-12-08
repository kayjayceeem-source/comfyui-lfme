#!/usr/bin/env python3
"""비상 복호화: ComfyUI 없이 lfme.py 만으로 .lfme 를 지정한 폴더에 평문으로 푼다.

키: --key-file PATH(64자리 16진수 또는 32바이트) 또는 복구 문구 24단어를 '표준 입력'으로(인자로 받지 않음).
대상: --src DIR(하위 폴더까지 *.lfme) 그리고/또는 --manifest FILE(보관함 탭·대량 로드 노드가 내보낸 JSON, 또는 줄마다 경로).
      manifest 의 {type, file} 은 --comfy-root 아래 <type>/encrypted/<file> 로 찾는다. 상대 경로 줄은 --src 기준.
출력: --out DIR 에만 쓴다(0700 폴더, 파일 0600, 덮어쓰기 없음). 검증 실패 파일은 남기지 않는다.

예) printf '%s\n' "$PHRASE" 대신, 터미널에서:  python3 lfme_recover.py --src ./encrypted --out ~/restored
    (문구를 물으면 붙여 넣기. 화면에 안 보임)
"""
from __future__ import annotations

import argparse
import atexit
import signal
import json
import os
import sys

sys.dont_write_bytecode = True
from _common import bip39, lfme, read_secret_line  # noqa: E402


def load_key(a) -> lfme.Key:
    if a.key_file:
        fd = os.open(a.key_file, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            raw = os.read(fd, 256)
        finally:
            os.close(fd)
        return lfme.Key(lfme.parse_master(raw), "file")
    line = read_secret_line("복구 문구 24단어(화면에 안 보임): ")
    try:
        return lfme.Key(bip39.from_phrase(line), "phrase")
    except bip39.PhraseError as e:
        raise SystemExit(f"문구 오류: {e}")
    finally:
        line = None


def collect(a) -> list[tuple[str, str]]:
    """→ [(암호 파일 경로, 출력 상대 경로)]"""
    out = []
    if a.src:
        src = os.path.realpath(a.src)
        for r, dirs, files in os.walk(src):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not os.path.islink(os.path.join(r, d)))
            for n in sorted(files):
                if n.endswith(".lfme") and not n.startswith("."):
                    p = os.path.join(r, n)
                    if not os.path.islink(p):
                        out.append((p, os.path.relpath(p, src)[:-5]))
    if a.manifest:
        txt = open(a.manifest, encoding="utf-8").read()
        try:
            j = json.loads(txt)
        except ValueError:
            j = None
        if isinstance(j, dict) and j.get("lfme_manifest") == 1:
            if not a.comfy_root:
                raise SystemExit("JSON manifest 에는 --comfy-root(ComfyUI 폴더)가 필요해요")
            for x in j.get("files", []):
                t, f = x.get("type"), x.get("file", "")
                if t not in ("input", "output") or not f or f.startswith("/") or ".." in f.split("/"):
                    raise SystemExit(f"manifest 항목이 올바르지 않아요: {t}/{f}")
                p = os.path.join(a.comfy_root, t, "encrypted", f)
                out.append((p, f"{t}/{f[:-5] if f.endswith('.lfme') else f}"))
        else:
            base = os.path.realpath(a.src) if a.src else os.getcwd()
            for line in txt.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                p = line if os.path.isabs(line) else os.path.join(base, line)
                rel = os.path.basename(line) if os.path.isabs(line) else line
                out.append((p, rel[:-5] if rel.endswith(".lfme") else rel))
    seen, res = set(), []
    for p, rel in out:
        if ".." in rel.split("/") or rel.startswith("/"):
            raise SystemExit(f"출력 경로가 올바르지 않아요: {rel}")
        if rel in seen:
            continue
        seen.add(rel)
        res.append((p, rel))
    return res


_TEMPS: set[str] = set()


def _cleanup_temps() -> None:
    for pth in list(_TEMPS):
        try:
            os.unlink(pth)
        except OSError:
            pass
        _TEMPS.discard(pth)


def _on_signal(signum, frame):
    _cleanup_temps()
    raise SystemExit(128 + int(signum))


atexit.register(_cleanup_temps)


def _install_signal_cleanup() -> None:
    for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is None:
            continue
        try:
            signal.signal(sig, _on_signal)
        except Exception:
            pass


def restore_one(p: str, rel: str, out: str, key, owner, asset) -> str:
    dst = os.path.join(out, rel)
    d = os.path.dirname(dst)
    os.makedirs(d, mode=0o700, exist_ok=True)
    stem, dot, ext = os.path.basename(dst).rpartition(".")
    final = dst
    i = 1
    while os.path.lexists(final):
        final = os.path.join(d, f"{stem}_{i}.{ext}" if dot else f"{os.path.basename(dst)}_{i}")
        i += 1
    tmp = os.path.join(d, f".lfme-recover-{os.getpid()}-{i}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    _TEMPS.add(tmp)
    try:
        with os.fdopen(fd, "wb") as f:
            lfme.unseal_file_to(p, f, key, owner, asset)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, final)
        os.unlink(tmp)
        _TEMPS.discard(tmp)
        return final
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        _TEMPS.discard(tmp)
        raise


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src")
    ap.add_argument("--manifest")
    ap.add_argument("--comfy-root")
    ap.add_argument("--out", required=True)
    ap.add_argument("--key-file")
    ap.add_argument("--owner", default=lfme.DEFAULT_OWNER)
    ap.add_argument("--asset", default=lfme.DEFAULT_ASSET)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if not a.src and not a.manifest:
        ap.error("--src 또는 --manifest 가 필요해요")
    items = collect(a)
    if a.dry_run:
        for p, rel in items:
            print(f"{p} -> {os.path.join(a.out, rel)}")
        print(f"{len(items)}개 (dry-run, 아무것도 쓰지 않음)")
        return 0
    key = load_key(a)
    os.makedirs(a.out, mode=0o700, exist_ok=True)
    ok = bad = 0
    for p, rel in items:
        try:
            restore_one(p, rel, a.out, key, a.owner, a.asset)
            ok += 1
        except (lfme.LFMEError, OSError) as e:
            bad += 1
            print(f"실패: {rel}: {e}", file=sys.stderr)
    print(f"복호화 {ok}개, 실패 {bad}개 → {a.out} (평문입니다. 다 쓰면 지우세요)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
