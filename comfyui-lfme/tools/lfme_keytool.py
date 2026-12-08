#!/usr/bin/env python3
"""LFME 키 도구(워크스테이션, root). 키는 systemd-creds 로 암호화해 둔다. 평문 키는 파이프로만 지나간다.

  init     --cred PATH [--with-key auto|tpm2|host] [--mode-file PATH]   새 키 + 복구 문구(24단어)를 터미널에 한 번만 표시
  restore  --cred PATH [--with-key …] [--mode-file PATH]                복구 문구(표준 입력, 화면에 안 보임)로 키를 되살림
  phrase   --cred PATH | --key-dir DIR                                  지금 키의 복구 문구를 터미널에 다시 표시(--cred 는 root, --key-dir 는 로컬 키)
  verify   --cred PATH [--mode-file PATH]                               키를 풀어 지문만 비교(키·문구 출력 없음)
  set-password [--file PATH]                                            보관함 탭 비밀번호(해시만 0600/0640). 키·24단어와 무관.

문구·키·보관함 비밀번호는 로그·argv 에 남기지 않는다. 문구는 /dev/tty 에만 쓴다.
"""
from __future__ import annotations

import argparse
import datetime
import os
import secrets
import subprocess
import sys

sys.dont_write_bytecode = True
from _common import bip39, lfme, read_secret_line  # noqa: E402

CREDS = os.environ.get("LFME_SYSTEMD_CREDS", "systemd-creds")
TTY = os.environ.get("LFME_TTY", "/dev/tty")
WARN = ("※ 이 24단어가 없으면 키를 잃었을 때(OS 재설치·디스크 교체·TPM 초기화) 암호화한 파일을 영영 못 엽니다.\n"
        "   iCloud 키체인(암호 앱 메모), 비밀번호 관리자, 종이 중 하나에 적어 두세요. 사진·스크린샷·채팅으로 보내지 마세요.\n"
        "   tmux·screen·script 녹화·SSH 세션 기록·화면 공유에는 문구가 남습니다. 기록되지 않는 로컬 콘솔에서 하세요.")


def _tty_write(s: str):
    with open(TTY, "w") as t:
        t.write(s)
        t.flush()


def _tty_read(prompt: str) -> str:
    # /dev/tty 는 seek 가 안 되므로 텍스트 모드 "r+" 를 쓰지 않고 쓰기·읽기를 따로 연다.
    _tty_write(prompt)
    with open(TTY, "r", buffering=1) as t:
        return t.readline()


def _mode(with_key: str) -> str:
    if with_key != "auto":
        return with_key
    r = subprocess.run(["systemd-analyze", "has-tpm2"], capture_output=True)
    return "tpm2" if r.returncode == 0 else "host"


def encrypt_to(cred: str, key: bytes, mode: str):
    """키(16진수)를 stdin 파이프로 systemd-creds 에. 기존 파일은 덮지 않고 .bak-시각 으로 옮김."""
    tmp = cred + ".new"
    r = subprocess.run([CREDS, "encrypt", f"--with-key={mode}", "--name=", "-", tmp],
                       input=key.hex().encode(), capture_output=True)
    if r.returncode != 0:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise SystemExit("systemd-creds encrypt 실패: " + r.stderr.decode(errors="replace")[-200:])
    os.chmod(tmp, 0o600)
    if os.path.exists(cred):
        os.rename(cred, cred + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.rename(tmp, cred)


def decrypt_from(cred: str) -> bytes:
    r = subprocess.run([CREDS, "decrypt", "--name=", cred, "-"], capture_output=True)
    if r.returncode != 0:
        raise SystemExit("systemd-creds decrypt 실패(키 모드·TPM·호스트 키가 바뀌었을 수 있음). 복구 문구로 restore 하세요.")
    try:
        return lfme.parse_master(r.stdout)
    finally:
        r = None


def write_mode(path: str | None, mode: str, fp: str, backup: str):
    if not path:
        return
    fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"key-mode={mode}\nfingerprint={fp}\nbackup={backup}\nupdated={datetime.datetime.now().isoformat(timespec='seconds')}\n")
    os.rename(path + ".new", path)
    _mirror_mode(path)


MODE_DEFAULT = "/etc/credstore.encrypted/comfyui-lfme.mode"
MODE_MIRROR = "/var/lib/comfyui-lfme/comfyui-lfme.mode"


def _mirror_mode(path: str):
    """C-L3: 서비스 사용자(comfyui)는 0700 root 인 credstore 를 못 읽으므로, 지문·backup 만 든 사본(0644, 비밀 아님)을 둔다.
    기본 위치(/etc/credstore.encrypted/…)일 때만(또는 LFME_MODE_MIRROR). 실패해도 본 기록에는 영향 없음."""
    dst = os.environ.get("LFME_MODE_MIRROR") or (MODE_MIRROR if os.path.abspath(path) == MODE_DEFAULT else None)
    if not dst or not os.path.isdir(os.path.dirname(dst)):
        return
    try:
        with open(path, "rb") as f:
            data = f.read(4096)
        tmp = dst + ".new"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.rename(tmp, dst)
    except OSError:
        pass


def read_mode(path: str | None) -> dict:
    d = {}
    if path and os.path.exists(path):
        for line in open(path):
            k, _, v = line.strip().partition("=")
            d[k] = v
    return d


def show_phrase(key: bytes) -> bool:
    """문구를 터미널에 보여 주고 무작위 3단어를 다시 입력받아 확인. 화면을 지움. → 확인 여부."""
    words = bip39.to_phrase(key).split()
    lines = "\n".join(f"  {i + 1:2d}. {w:<10}" + ("\n" if i % 4 == 3 else "") for i, w in enumerate(words))
    _tty_write("\n=== LFME 복구 문구(24단어) — 한 번만 보여 줍니다 ===\n" + lines + f"\n지문: {lfme.fingerprint(key)}\n{WARN}\n")
    words_lines = None  # noqa: F841
    ok = False
    idx = sorted(secrets.SystemRandom().sample(range(24), 3))
    for _ in range(3):
        _tty_read("\n적어 두었으면 Enter 를 누르세요(화면이 지워집니다)…")
        _tty_write("\033[3J\033[H\033[2J")
        if all(_tty_read(f"{i + 1}번째 단어: ").strip().lower() == words[i] for i in idx):
            ok = True
            break
        _tty_write("틀렸어요. 다시 보여 줄게요.\n" + lines + "\n")
    _tty_write("\033[3J\033[H\033[2J")
    lines = words = None
    return ok


def cmd_init(a):
    if os.path.exists(a.cred):
        raise SystemExit(f"이미 키가 있어요: {a.cred} (덮어쓰지 않음. 복구는 restore)")
    if not os.path.exists(TTY):
        raise SystemExit("터미널(/dev/tty)에서만 실행하세요(문구를 로그에 남기지 않으려고)")
    mode = _mode(a.with_key)
    key = os.urandom(32)
    while lfme._weak(key):
        key = os.urandom(32)
    encrypt_to(a.cred, key, mode)
    ok = show_phrase(key)
    fp = lfme.fingerprint(key)
    key = None
    write_mode(a.mode_file, mode, fp, "confirmed" if ok else "unconfirmed")
    print(f"key-mode={mode} fingerprint={fp} backup={'confirmed' if ok else 'unconfirmed'}")
    if not ok:
        print("경고: 복구 문구 백업을 확인하지 못했어요. 나중에 `lfme_keytool.py phrase` 로 다시 보고 적어 두세요.", file=sys.stderr)


def cmd_restore(a):
    line = read_secret_line("복구 문구 24단어(화면에 안 보임): ")
    try:
        key = bip39.from_phrase(line)
    except bip39.PhraseError as e:
        raise SystemExit(f"문구 오류: {e}")
    finally:
        line = None
    if lfme._weak(key):
        raise SystemExit("문구로 만든 키가 약해요(예시 문구?)")
    fp = lfme.fingerprint(key)
    old = read_mode(a.mode_file).get("fingerprint")
    if old and old != fp and not a.force:
        raise SystemExit(f"지문이 기록({old})과 달라요(되살린 키 {fp}). 다른 키의 문구일 수 있어요. 맞으면 --force")
    mode = _mode(a.with_key)
    encrypt_to(a.cred, key, mode)
    key = None
    write_mode(a.mode_file, mode, fp, "confirmed")
    print(f"restored key-mode={mode} fingerprint={fp}. ComfyUI 를 다시 시작하세요(큐가 빈 뒤).")


def read_local_key(d: str) -> bytes:
    """로컬 키 폴더(첫 실행 설정)의 lfme.key. 일반 파일·내 소유·0600 일 때만."""
    import stat
    p = os.path.join(d, "lfme.key")
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SystemExit("로컬 키가 일반 파일이 아니에요")
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise SystemExit("로컬 키 권한이 넓거나 내 소유가 아니에요(0600, 내 소유여야 함)")
        raw = os.read(fd, 256)
    finally:
        os.close(fd)
    return lfme.parse_master(raw)


def cmd_phrase(a):
    key = read_local_key(a.key_dir) if getattr(a, "key_dir", None) else decrypt_from(a.cred)
    ok = show_phrase(key)
    if a.mode_file and ok:
        d = read_mode(a.mode_file)
        write_mode(a.mode_file, d.get("key-mode", "?"), lfme.fingerprint(key), "confirmed")
    key = None
    print("backup=" + ("confirmed" if ok else "unconfirmed"))


def cmd_verify(a):
    key = decrypt_from(a.cred)
    fp = lfme.fingerprint(key)
    key = None
    rec = read_mode(a.mode_file)
    print(f"fingerprint={fp} recorded={rec.get('fingerprint', '-')} key-mode={rec.get('key-mode', '-')} backup={rec.get('backup', '-')}")
    if rec.get("fingerprint") and rec["fingerprint"] != fp:
        raise SystemExit("지문 불일치")
    if rec.get("backup") != "confirmed":
        print("경고: 복구 문구 백업이 확인되지 않았어요(`phrase` 로 다시 적어 두세요)", file=sys.stderr)



def cmd_set_password(a):
    """보관함 라우트 비밀번호. 터미널에서 두 번 입력(또는 비-tty 표준 입력 두 줄). 해시만 0600 파일에 저장."""
    import auth as _auth
    path = a.file or _auth.password_path()
    if sys.stdin.isatty() or os.path.exists(os.environ.get("LFME_TTY", "/dev/tty")):
        try:
            import getpass
            p1 = getpass.getpass("보관함 비밀번호(12자 이상 문장형 권장, 키·복구 문구와 다른 것): ")
            p2 = getpass.getpass("한 번 더: ")
        except Exception:
            p1 = read_secret_line("보관함 비밀번호(12자 이상): ")
            p2 = read_secret_line("한 번 더: ")
    else:
        p1 = sys.stdin.readline()
        p2 = sys.stdin.readline()
    p1, p2 = (p1 or "").rstrip("\n"), (p2 or "").rstrip("\n")
    try:
        if p1 != p2:
            raise SystemExit("두 번 입력이 달라요")
        try:
            _auth.write_password_file(path, p1)
        except ValueError as e:                       # 12자 미만·흔한 비밀번호(C-I1). 비밀번호 값은 메시지에 넣지 않음
            raise SystemExit(f"비밀번호를 쓸 수 없어요: {e}")
    finally:
        p1 = p2 = None
    import stat as _st
    print(f"비밀번호 해시를 저장했어요: {path} ({_st.S_IMODE(os.stat(path).st_mode):04o}). 키·복구 문구와는 별개입니다.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    for name in ("init", "restore", "phrase", "verify", "set-password"):
        p = sp.add_parser(name)
        p.add_argument("--cred", default="/etc/credstore.encrypted/comfyui-lfme.key")
        p.add_argument("--mode-file", default="/etc/credstore.encrypted/comfyui-lfme.mode")
        if name in ("init", "restore"):
            p.add_argument("--with-key", default="auto", choices=["auto", "tpm2", "host", "tpm2+host"])
        if name == "restore":
            p.add_argument("--force", action="store_true")
        if name == "phrase":
            p.add_argument("--key-dir", default=None,
                           help="로컬 키 폴더(첫 실행 설정이 만든 곳, 예: ~/.config/comfyui-lfme). 문구는 /dev/tty 에만 표시")
        if name == "set-password":
            p.add_argument("--file", default=os.environ.get("LFME_PASSWORD_FILE") or "/var/lib/comfyui-lfme/route-password")
    a = ap.parse_args(argv)
    {"init": cmd_init, "restore": cmd_restore, "phrase": cmd_phrase, "verify": cmd_verify,
     "set-password": cmd_set_password}[a.cmd](a)


if __name__ == "__main__":
    main()
