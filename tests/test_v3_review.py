"""해커-도로 rv5 발견(V-M1·V-M2·V-L1~L4·V-I1~I4) 수정 확인. 키·비밀번호·문구는 시험마다 임시로 만든다."""
from __future__ import annotations
import os
import stat
import subprocess
import sys

import pytest
from test_v2_routes import H, run

aiohttp = pytest.importorskip("aiohttp")
PW = "review-strong-pass-77"


@pytest.fixture()
def fresh(N, R, tmp_path, monkeypatch):
    monkeypatch.setenv("LFME_KEY_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path / "nocred"))
    monkeypatch.delenv("LFME_PASSWORD_FILE", raising=False)
    monkeypatch.setattr(R.auth, "SCRYPT_N", 2 ** 14)
    monkeypatch.setattr(R.auth, "INSTALLED_PW", str(tmp_path / "no-installed-pw"))
    F = sys.modules["lfmepkg.firstrun"]
    F._CODE["v"] = None
    R.auth._FAILS.clear(); R.auth._BACKOFF_UNTIL.clear()
    return tmp_path / "cfg"


def _F():
    return sys.modules["lfmepkg.firstrun"]


def _strong():
    while True:
        k = os.urandom(32)
        if len(set(k)) >= 12:
            return k


def test_vm1_setup_code_console_file_single_use(N, R, fresh, capsys):
    F = _F()
    import io, sys
    real = io.StringIO()
    saved = sys.__stderr__
    sys.__stderr__ = real                       # W-M1: 코드는 진짜 콘솔(sys.__stderr__)로만 나간다
    try:
        R.announce_setup_code()
    finally:
        sys.__stderr__ = saved
    err = real.getvalue()
    assert not capsys.readouterr().err
    code = F.ensure_setup_code()
    assert code and code in err and (fresh / "setup-code").exists()
    assert stat.S_IMODE((fresh / "setup-code").stat().st_mode) == 0o600
    async def t(c):
        r = await c.post("/lfme/setup", json={"password": PW}, headers=H)
        assert r.status == 403 and not (fresh / "lfme.key").exists()            # 코드 없음
        r = await c.post("/lfme/setup", json={"password": PW, "code": code + "x"}, headers=H)
        assert r.status == 403 and not (fresh / "lfme.key").exists()            # 틀린 코드
        r = await c.post("/lfme/setup", json={"password": PW, "code": code}, headers=H)
        assert r.status == 200
        assert not (fresh / "setup-code").exists()                               # 1회용
    run(R, t, login=False)


def test_vm2_cred_key_without_password_is_409_local_needs_code(N, R, fresh, tmp_path, monkeypatch):
    F = _F()
    cred = tmp_path / "cred"; cred.mkdir()
    (cred / "lfme.key").write_text(_strong().hex() + "\n")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(cred))
    async def t(c):
        j = await (await c.get("/lfme/auth")).json()
        assert j["setup"] is False and j["setup_blocked"] == "credential" and j["key_source"] == "credential"
        r = await c.post("/lfme/setup", json={"password": PW}, headers=H)
        assert r.status == 409 and "set-password" in (await r.json())["error"]
    run(R, t, login=False)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path / "nocred"))
    fresh.mkdir(mode=0o700)
    (fresh / "lfme.key").write_text(_strong().hex() + "\n")
    os.chmod(fresh / "lfme.key", 0o600)
    code = F.ensure_setup_code()
    async def t2(c):
        j = await (await c.get("/lfme/auth")).json()
        assert j["setup"] is True and j["need_code"] is True and j["key_source"] == "local"
        r = await c.post("/lfme/setup", json={"password": PW}, headers=H)
        assert r.status == 403                                                   # 로컬 키만 있고 비밀번호 없음 → 코드 필요
        r = await c.post("/lfme/setup", json={"password": PW, "code": code}, headers=H)
        assert r.status == 200 and (await r.json())["created_key"] is False
    run(R, t2, login=False)


@pytest.mark.parametrize("how", ["chmod000", "symlink"])
def test_vl1_unreadable_password_is_configured(N, R, fresh, tmp_path, monkeypatch, how):
    pf = tmp_path / "pw" / "route-password"
    pf.parent.mkdir()
    R.auth.write_password_file(str(pf), PW, scrypt_n=2 ** 14)
    if how == "chmod000":
        os.chmod(pf, 0)
    else:
        os.replace(pf, pf.parent / "real")
        os.symlink(pf.parent / "real", pf)
    monkeypatch.setenv("LFME_PASSWORD_FILE", str(pf))
    assert R.auth.password_configured() is True


def test_vl2_password_save_failure_rolls_back_new_key(N, R, fresh, monkeypatch):
    code = _F().ensure_setup_code()
    def boom(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(R.auth, "write_password_file", boom)
    async def t(c):
        r = await c.post("/lfme/setup", json={"password": PW, "code": code}, headers=H)
        assert r.status == 500
    run(R, t, login=False)
    assert not (fresh / "lfme.key").exists()
    assert (fresh / "setup-code").exists()                                       # 실패했으니 코드는 그대로(다시 시도 가능)


def test_vl3_wide_key_dir_refused_not_chmod(N, R, fresh):
    fresh.mkdir()
    os.chmod(fresh, 0o755)
    async def t(c):
        r = await c.post("/lfme/setup", json={"password": PW, "code": "x"}, headers=H)
        assert r.status in (403, 500)
    run(R, t, login=False)
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o755 and not (fresh / "lfme.key").exists()


def test_vl4_keytool_phrase_key_dir(N, tmp_path):
    tool = os.path.join(os.path.dirname(N.__file__), "tools", "lfme_keytool.py")
    r = subprocess.run([sys.executable, tool, "phrase", "--help"], capture_output=True, text=True)
    assert "--key-dir" in r.stdout


def test_vi1_changed_payload_empty(N, monkeypatch):
    sent = []
    class PS:
        def send_sync(self, ev, data, sid=None):
            sent.append(data)
    E = sys.modules['lfmepkg.events']
    monkeypatch.setattr(E, "_PS", PS())
    E.changed("input")
    assert sent == [{}]


def test_vi2_key_dir_inside_comfy_refused(N, R, tmp_path, monkeypatch):
    monkeypatch.setenv("LFME_KEY_DIR", str(N.ROOT / "input" / "k"))
    with pytest.raises(RuntimeError):
        R.auth.local_dir()


def test_vi3_key_symlink_not_key_and_fingerprint_warning(N, R, fresh, tmp_path, monkeypatch):
    fresh.mkdir(mode=0o700)
    victim = tmp_path / "v"; victim.write_text(_strong().hex())
    os.symlink(victim, fresh / "lfme.key")
    assert sys.modules['lfmepkg.vault'].has_key() is False
    (fresh / "lfme.key").unlink()
    (fresh / "lfme.key").write_text(_strong().hex() + "\n"); os.chmod(fresh / "lfme.key", 0o600)
    cred = tmp_path / "cred"; cred.mkdir()
    (cred / "lfme.key").write_text(_strong().hex() + "\n")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(cred))
    w = sys.modules['lfmepkg.vault'].key_source_warning()
    assert w and "지문" in w


def test_vi4_foreign_session_does_not_burn_ticket(N, R):
    from aiohttp.test_utils import TestClient, TestServer
    import asyncio
    from test_v2_routes import _login
    R._ZIP_TICKETS.clear()
    async def main():
        async with TestClient(TestServer(R.make_app())) as a, TestClient(TestServer(R.make_app())) as b:
            await _login(a)
            r = await a.post("/lfme/zip", json={"files": [{"type": "input", "file": "photo.png.lfme"}], "ticket": True}, headers=H)
            url = (await r.json())["url"]
            b.session.cookie_jar.update_cookies({R.auth.COOKIE: R.auth.new_session("127.0.0.1")})
            o = (await b.get(url)).status
            m = (await a.get(url)).status
            again = (await a.get(url)).status
            return o, m, again
    assert asyncio.run(main()) == (410, 200, 410)
