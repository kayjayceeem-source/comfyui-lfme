"""rv2: 키 도구(복구 문구), 비상 복호화 CLI, 기존 파일 마이그레이션. 가짜 systemd-creds·테스트 키만."""
from __future__ import annotations
import hashlib, importlib, io, json, os, shutil, stat, subprocess, sys
from pathlib import Path
import pytest
from conftest import FIX, MAN, PKG

TOOLS = PKG / "tools"
PY = sys.executable


def _fake_creds(tmp_path):
    """systemd-creds 흉내: encrypt 는 stdin 을 base64 로 파일에, decrypt 는 되돌림. argv 를 기록."""
    log = tmp_path / "argv.log"
    f = tmp_path / "systemd-creds"
    f.write_text(f"""#!/bin/bash
echo "$@" >> {log}
if [ "$1" = encrypt ]; then base64 > "${{@: -1}}"; else base64 -d < "${{@: -2:1}}"; fi
""")
    f.chmod(0o755)
    return f, log


def _tool(name, args, stdin=b"", env=None):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    e.update(env or {})
    return subprocess.run([PY, str(TOOLS / name), *args], input=stdin, capture_output=True, env=e, timeout=300)


def _dec(creds, cred):
    return subprocess.run([str(creds), "decrypt", "--name=", str(cred), "-"], capture_output=True).stdout


# ---------- keytool ----------
def test_keytool_restore_roundtrip(N, tmp_path):
    import bip39, lfme
    creds, log = _fake_creds(tmp_path)
    key = os.urandom(32)
    phrase = bip39.to_phrase(key)
    cred, modef = tmp_path / "c.key", tmp_path / "c.mode"
    env = {"LFME_SYSTEMD_CREDS": str(creds)}
    args = ["restore", "--cred", str(cred), "--mode-file", str(modef), "--with-key", "host"]
    r = _tool("lfme_keytool.py", args, (phrase + "\n").encode(), env)
    assert r.returncode == 0, r.stderr.decode()
    fp = lfme.fingerprint(key)
    assert fp in r.stdout.decode() and phrase.split()[0] + " " not in (r.stdout + r.stderr).decode()
    assert key.hex() not in log.read_text() and phrase not in log.read_text()            # argv 에 키·문구 없음
    assert (cred.stat().st_mode & 0o777) == 0o600 and key.hex() not in cred.read_text()
    assert f"fingerprint={fp}" in modef.read_text() and "key-mode=host" in modef.read_text()
    assert lfme.parse_master(_dec(creds, cred)) == key                                  # 같은 키로 되살아남
    r = _tool("lfme_keytool.py", ["verify", "--cred", str(cred), "--mode-file", str(modef)], b"", env)
    assert r.returncode == 0 and f"fingerprint={fp}" in r.stdout.decode() and key.hex() not in r.stdout.decode()
    r = _tool("lfme_keytool.py", args, (bip39.to_phrase(os.urandom(32)) + "\n").encode(), env)
    assert r.returncode != 0 and "지문" in r.stderr.decode()                            # 다른 키의 문구 → 거부
    w = phrase.split(); w[5] = "zoo" if w[5] != "zoo" else "abandon"
    r = _tool("lfme_keytool.py", args, (" ".join(w) + "\n").encode(), env)
    assert r.returncode != 0 and ("체크섬" in r.stderr.decode() or "지문" in r.stderr.decode())
    assert not list(tmp_path.glob("c.key.bak-*"))                                       # 실패한 복구는 기존 키를 안 건드림
    assert lfme.parse_master(_dec(creds, cred)) == key
    r = _tool("lfme_keytool.py", args, (phrase + "\n").encode(), env)                    # 같은 문구 재복구 → 백업 1개
    assert r.returncode == 0 and len(list(tmp_path.glob("c.key.bak-*"))) == 1


def test_keytool_init_shows_phrase_on_tty_only(N, tmp_path, monkeypatch):
    sys.path.insert(0, str(TOOLS))
    kt = importlib.import_module("lfme_keytool")
    import bip39, lfme
    creds, log = _fake_creds(tmp_path)
    cred, modef = tmp_path / "i.key", tmp_path / "i.mode"
    monkeypatch.setattr(kt, "CREDS", str(creds))
    tty = tmp_path / "tty"; tty.write_text("")
    monkeypatch.setattr(kt, "TTY", str(tty))
    shown = []
    monkeypatch.setattr(kt, "_tty_write", lambda s: shown.append(s))
    def fake_read(prompt):
        if "번째" in prompt:
            k = lfme.parse_master(_dec(creds, cred))
            return bip39.to_phrase(k).split()[int(prompt.split("번째")[0]) - 1] + "\n"
        return "\n"
    monkeypatch.setattr(kt, "_tty_read", fake_read)
    cap = io.StringIO()
    monkeypatch.setattr(sys, "stdout", cap)
    kt.main(["init", "--cred", str(cred), "--mode-file", str(modef), "--with-key", "host"])
    out = cap.getvalue()
    key = lfme.parse_master(_dec(creds, cred))
    phrase = bip39.to_phrase(key)
    assert all(w in "".join(shown) for w in phrase.split())       # 문구는 tty 로만
    assert phrase.split()[0] + " " not in out and key.hex() not in out and "backup=confirmed" in out
    assert "backup=confirmed" in modef.read_text() and key.hex() not in log.read_text()
    assert "\033[2J" in shown[-1]                                  # 끝나면 화면 지움
    with pytest.raises(SystemExit):
        kt.main(["init", "--cred", str(cred), "--mode-file", str(modef)])     # 이미 있으면 덮지 않음


# ---------- 비상 복호화 ----------
def _enc_tree(tmp_path):
    src = tmp_path / "enc"
    (src / "sub").mkdir(parents=True)
    shutil.copy(FIX / "photo.png.lfme", src / "photo.png.lfme")
    shutil.copy(FIX / "video.mp4.lfme", src / "sub" / "video.mp4.lfme")
    shutil.copy(FIX / "blob-65537.bin.lfme", src / "blob.bin.lfme")
    return src


def _sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def test_recover_with_phrase_and_keyfile(N, tmp_path):
    import bip39, lfme
    key = lfme.parse_master((FIX / "test.key").read_bytes())
    src = _enc_tree(tmp_path)
    out = tmp_path / "out"
    r = _tool("lfme_recover.py", ["--src", str(src), "--out", str(out)], (bip39.to_phrase(key) + "\n").encode())
    assert r.returncode == 0, r.stderr.decode()
    assert _sha(out / "photo.png") == MAN["photo.png.lfme"]["sha256"]
    assert _sha(out / "sub" / "video.mp4") == MAN["video.mp4.lfme"]["sha256"]
    assert _sha(out / "blob.bin") == MAN["blob-65537.bin.lfme"]["sha256"]
    assert stat.S_IMODE(out.stat().st_mode) == 0o700 and stat.S_IMODE((out / "photo.png").stat().st_mode) == 0o600
    assert bip39.to_phrase(key).split()[3] not in (r.stdout + r.stderr).decode()
    r = _tool("lfme_recover.py", ["--src", str(src), "--out", str(out), "--key-file", str(FIX / "test.key")])
    assert r.returncode == 0 and (out / "photo_1.png").exists()                      # 덮어쓰기 없음
    r = _tool("lfme_recover.py", ["--src", str(src), "--out", str(tmp_path / "dry"), "--key-file", str(FIX / "test.key"), "--dry-run"])
    assert r.returncode == 0 and not (tmp_path / "dry").exists()
    r = _tool("lfme_recover.py", ["--src", str(src), "--out", str(tmp_path / "bad")], b"abandon " * 24 + b"\n")
    assert r.returncode != 0
    assert "--phrase" not in (TOOLS / "lfme_recover.py").read_text()                 # 문구를 인자로 받는 길 없음


def test_recover_tampered_leaves_nothing(N, tmp_path):
    src = tmp_path / "t"; src.mkdir()
    x = bytearray((FIX / "blob-65537.bin.lfme").read_bytes()); x[40 + 65536 + 16 + 3] ^= 1
    (src / "bad.bin.lfme").write_bytes(bytes(x))
    shutil.copy(FIX / "photo.jpg.lfme", src / "ok.jpg.lfme")
    out = tmp_path / "o"
    r = _tool("lfme_recover.py", ["--src", str(src), "--out", str(out), "--key-file", str(FIX / "test.key")])
    assert r.returncode == 1 and sorted(os.listdir(out)) == ["ok.jpg"]


def test_recover_manifest(N, tmp_path):
    root = tmp_path / "comfy"
    (root / "output" / "encrypted").mkdir(parents=True)
    (root / "input" / "encrypted" / "image").mkdir(parents=True)
    shutil.copy(FIX / "photo.png.lfme", root / "output" / "encrypted" / "a.png.lfme")
    shutil.copy(FIX / "photo.jpg.lfme", root / "input" / "encrypted" / "image" / "b.jpg.lfme")
    mf = tmp_path / "m.json"; mf.write_text(N.manifest_json([("output", "a.png.lfme"), ("input", "image/b.jpg.lfme")]))
    out = tmp_path / "out"
    kf = ["--key-file", str(FIX / "test.key")]
    r = _tool("lfme_recover.py", ["--manifest", str(mf), "--comfy-root", str(root), "--out", str(out), *kf])
    assert r.returncode == 0, r.stderr.decode()
    assert _sha(out / "output" / "a.png") == MAN["photo.png.lfme"]["sha256"]
    assert _sha(out / "input" / "image" / "b.jpg") == MAN["photo.jpg.lfme"]["sha256"]
    for bad in ('{"lfme_manifest":1,"files":[{"type":"output","file":"../../etc/x"}]}',
                '{"lfme_manifest":1,"files":[{"type":"temp","file":"a"}]}'):
        mf.write_text(bad)
        r = _tool("lfme_recover.py", ["--manifest", str(mf), "--comfy-root", str(root), "--out", str(tmp_path / "x"), *kf])
        assert r.returncode != 0 and not (tmp_path / "x").exists()
    tl = tmp_path / "list.txt"; tl.write_text("# 목록\nphoto.png.lfme\nsub/video.mp4.lfme\n")
    src = _enc_tree(tmp_path)
    r = _tool("lfme_recover.py", ["--manifest", str(tl), "--src", str(src), "--out", str(tmp_path / "o2"), *kf])
    assert r.returncode == 0 and (tmp_path / "o2" / "sub" / "video.mp4").exists()


def test_recover_runs_without_comfyui(N, tmp_path):
    """lfme.py·bip39.py 만으로(torch·numpy·folder_paths·PIL·aiohttp 없이) 돈다."""
    src = _enc_tree(tmp_path)
    code = ("import sys,builtins; real=builtins.__import__\n"
            "def imp(n,*a,**k):\n"
            "    if n.split('.')[0] in ('torch','numpy','folder_paths','PIL','aiohttp','server'): raise ImportError('blocked '+n)\n"
            "    return real(n,*a,**k)\n"
            "builtins.__import__=imp\n"
            f"sys.argv=['x','--src',{str(src)!r},'--out',{str(tmp_path / 'nc')!r},'--key-file',{str(FIX / 'test.key')!r}]\n"
            f"sys.path.insert(0,{str(TOOLS)!r}); import runpy; runpy.run_path({str(TOOLS / 'lfme_recover.py')!r}, run_name='__main__')\n")
    r = subprocess.run([PY, "-c", code], capture_output=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    assert r.returncode == 0, r.stderr.decode()
    assert (tmp_path / "nc" / "photo.png").exists()


# ---------- 마이그레이션 ----------
def test_migrate(N, tmp_path):
    import lfme
    key = lfme.Key(lfme.parse_master((FIX / "test.key").read_bytes()))
    root = tmp_path / "cu"
    (root / "input" / "pose").mkdir(parents=True); (root / "output" / "run1").mkdir(parents=True)
    (root / "input" / "encrypted").mkdir()
    png = lfme.unseal((FIX / "photo.png.lfme").read_bytes(), key)
    mp4 = lfme.unseal((FIX / "video.mp4.lfme").read_bytes(), key)
    (root / "input" / "a.png").write_bytes(png)
    (root / "input" / "pose" / "b.png").write_bytes(png)
    (root / "output" / "run1" / "c.mp4").write_bytes(mp4)
    (root / "input" / "notes.txt").write_text("keep")
    (root / "input" / "fake.png").write_bytes(b"not a png")
    (root / "input" / ".hidden.png").write_bytes(png)
    (root / "input" / "link.png").symlink_to(root / "input" / "a.png")
    (root / "input" / "encrypted" / "x.png").write_bytes(png)                # encrypted 안은 건드리지 않음
    before = sorted(str(p) for p in root.rglob("*"))
    r = _tool("lfme_migrate.py", ["--root", str(root)])
    assert r.returncode == 0 and "3개" in r.stdout.decode() and "dry-run" in r.stdout.decode()
    assert sorted(str(p) for p in root.rglob("*")) == before                 # dry-run 은 아무것도 안 바꿈
    mf = tmp_path / "mig.mode"
    mf.write_text(f"fingerprint={key.fingerprint()}\nbackup=confirmed\n")            # B-M2: 기록된 지문+백업 확인 필요
    r = _tool("lfme_migrate.py", ["--root", str(root), "--apply", "--key-file", str(FIX / "test.key"), "--mode-file", str(mf)])
    assert r.returncode == 0, r.stderr.decode()
    for src, dst, data in (("input/a.png", "input/encrypted/image/a.png.lfme", png),
                           ("input/pose/b.png", "input/encrypted/image/pose/b.png.lfme", png),
                           ("output/run1/c.mp4", "output/encrypted/run1/c.mp4.lfme", mp4)):
        assert not (root / src).exists()
        p = root / dst
        assert lfme.unseal(p.read_bytes(), key) == data and stat.S_IMODE(p.stat().st_mode) == 0o600
    for keep in ("input/notes.txt", "input/fake.png", "input/.hidden.png", "input/encrypted/x.png"):
        assert (root / keep).exists()
    assert (root / "input" / "link.png").is_symlink()
    r = _tool("lfme_migrate.py", ["--root", str(root), "--apply"], env={"CREDENTIALS_DIRECTORY": "/nonexistent"})
    assert r.returncode == 0                                                   # 옮길 것이 없으면 키도 안 읽음
    (root / "input" / "z.png").write_bytes(png)
    r = _tool("lfme_migrate.py", ["--root", str(root), "--apply"], env={"CREDENTIALS_DIRECTORY": "/nonexistent"})
    assert r.returncode != 0 and (root / "input" / "z.png").exists()           # 키 없으면 원본 그대로


def test_install_noswap_dry_run(tmp_path):
    """데모 박스: systemd 에 쓰지 않는 --dry-run 으로 drop-in 내용만 검증."""
    import subprocess, os
    script = Path(__file__).resolve().parents[1] / "install-ws.sh"
    assert script.is_file()
    def run(extra_env):
        env = {**os.environ, **extra_env}
        return subprocess.run(["bash", str(script), "--dry-run", "--shared-user", "--no-swap"],
                              capture_output=True, text=True, env=env)
    r = run({"LFME_CGROUP_V2": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "파일·systemd 에 쓰지 않음" in r.stdout or "dry-run" in r.stdout
    assert "MemorySwapMax=0" in r.stdout
    assert "lfme-noswap.conf" in r.stdout
    assert "[Service]" in r.stdout.split("lfme-noswap.conf:", 1)[1]
    assert "OOM" in r.stdout
    assert "되돌리기" in r.stdout
    r = run({"LFME_CGROUP_V2": "0"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "cgroup v2 가 아니라" in r.stdout
    # v1 경고일 때는 생성될 noswap conf 본문이 없어야 함
    assert "생성될" not in r.stdout.split("cgroup v2 가 아니라")[1] or "MemorySwapMax=0" not in r.stdout.split("경고")[-1].split("되돌리기")[0]
    # --no-swap 없이
    r = subprocess.run(["bash", str(script), "--dry-run", "--shared-user"],
                       capture_output=True, text=True, env={**os.environ, "LFME_CGROUP_V2": "1"})
    assert r.returncode == 0
    assert "lfme-noswap.conf: 없음" in r.stdout
    assert "MemorySwapMax=0" not in r.stdout


def test_install_noswap_conf_function():
    import subprocess
    script = Path(__file__).resolve().parents[1] / "install-ws.sh"
    # 함수만 소스(설치 본문은 --dry-run 으로 안 탐). 스크립트 상단 함수를 추출해 호출.
    bash = r"""
set -euo pipefail
eval "$(sed -n '/^lfme_cgroup_v2()/,/^}/p; /^lfme_noswap_conf()/,/^}/p' "$1")"
LFME_CGROUP_V2=1
body=$(lfme_noswap_conf 1) || exit 11
printf '%s' "$body" | grep -qx 'MemorySwapMax=0'
LFME_CGROUP_V2=0
if lfme_noswap_conf 1; then exit 12; else test $? -eq 2; fi
lfme_noswap_conf 0 && exit 13 || test $? -eq 1
"""
    r = subprocess.run(["bash", "-c", bash, "fn", str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
