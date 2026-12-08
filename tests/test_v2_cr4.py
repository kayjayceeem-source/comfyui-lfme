"""rv4: 해커-도로 rv3 재확인(C-H2/M1/M2/L1~L4/I1~I4, A-I1) 수정 시험. 샌드박스(tmp_path)에서만 돌고 실제 시스템 경로는 건드리지 않는다.
C-H1(비로그인 /prompt 로 평문)은 Kaycee 결정 대기라 여기서 고치지 않는다(시험도 없음)."""
from __future__ import annotations

import io
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import FIX, PKG

ROOT = Path(__file__).resolve().parents[1]
INST = ROOT / "install-ws.sh"
VERIFY = PKG / "tools" / "verify-no-plaintext"
IS_ROOT = os.geteuid() == 0
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40


def _snippet() -> str:
    m = re.search(r"sudo python3 -c '\n(.*?)\n' \"\$OWN\"", INST.read_text(), re.S)
    assert m
    return m.group(1)


def _undo(rec: Path, dry=False, want="", root_override=None):
    return subprocess.run([sys.executable, "-c", _snippet(), str(rec), "1" if dry else "0", want],
                          capture_output=True, text=True, timeout=60)


def _record(cu: Path, rec: Path, legacy=False, skip_links=True):
    fmt = "%U:%G\t%m\t%p\n" if legacy else "%U:%G\t%m\t%y\t%i\t%D\t%p\n"
    args = ["find", "-H", str(cu)] + (["!", "-type", "l"] if skip_links else []) + ["-printf", fmt]
    rec.write_text(subprocess.run(args, capture_output=True, text=True).stdout)


def _mode(p: Path) -> int:
    return stat.S_IMODE(os.lstat(p).st_mode)


# ================= C-H2 / C-M1 / C-L1: install-ws.sh --undo =================
def _sandbox(tmp_path):
    """샌드박스: 가짜 '시스템 python'(밖) + ComfyUI 루트 안의 venv 링크·서비스 폴더."""
    sysd = tmp_path / "fake-usr-bin"; sysd.mkdir()
    sys_py = sysd / "python3.12"; sys_py.write_text("#!/bin/sh\n"); sys_py.chmod(0o755)
    cu = tmp_path / "home" / "accel" / "ComfyUI"
    (cu / "venv" / "bin").mkdir(parents=True)
    (cu / "venv" / "bin" / "python").symlink_to(sys_py)
    (cu / "input").mkdir(); (cu / "temp").mkdir()
    (cu / "main.py").write_text("x"); (cu / "main.py").chmod(0o640)
    (cu / "input" / "a.png").write_text("a")
    return sys_py, cu


def test_cr4_undo_never_follows_symlinks_new_and_legacy_format(tmp_path):
    for legacy in (False, True):
        sys_py, cu = _sandbox(tmp_path / ("l" if legacy else "n")) if (tmp_path / ("l" if legacy else "n")).mkdir() is None else (None, None)
        rec = tmp_path / f"owners-{legacy}.txt"
        _record(cu, rec, legacy=legacy, skip_links=False)       # 예전 기록처럼 링크도 들어 있어도
        (cu / "main.py").chmod(0o600)
        r = _undo(rec)
        assert r.returncode == 0, r.stdout + r.stderr
        assert _mode(sys_py) == 0o755                           # 시스템 python 은 그대로
        assert _mode(cu / "main.py") == 0o640                   # 일반 파일은 되돌림
        assert "링크 1" in r.stdout


def test_cr4_undo_symlink_planted_after_install_is_skipped(tmp_path):
    cu = tmp_path / "ComfyUI"; (cu / "input").mkdir(parents=True)
    f = cu / "input" / "a.png"; f.write_text("x")
    victim = tmp_path / "victim"; victim.write_text("secret"); victim.chmod(0o600)
    rec = tmp_path / "o.txt"; _record(cu, rec)
    f.unlink(); f.symlink_to(victim)                            # 서비스 사용자가 기록 뒤에 바꿔 둠
    r = _undo(rec)
    assert r.returncode == 0 and _mode(victim) == 0o600 and "링크" in r.stdout
    # 폴더를 링크로 바꿔도(경로 중간) 따라가지 않음
    sub = cu / "input"; real = tmp_path / "realdir"; real.mkdir(); (real / "a.png").write_text("z"); (real / "a.png").chmod(0o600)
    (cu / "input" / "b.png").write_text("b"); _record(cu, rec)
    import shutil; shutil.rmtree(sub); sub.symlink_to(real)
    r = _undo(rec)
    assert r.returncode == 0 and _mode(real / "a.png") == 0o600


def test_cr4_undo_checks_inode_type_and_hardlinks(tmp_path):
    cu = tmp_path / "ComfyUI"; cu.mkdir()
    f = cu / "f.txt"; f.write_text("1"); f.chmod(0o640)
    g = cu / "g.txt"; g.write_text("2"); g.chmod(0o640)
    outside = tmp_path / "outside.txt"; outside.write_text("o"); outside.chmod(0o600)
    h = cu / "h.txt"; os.link(outside, h)                       # 밖의 파일과 하드링크
    rec = tmp_path / "o.txt"; _record(cu, rec)
    n = cu / "f.new"; n.write_text("different inode"); n.chmod(0o600); os.replace(n, f)   # 기록 당시와 다른 파일(inode)
    g.chmod(0o600)
    r = _undo(rec)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _mode(f) == 0o600 and "inode" in r.stdout            # 건너뜀
    assert _mode(g) == 0o640                                    # 같은 파일은 되돌림
    assert _mode(outside) == 0o600 and "하드링크" in r.stdout    # 밖 파일 안 바뀜
    # 폴더 ↔ 파일 종류가 바뀐 경우
    d = cu / "dd"; d.mkdir(); _record(cu, rec); d.rmdir(); d.write_text("now a file"); d.chmod(0o600)
    r = _undo(rec)
    assert _mode(d) == 0o600


def test_cr4_undo_refuses_system_or_foreign_root(tmp_path):
    rec = tmp_path / "o.txt"
    rec.write_text(f"0:0\t755\td\t1\t1\t/usr/bin\n0:0\t755\tf\t2\t1\t/usr/bin/python3\n")
    r = _undo(rec)
    assert r.returncode == 2 and "시스템 경로" in r.stdout
    rec.write_text(f"0:0\t755\td\t1\t1\t/etc\n")
    assert _undo(rec).returncode == 2
    rec.write_text(f"0:0\t755\td\t1\t1\t/home/someone\n")                    # 홈 폴더 자체
    assert _undo(rec).returncode == 2
    rec.write_text(f"0:0\t755\td\t1\t1\t/\n")
    assert _undo(rec).returncode == 2
    cu = tmp_path / "ComfyUI"; cu.mkdir(); (cu / "x").write_text("x")
    _record(cu, rec)
    other = tmp_path / "Other"; other.mkdir()
    r = _undo(rec, want=str(other))                                          # 설정한 폴더와 기록이 다름
    assert r.returncode == 2 and "달라요" in r.stdout
    # 기록 안의 경로가 루트 밖이면 그 줄만 건너뜀
    victim = tmp_path / "v.txt"; victim.write_text("v"); victim.chmod(0o600)
    with open(rec, "a") as fh:
        fh.write(f"{os.getuid()}:{os.getgid()}\t777\tf\t5\t5\t{victim}\n")
        fh.write(f"{os.getuid()}:{os.getgid()}\t777\tf\t5\t5\t{cu}/../v.txt\n")
    r = _undo(rec)
    assert r.returncode == 0 and _mode(victim) == 0o600 and "범위 밖 2" in r.stdout


def test_cr4_undo_missing_paths_are_skipped_and_summarised(tmp_path):
    cu = tmp_path / "ComfyUI"; (cu / "temp").mkdir(parents=True)
    (cu / "temp" / "x.png").write_text("t"); (cu / "z.py").write_text("z"); (cu / "z.py").chmod(0o644)
    rec = tmp_path / "o.txt"; _record(cu, rec)
    (cu / "temp" / "x.png").unlink(); (cu / "z.py").chmod(0o600)
    r = _undo(rec)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _mode(cu / "z.py") == 0o644                                       # 사라진 경로 뒤의 항목도 처리
    assert "되돌림 끝" in r.stdout and "없음 1" in r.stdout and "건너뜀(missing)" in r.stdout


def test_cr4_undo_dry_run_changes_nothing(tmp_path):
    sys_py, cu = _sandbox(tmp_path)
    rec = tmp_path / "o.txt"; _record(cu, rec)
    (cu / "main.py").chmod(0o600)
    r = _undo(rec, dry=True)
    assert r.returncode == 0 and "[dry-run]" in r.stdout and "되돌릴 1" in r.stdout
    assert _mode(cu / "main.py") == 0o600                                    # 안 바뀜
    assert _undo(rec).returncode == 0 and _mode(cu / "main.py") == 0o640


def test_cr4_install_undo_end_to_end_with_fake_sudo(tmp_path):
    """스크립트 전체(--undo, --undo --dry-run)를 가짜 sudo + LFME_STATE 로. 실제 시스템은 안 건드림."""
    sys_py, cu = _sandbox(tmp_path)
    state = tmp_path / "state"; state.mkdir()
    _record(cu, state / "cu-owners-20260101-000000.txt", skip_links=False)
    (cu / "main.py").chmod(0o600)
    fb = tmp_path / "bin"; fb.mkdir()
    (fb / "sudo").write_text('#!/bin/sh\nexec "$@"\n'); (fb / "sudo").chmod(0o755)
    env = {**os.environ, "PATH": f"{fb}:{os.environ['PATH']}", "LFME_STATE": str(state), "LFME_COMFY": str(cu)}
    snap = {p: (os.lstat(p).st_mode, os.lstat(p).st_mtime_ns) for p in [*cu.rglob("*"), sys_py, state]}
    r = subprocess.run(["bash", str(INST), "--undo", "--dry-run"], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "dry-run" in r.stdout and _mode(cu / "main.py") == 0o600
    assert snap == {p: (os.lstat(p).st_mode, os.lstat(p).st_mtime_ns) for p in [*cu.rglob("*"), sys_py, state]}
    r = subprocess.run(["bash", str(INST), "--undo"], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _mode(cu / "main.py") == 0o640 and _mode(sys_py) == 0o755
    assert "lfme-user.conf" in r.stdout and "되돌림 끝" in r.stdout
    # 기록이 다른 ComfyUI 폴더를 가리키면 중단(종료 2), 아무것도 안 바뀜
    env2 = {**env, "LFME_COMFY": str(tmp_path / "Elsewhere")}
    (cu / "main.py").chmod(0o600)
    r = subprocess.run(["bash", str(INST), "--undo"], capture_output=True, text=True, env=env2, timeout=60)
    assert r.returncode == 2 and _mode(cu / "main.py") == 0o600


def test_cr4_owner_record_format_and_script_checks():
    body = INST.read_text()
    assert "-printf '%U:%G\\t%m\\t%y\\t%i\\t%D\\t%p\\n'" in body and "! -type l" in body       # 종류·inode·dev 기록, 링크 제외
    undo = body[body.index('if [ "$UNDO" = 1 ]; then'):body.index('[ -n "$MODE" ] ||')]
    assert '"$DRY"' in undo and "O_NOFOLLOW" in undo and "fchown" in undo and "os.chown(" not in undo and "os.chmod(" not in undo


def test_cr4_install_password_file_perms_and_manifest_dir():
    body = INST.read_text()
    assert 'sudo chown root:comfyui "$PWF"; sudo chmod 640 "$PWF"' in body                     # isolate (C-L2)
    assert re.search(r'sudo chown "root:\$SVC_GRP" "\$PWF"; sudo chmod 640 "\$PWF"', body)      # shared (C-L2)
    assert "Environment=LFME_MANIFEST_DIR=/var/lib/comfyui/lfme-manifests" in body             # C-I2
    assert 'install -m 644 -o root -g root "$MODEF" "$STATE/comfyui-lfme.mode"' in body         # C-L3 사본


# ================= C-M2: verify-no-plaintext =================
def _tree(root: Path):
    for d in ("input", "output", "temp"):
        (root / d).mkdir(exist_ok=True)


def _scan(root: Path, *extra, env=None):
    cmd = [sys.executable, str(VERIFY), "--input", str(root / "input"), "--output", str(root / "output"), "--temp", str(root / "temp"), *extra]
    e = {**os.environ, **(env or {})}
    return subprocess.run(cmd, capture_output=True, text=True, env=e)


def test_cr4_verify_hidden_dirs_and_manifest_dirs(tmp_path):
    _tree(tmp_path)
    (tmp_path / "output" / ".hid").mkdir(); (tmp_path / "output" / ".hid" / "p.png").write_bytes(PNG)
    d = tmp_path / "output" / "sub" / "lfme-manifests"; d.mkdir(parents=True); (d / "q.png").write_bytes(PNG)
    r = _scan(tmp_path)
    assert r.returncode == 1 and ".hid/p.png" in r.stdout and "sub/lfme-manifests/q.png" in r.stdout
    # 최상위 lfme-manifests 는 유효한 manifest JSON 만
    (tmp_path / "output" / ".hid" / "p.png").unlink(); (d / "q.png").unlink()
    top = tmp_path / "output" / "lfme-manifests"; top.mkdir()
    (top / "m.json").write_text(json.dumps({"lfme_manifest": 1, "files": []}))
    assert _scan(tmp_path).returncode == 0
    (top / "bad.json").write_text('{"x": 1}'); (top / "p.png").write_bytes(PNG)
    r = _scan(tmp_path)
    assert r.returncode == 1 and "manifest-dir" in r.stdout and r.stdout.count("PLAIN") == 2


@pytest.mark.skipif(IS_ROOT, reason="root 는 권한 검사를 건너뜀")
def test_cr4_verify_read_failures_are_errors_not_ok(tmp_path):
    _tree(tmp_path)
    d = tmp_path / "output" / "locked"; d.mkdir(); (d / "p.png").write_bytes(PNG)
    f = tmp_path / "temp" / "noread.bin"; f.write_bytes(b"x"); f.chmod(0)
    d.chmod(0)
    try:
        r = _scan(tmp_path)
    finally:
        d.chmod(0o755); f.chmod(0o644)
    assert r.returncode == 2 and "ERROR\t" in r.stdout and "ok\t" not in r.stdout
    # 없는 루트(명시)도 오류
    (tmp_path / "output" / "locked" / "p.png").unlink()
    r = subprocess.run([sys.executable, str(VERIFY), "--input", str(tmp_path / "nope"), "--output", str(tmp_path / "output")], capture_output=True, text=True)
    assert r.returncode == 2 and "ok\t" not in r.stdout


def _sealed(key_hex: str, data: bytes, ctx=None) -> bytes:
    import lfme
    k = lfme.Key(lfme.parse_master(bytes.fromhex(key_hex)))
    return lfme.seal(data, k) if ctx is None else lfme.seal(data, k, *ctx)


def test_cr4_verify_lfme_prefix_needs_valid_header_and_gcm(tmp_path):
    key_hex = (FIX / "test.key").read_text().strip()
    kd = tmp_path / "keys"; kd.mkdir(); (kd / "lfme.key").write_text(key_hex)
    _tree(tmp_path)
    good = _sealed(key_hex, os.urandom(70000))
    (tmp_path / "output" / "good.png.lfme").write_bytes(good)
    r = _scan(tmp_path, "--key-dir", str(kd))
    assert r.returncode == 0 and "gcm=verified(1)" in r.stdout, r.stdout
    r = _scan(tmp_path, env={"CREDENTIALS_DIRECTORY": str(tmp_path / "nokeys")})
    assert r.returncode == 0 and "gcm=structure-only" in r.stdout
    assert _scan(tmp_path, "--require-gcm", env={"CREDENTIALS_DIRECTORY": str(tmp_path / "nokeys")}).returncode == 2
    # 'LFME' 접두만 있는 평문 → 구조 불일치
    (tmp_path / "output" / "fake.png").write_bytes(b"LFME" + PNG + b"plain secret" * 10)
    r = _scan(tmp_path, "--key-dir", str(kd))
    assert r.returncode == 1 and "PLAIN\tfake-lfme\t" in r.stdout and "plain secret" not in r.stdout
    (tmp_path / "output" / "fake.png").unlink()
    # 구조는 맞지만 태그가 틀린 파일(조각 한 바이트 변조) → 키 있으면 UNVERIFIED, 키 없으면 구조만이라 통과(그래서 키로 점검할 것)
    bad = bytearray(good); bad[100] ^= 1
    (tmp_path / "output" / "tampered.png.lfme").write_bytes(bytes(bad))
    r = _scan(tmp_path, "--key-dir", str(kd))
    assert r.returncode == 1 and "UNVERIFIED\tgcm\t" in r.stdout and "tampered" in r.stdout
    assert _scan(tmp_path, "--no-gcm").returncode == 0
    # 머리는 그럴듯하나 길이가 안 맞음(잘림)
    (tmp_path / "output" / "tampered.png.lfme").write_bytes(good[:-5])
    r = _scan(tmp_path, "--key-dir", str(kd))
    assert r.returncode == 1 and "fake-lfme" in r.stdout
    # 다른 owner/asset 로 봉인한 정상 파일은 기본 문맥으로는 UNVERIFIED, --owner/--asset 으로 통과
    (tmp_path / "output" / "tampered.png.lfme").write_bytes(_sealed(key_hex, b"hello", ("alice", "cam1")))
    assert "UNVERIFIED" in _scan(tmp_path, "--key-dir", str(kd)).stdout
    (tmp_path / "output" / "good.png.lfme").unlink()
    assert _scan(tmp_path, "--key-dir", str(kd), "--owner", "alice", "--asset", "cam1").returncode == 0
    assert _scan(tmp_path, "--key-dir", str(kd), "--ctx", "alice:cam1").returncode == 0
    assert _scan(tmp_path, "--key-dir", str(kd), "--ctx", "badformat").returncode == 2


def test_cr4_verify_escapes_control_chars_in_paths(tmp_path):
    _tree(tmp_path)
    name = "x.png\nok\t0\tplain files under /"                     # 줄 위조 시도
    (tmp_path / "output" / name).write_bytes(PNG)
    r = _scan(tmp_path)
    assert r.returncode == 1
    assert "\nok\t" not in r.stdout and "\\x0a" in r.stdout


# ================= C-L3 / C-L2 / C-I1 / C-I4 / C-L4 / A-I1 =================
@pytest.mark.skipif(IS_ROOT, reason="root 는 권한 검사를 건너뜀")
def test_cr4_migrate_unreadable_mode_file_is_explained(tmp_path):
    root = tmp_path / "root"; (root / "input").mkdir(parents=True); (root / "input" / "a.png").write_bytes(PNG)
    kf = tmp_path / "k"; kf.write_text((FIX / "test.key").read_text().strip())
    md = tmp_path / "md"; md.mkdir(); (md / "m").write_text("x"); md.chmod(0)
    try:
        r = subprocess.run([sys.executable, str(PKG / "tools" / "lfme_migrate.py"), "--root", str(root), "--key-file", str(kf),
                            "--mode-file", str(md / "m"), "--apply"], capture_output=True, text=True)
    finally:
        md.chmod(0o755)
    assert r.returncode != 0 and (root / "input" / "a.png").exists()
    out = r.stdout + r.stderr
    assert "읽을 수 없어요" in out and "지문이 같지 않아요" not in out


def test_cr4_keytool_mode_mirror(tmp_path):
    import lfme_keytool as kt
    mirror = tmp_path / "mirror"; mirror.mkdir()
    os.environ["LFME_MODE_MIRROR"] = str(mirror / "m.mode")
    try:
        d = tmp_path / "cred"; d.mkdir(mode=0o700)
        kt.write_mode(str(d / "m.mode"), "host", "abcd", "confirmed")
    finally:
        del os.environ["LFME_MODE_MIRROR"]
    t = (mirror / "m.mode").read_text()
    assert "fingerprint=abcd" in t and "backup=confirmed" in t and _mode(mirror / "m.mode") == 0o644


def test_cr4_password_hash_params_strength_and_group_mode(tmp_path):
    import auth
    f = tmp_path / "pw"
    auth.write_password_file(str(f), "correct horse battery")
    kv = dict(l.split("=", 1) for l in f.read_text().splitlines() if "=" in l)
    if kv["kdf"] == "scrypt":
        assert int(kv["n"]) >= 2 ** 17 and int(kv["r"]) == 8
    else:
        assert int(kv["m"]) >= 19456
    assert auth.verify_password("correct horse battery", f.read_text())
    for bad in ("short", "password1234", "aaaaaaaaaaaa", "123456789012", "qwertyuiop12"):
        with pytest.raises(ValueError):
            auth.make_hash(bad)
    auth.make_hash("Tr0ub4dor&3xyz", scrypt_n=2 ** 14)
    # 옛 해시(n=2^14, 8자 비밀번호)는 그대로 검증됨
    import hashlib
    salt = os.urandom(16); dg = hashlib.scrypt(b"oldpass1", salt=salt, n=16384, r=8, p=1, dklen=32)
    assert auth.verify_password("oldpass1", f"lfme-pw-v1\nkdf=scrypt\nn=16384\nr=8\np=1\nsalt={salt.hex()}\nhash={dg.hex()}\n")
    # 다시 쓸 때 기존 0640(+그룹)을 유지
    f.chmod(0o640)
    auth.write_password_file(str(f), "another correct horse", scrypt_n=2 ** 14)
    assert _mode(f) == 0o640
    f.chmod(0o600)
    auth.write_password_file(str(f), "another correct horse", scrypt_n=2 ** 14)
    assert _mode(f) == 0o600


aiohttp = pytest.importorskip("aiohttp")
from test_v2_routes import H, PW, run, _login   # noqa: E402


@pytest.fixture(autouse=True)
def _clean_rate_state():
    yield
    a = sys.modules.get("lfmepkg.auth")
    if a is not None:
        a._FAILS.clear(); a._BACKOFF_UNTIL.clear(); a._SESS.clear()
    for k in ("LFME_TRUSTED_PROXIES", "LFME_ALLOW_CIDRS", "LFME_SESSION_MAX_S", "LFME_SESSION_TTL_S"):
        os.environ.pop(k, None)


def _cookie_of(r):
    return r.headers.get("Set-Cookie", "")


def test_cr4_session_absolute_lifetime_not_extended_by_polling(N, R, monkeypatch):
    A = R.auth
    async def t(c):
        r = await c.post("/lfme/login", json={"password": PW}, headers=H)
        assert r.status == 200 and (await r.json())["max_life"] >= 300
        monkeypatch.setenv("LFME_SESSION_MAX_S", "300")
        monkeypatch.setenv("LFME_SESSION_TTL_S", "100000")
        assert (await c.get("/lfme/auth")).status == 200
        tok = next(iter(A._SESS))
        for _ in range(3):                                    # 폴링해도
            assert (await (await c.get("/lfme/auth")).json())["locked"] is False
        A._SESS[tok]["created"] -= 301                        # 로그인 후 300초 경과를 흉내
        assert (await (await c.get("/lfme/auth")).json())["locked"] is True
        assert tok not in A._SESS
    run(R, t, login=False)


def test_cr4_secure_cookie_only_via_trusted_proxy(N, R, monkeypatch):
    A = R.auth
    async def login(c, hdr):
        A._FAILS.clear(); A._BACKOFF_UNTIL.clear()
        r = await c.post("/lfme/login", json={"password": PW}, headers={**H, **hdr})
        assert r.status == 200
        return _cookie_of(r)
    async def t(c):
        assert "Secure" not in await login(c, {"X-Forwarded-Proto": "https"})            # 신뢰 프록시 설정 없음 → 헤더 무시
        monkeypatch.setenv("LFME_TRUSTED_PROXIES", "127.0.0.1")
        assert "Secure" in await login(c, {"X-Forwarded-Proto": "https"})
        assert "Secure" not in await login(c, {"X-Forwarded-Proto": "http"})
    run(R, t, login=False)


def test_cr4_trusted_proxy_uses_forwarded_client_for_lockout_and_cidr(N, R, monkeypatch):
    A = R.auth
    async def bad(c, xff, n):
        out = []
        for _ in range(n):
            r = await c.post("/lfme/login", json={"password": "wrong password!!"}, headers={**H, "X-Forwarded-For": xff})
            out.append(r.status)
        return out
    async def t(c):
        # 신뢰 프록시 없음: XFF 를 바꿔도 같은 피어로 잠김(rv3 동작 유지)
        s = await bad(c, "9.9.9.9", 5)
        assert s == [401] * 5
        assert (await bad(c, "8.8.8.8", 1)) == [429]
        A._FAILS.clear(); A._BACKOFF_UNTIL.clear()
        # 신뢰 프록시(127.0.0.1) + 허용 CIDR: 접속자(XFF) 단위로 잠금 → 한 접속자의 실패가 다른 접속자를 막지 않음
        monkeypatch.setenv("LFME_TRUSTED_PROXIES", "127.0.0.1")
        monkeypatch.setenv("LFME_ALLOW_CIDRS", "100.64.0.0/10")
        assert await bad(c, "100.64.0.7", 5) == [401] * 5
        assert await bad(c, "100.64.0.7", 1) == [429]
        r = await c.post("/lfme/login", json={"password": PW}, headers={**H, "X-Forwarded-For": "100.64.0.8"})
        assert r.status == 200                                                           # 다른 접속자는 영향 없음
        # 허용 밖 접속자(XFF 가 공인 주소)는 403, 형식이 이상한 XFF 도 403(fail-closed)
        r = await c.post("/lfme/login", json={"password": PW}, headers={**H, "X-Forwarded-For": "203.0.113.5"})
        assert r.status == 403
        r = await c.post("/lfme/login", json={"password": PW}, headers={**H, "X-Forwarded-For": "not-an-ip"})
        assert r.status == 403
        # 신뢰 프록시 목록에 없는 피어가 보낸 XFF 는 계속 무시(허용 CIDR 에 있어도 피어가 loopback 이라 통과 = 피어 기준)
        monkeypatch.setenv("LFME_TRUSTED_PROXIES", "10.0.0.0/8")
        A._FAILS.clear(); A._BACKOFF_UNTIL.clear()
        r = await c.post("/lfme/login", json={"password": PW}, headers={**H, "X-Forwarded-For": "203.0.113.5"})
        assert r.status == 200
    run(R, t, login=False)


def test_cr4_429_hint_for_unconfigured_proxy(N, R):
    A = R.auth
    async def t(c):
        for _ in range(5):
            await c.post("/lfme/login", json={"password": "wrong password!!"}, headers={**H, "X-Forwarded-For": "1.2.3.4"})
        r = await c.post("/lfme/login", json={"password": PW}, headers={**H, "X-Forwarded-For": "1.2.3.4"})
        j = await r.json()
        assert r.status == 429 and "LFME_TRUSTED_PROXIES" in j.get("hint", "")
    run(R, t, login=False)


def test_cr4_decode_limit_checked_before_decoding(N, monkeypatch):
    """A-I1/C-I3: 메타(해상도·fps·길이) 기준 예상 크기가 상한을 넘으면 디코더를 만들기 전에 거부."""
    if getattr(N, "_VideoFromFile", None) is None:
        pytest.skip("ComfyUI 코어 VideoFromFile 없음")
    calls = []
    class Boom:
        def __init__(self, *a, **k):
            calls.append(1)
            raise AssertionError("디코더가 만들어졌어요")
    monkeypatch.setattr(N, "_VideoFromFile", Boom)
    buf = io.BytesIO(b"x")
    # 4K 30fps 1000프레임: 프레임당 float32 ~99.5MB → 기본 상한 6 GiB 면 61프레임
    with pytest.raises(RuntimeError, match="상한"):
        N.decode_video_core(buf, "a.mp4", meta=(3840, 2160, 30.0, 1000))
    with pytest.raises(RuntimeError, match="상한"):
        N.decode_video_core(buf, "a.mp4", frame_load_cap=0, duration=0, meta=(3840, 2160, 30.0, 100))
    with pytest.raises(RuntimeError, match="상한"):
        N.decode_video_core(buf, "a.mp4", duration=10.0, meta=(3840, 2160, 30.0, 1000))
    assert not calls
    # frame_load_cap 이 상한보다 크면(기존 의미) 상한 프레임 수로 창을 줄여서 디코딩(예상 크기가 상한 안)
    seen = {}
    class Rec:
        def __init__(self, b, start_time=0.0, duration=0.0):
            seen["dur"] = duration
            raise AssertionError("stop")
    monkeypatch.setattr(N, "_VideoFromFile", Rec)
    with pytest.raises(AssertionError):
        N.decode_video_core(buf, "a.mp4", frame_load_cap=500, meta=(3840, 2160, 30.0, 1000))
    assert seen["dur"] * 30.0 <= (N.MAX_DECODED // (3840 * 2160 * N.DECODED_BPP)) + 1
    monkeypatch.setattr(N, "_VideoFromFile", Boom)
    calls.clear()
    # 한도 안이면 디코더까지 간다(여기서는 Boom 이 막음)
    with pytest.raises(AssertionError):
        N.decode_video_core(buf, "a.mp4", frame_load_cap=30, meta=(3840, 2160, 30.0, 1000))
    assert calls
    # 소스 순서도 확인: 예상 크기 검사(used > MAX_DECODED)가 코어 디코더 호출보다 앞
    src = (PKG / "nodes.py").read_text()
    f = src[src.index("def decode_video_core"):src.index("def _anim_fps")]
    assert f.index("used > MAX_DECODED") < f.index(".get_components()")
