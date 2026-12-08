"""rv3: 보관함 비밀번호 세션(B-H1), 업로드 상한(B-M1), BIP39 접미(B-L2), 마이그레이션 지문(B-M2)·fsync(B-L3),
설치 credential 줄(A-M4r)·소유자 기록(B-L4). 합성 데이터·테스트 키·테스트 비밀번호만."""
from __future__ import annotations
import asyncio, os, re, stat, subprocess, sys, time
from pathlib import Path
import pytest
aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer
from conftest import FIX, PKG, LFME_TEST_PASSWORD as PW
from test_v2_routes import H, _form, plain

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "install-ws.sh"


@pytest.fixture(autouse=True)
def _reset(R):
    A = R.auth
    A._SESS.clear(); A._FAILS.clear(); A._BACKOFF_UNTIL.clear()
    yield
    A._SESS.clear(); A._FAILS.clear(); A._BACKOFF_UNTIL.clear()


def go(R, fn):
    async def main():
        async with TestClient(TestServer(R.make_app())) as c:
            return await fn(c)
    return asyncio.run(main())


LOCKED = [("get", "/lfme/list"), ("get", "/lfme/view?type=input&file=photo.png.lfme"),
          ("get", "/lfme/view?type=input&file=photo.png.lfme&thumb=1"), ("post", "/lfme/zip"),
          ("post", "/lfme/delete"), ("post", "/lfme/upload?mode=store")]


def test_no_cookie_everything_locked(N, R):
    async def t(c):
        for m, u in LOCKED:
            r = await getattr(c, m)(u, headers=H, **({"json": {"files": []}} if m == "post" and "upload" not in u else {}))
            assert r.status == 401, (u, r.status)
            assert b"\x89PNG" not in await r.read()
        r = await c.get("/lfme/auth")
        j = await r.json()
        assert r.status == 200 and j["locked"] is True and j["configured"] is True
        r = await c.get("/api/lfme/list")                       # /api 접두도 같은 문
        assert r.status == 401
    go(R, t)


def test_wrong_password_then_login_cookie_flags(N, R):
    async def t(c):
        r = await c.post("/lfme/login", json={"password": "wrong-password"}, headers=H)
        assert r.status == 401 and "Set-Cookie" not in r.headers
        r = await c.post("/lfme/login", json={"password": PW})                    # X-LFME 없음 → 거부
        assert r.status == 403
        r = await c.post("/lfme/login", json={"password": PW}, headers=H)
        assert r.status == 200
        sc = r.headers["Set-Cookie"]
        assert "lfme_sess=" in sc and "HttpOnly" in sc and "SameSite=Strict" in sc and "Path=/" in sc and PW not in sc
        r = await c.get("/lfme/list")
        assert r.status == 200
        r = await c.get("/lfme/view", params={"type": "input", "file": "photo.png.lfme"})
        assert r.status == 200 and await r.read() == plain(N, "photo.png.lfme")
        r = await c.post("/lfme/logout", headers=H)                               # 잠그기
        assert r.status == 200
        r = await c.get("/lfme/list")
        assert r.status == 401
    go(R, t)


def test_session_idle_expiry(N, R, monkeypatch):
    A = R.auth
    async def t(c):
        await c.post("/lfme/login", json={"password": PW}, headers=H)
        assert (await c.get("/lfme/list")).status == 200
        for s in A._SESS.values():                   # 유휴 시간이 TTL 을 넘김
            s["last"] -= A.session_ttl() + 5
        assert (await c.get("/lfme/list")).status == 401
        assert not A._SESS
    go(R, t)
    assert A.session_ttl() == 1800 or os.environ.get("LFME_SESSION_TTL_S")     # 기본 30분


def test_session_idle_ttl_slides(N, R):
    A = R.auth
    async def t(c):
        await c.post("/lfme/login", json={"password": PW}, headers=H)
        for s in A._SESS.values():
            s["last"] -= A.session_ttl() - 30        # 만료 직전
        assert (await c.get("/lfme/list")).status == 200      # 사용하면 갱신
        for s in A._SESS.values():
            s["last"] -= A.session_ttl() - 30
        assert (await c.get("/lfme/list")).status == 200
    go(R, t)


def test_dns_rebinding_host_blocked_even_with_session(N, R):
    async def t(c):
        await c.post("/lfme/login", json={"password": PW}, headers=H)
        r = await c.get("/lfme/list", headers={"Host": "evil.example"})
        assert r.status == 403
        r = await c.post("/lfme/login", json={"password": PW}, headers={**H, "Host": "rebind.attacker.test:8188"})
        assert r.status == 403
        r = await c.get("/lfme/list", headers={"Host": "localhost:8188"})
        assert r.status == 200
    go(R, t)


def test_peer_ip_allowlist(N, R, monkeypatch):
    A = R.auth
    monkeypatch.setattr(A, "peer_ip", lambda req: "203.0.113.9")
    async def t(c):
        r = await c.post("/lfme/login", json={"password": PW}, headers=H)
        assert r.status == 403
        r = await c.get("/lfme/auth", headers={"X-Forwarded-For": "127.0.0.1"})  # XFF 는 믿지 않음
        assert r.status == 403
    go(R, t)
    monkeypatch.setenv("LFME_ALLOW_CIDRS", "100.64.0.0/10")
    monkeypatch.setattr(A, "peer_ip", lambda req: "100.101.102.103")
    async def t2(c):
        r = await c.post("/lfme/login", json={"password": PW}, headers=H)
        assert r.status == 200
    go(R, t2)


def test_login_rate_limit_and_backoff(N, R):
    A = R.auth
    async def t(c):
        codes = []
        for _ in range(5):
            codes.append((await c.post("/lfme/login", json={"password": "bad-password!"}, headers=H)).status)
        assert codes == [401] * 5
        r = await c.post("/lfme/login", json={"password": PW}, headers=H)          # 맞는 비밀번호도 막힘
        assert r.status == 429 and (await r.json())["retry_after"] > 0
        assert "Set-Cookie" not in r.headers
        A._BACKOFF_UNTIL.clear(); A._FAILS.clear()                                  # 시간이 지났다고 치고
        r = await c.post("/lfme/login", json={"password": PW}, headers=H)
        assert r.status == 200
    go(R, t)


def test_backoff_is_exponential(N, R):
    A = R.auth
    class Rq:  # 최소 요청 대역
        transport = None; remote = "127.0.0.1"
    waits = []
    for _ in range(9):
        A.record_failure(Rq)
        ok, w = A.login_allowed(Rq)
        if not ok:
            waits.append(round(w))
            A._BACKOFF_UNTIL.clear()               # 다음 실패를 쌓기 위해 대기를 건너뜀
    assert waits and waits == sorted(waits) and waits[-1] > waits[0] and waits[-1] <= 60


def test_password_file_is_hash_only_0600(tmp_path):
    sys.path.insert(0, str(PKG))
    import auth
    f = tmp_path / "pw"
    auth.write_password_file(str(f), "correct horse battery")
    txt = f.read_text()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert "correct horse" not in txt and re.search(r"kdf=(argon2id|scrypt)", txt) and "hash=" in txt
    assert auth.verify_password("correct horse battery", txt) and not auth.verify_password("nope nope nope", txt)
    with pytest.raises(ValueError):
        auth.make_hash("short")


def test_set_password_cli_stdin_and_unrelated_to_key(tmp_path):
    f = tmp_path / "route-password"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([sys.executable, str(PKG / "tools" / "lfme_keytool.py"), "set-password", "--file", str(f)],
                       input=b"stdin-vault-pass\nstdin-vault-pass\n", capture_output=True, env=env)
    assert r.returncode == 0, r.stderr
    assert b"stdin-vault-pass" not in r.stdout + r.stderr
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    key = (FIX / "test.key").read_text().strip()
    assert key not in f.read_text()


def test_nodes_run_without_password(N, R):
    """노드 실행(워크플로)은 세션 없이도 된다. /lfme/* 만 잠김."""
    imgs, audio, fps, n = N.LFMELoadEncryptedVideo().load("video.mp4.lfme", "test", frame_load_cap=2)
    assert n == 2


# ---------- B-M1: 업로드 상한 ----------
def test_bm1_global_upload_limits(N, R, monkeypatch):
    assert N.vault.UPLOAD_MAX <= 1024 ** 3
    assert R._UPLOAD_LOCK is not None and N.vault.STAGE_MAX > 0 and N.vault.STORE_MAX > 0
    png = plain(N, "photo.png.lfme")
    monkeypatch.setattr(N.vault, "STORE_MAX", 1)
    async def t(c):
        await c.post("/lfme/login", json={"password": PW}, headers=H)
        r = await c.post("/lfme/upload?mode=store", data=_form([("cap.png", png)]), headers=H)
        j = await r.json()
        assert not j["ok"] and "상한" in j["errors"][0]["error"]
        assert not list((N.ROOT / "input" / "encrypted" / "image").glob("cap*"))
    go(R, t)


# ---------- B-L2: BIP39 접미 ----------
def test_bl2_garbage_suffix_rejected():
    sys.path.insert(0, str(PKG))
    import bip39
    ph = bip39.to_phrase(os.urandom(32)).split()
    ok_abbr = " ".join(w[:4] for w in ph)
    bip39.from_phrase(ok_abbr)                                   # 정확히 4글자 줄임은 허용
    bad = list(ph); bad[0] = "abanzzzz"
    with pytest.raises(bip39.PhraseError):
        bip39.from_phrase(" ".join(bad))
    bad[0] = ph[0][:5] + "x"
    with pytest.raises(bip39.PhraseError):
        bip39.from_phrase(" ".join(bad))


# ---------- B-M2 / B-L3: 마이그레이션 ----------
def _mig(root, *a, key_file=None, mode_file=None, env=None):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **(env or {}))
    args = [sys.executable, str(PKG / "tools" / "lfme_migrate.py"), "--root", str(root), *a]
    if key_file:
        args += ["--key-file", str(key_file)]
    if mode_file:
        args += ["--mode-file", str(mode_file)]
    return subprocess.run(args, capture_output=True, env=e)


def test_bm2_apply_refuses_unrecorded_or_unconfirmed_key(tmp_path):
    import hashlib
    sys.path.insert(0, str(PKG))
    import lfme
    root = tmp_path / "cu"; (root / "input").mkdir(parents=True)
    png = lfme.unseal((FIX / "photo.png.lfme").read_bytes(), lfme.Key(lfme.parse_master((FIX / "test.key").read_bytes())))
    (root / "input" / "a.png").write_bytes(png)
    kf = FIX / "test.key"
    r = _mig(root, "--apply", key_file=kf, mode_file=tmp_path / "missing.mode")
    assert r.returncode != 0 and (root / "input" / "a.png").exists()
    k = lfme.Key(lfme.parse_master(kf.read_bytes()))
    mf = tmp_path / "x.mode"
    mf.write_text(f"fingerprint={k.fingerprint()}\n")                       # 지문만 있고 backup 확인 없음
    r = _mig(root, "--apply", key_file=kf, mode_file=mf)
    assert r.returncode != 0 and (root / "input" / "a.png").exists()
    mf.write_text("fingerprint=" + "0" * 32 + "\nbackup=confirmed\n")          # 지문이 다른 키
    r = _mig(root, "--apply", key_file=kf, mode_file=mf)
    assert r.returncode != 0 and (root / "input" / "a.png").exists()
    mf.write_text(f"fingerprint={k.fingerprint()}\nbackup=confirmed\n")
    r = _mig(root, "--apply", key_file=kf, mode_file=mf)
    assert r.returncode == 0, r.stderr.decode()
    assert not (root / "input" / "a.png").exists() and (root / "input" / "encrypted" / "image" / "a.png.lfme").exists()


def test_bl3_migrate_fsyncs_dirs_before_unlink(monkeypatch):
    src = (PKG / "tools" / "lfme_migrate.py").read_text()
    body = src[src.index("def migrate_one"):src.index("def main")]
    assert "O_DIRECTORY" in body and "os.fsync(dirfd)" in body
    # 원본(src)을 지우는 줄은 대상 폴더 fsync 뒤에 있어야 한다(원본 삭제는 migrate_one 끝 또는 main)
    assert body.index("os.fsync(dirfd)") < body.index('os.unlink(it["src"])')


# ---------- A-M4r / B-L4: 설치 스크립트 ----------
@pytest.mark.parametrize("ver,want", [("253", "LoadCredentialEncrypted=lfme.key:/etc/credstore.encrypted/comfyui-lfme.key"),
                                      ("254", "ImportCredential=comfyui-lfme.key"), ("255", "ImportCredential=comfyui-lfme.key"),
                                      ("256", "ImportCredential=comfyui-lfme.key"), ("257", "ImportCredential=comfyui-lfme.key:lfme.key"),
                                      ("258.1", "ImportCredential=comfyui-lfme.key:lfme.key")])
def test_am4r_credline_by_systemd_version(ver, want):
    bash = r'''eval "$(sed -n '/^lfme_credline()/,/^}/p' "$1")"; lfme_credline "$2" /etc/credstore.encrypted/comfyui-lfme.key'''
    out = subprocess.run(["bash", "-c", bash, "x", str(INSTALL), ver], capture_output=True, text=True).stdout.strip()
    assert out == want
    if ver.split(".")[0] in ("254", "255", "256"):
        assert ":" not in out.split("=", 1)[1]               # 254~256 은 이름 바꾸기 문법 금지


def test_bl4_isolate_records_owners_and_has_undo():
    s = INSTALL.read_text()
    assert "cu-owners-" in s and "--undo" in s and "-printf '%U:%G" in s
    assert s.index('OWNERS="$STATE/cu-owners-$TS.txt"') < s.index('sudo chown -R root:root "$CU"'), "소유자 기록 → chown 순서"
    assert subprocess.run(["bash", "-n", str(INSTALL)]).returncode == 0
