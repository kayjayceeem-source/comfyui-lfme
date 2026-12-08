"""lfme-ux-install: zip 1회용 표(GET 스트림), 끊기면 zip 작업 멈춤, 첫 실행 설정(키·비밀번호·복구 문구), 목록 변경 알림."""
from __future__ import annotations
import asyncio, io, os, queue, stat, sys, threading, zipfile
import pytest
aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer
from conftest import FIX, LFME_TEST_PASSWORD
from test_v2_routes import H, _login, plain, run


# ---------- zip 표 ----------
def test_zip_ticket_get_stream(N, R):
    names = ("photo.png.lfme", "blob-65537.bin.lfme")
    want = {f"input/{n[:-5]}": plain(N, n) for n in names}
    files = [{"type": "input", "file": n} for n in names]
    async def t(c):
        r = await c.post("/lfme/zip", json={"files": files, "ticket": True}, headers=H)
        j = await r.json()
        assert r.status == 200 and j["url"].startswith("/lfme/zip?ticket=") and j["files"] == 2
        r = await c.get(j["url"])
        b = await r.read()
        assert r.status == 200 and "attachment" in r.headers["Content-Disposition"] and r.headers["Cache-Control"].startswith("no-store")
        z = zipfile.ZipFile(io.BytesIO(b))
        assert {n: z.read(n) for n in z.namelist()} == want
        r = await c.get(j["url"])                      # 한 번만
        assert r.status == 410
        r = await c.get("/lfme/zip?ticket=made-up")
        assert r.status == 410
        r = await c.post("/lfme/zip", json={"files": [{"type": "input", "file": "../x"}], "ticket": True}, headers=H)
        assert r.status == 400                         # 검사는 표를 만들기 전에
    run(R, t)


def test_zip_ticket_bound_to_session(N, R):
    files = [{"type": "input", "file": "photo.png.lfme"}]
    async def main():
        async with TestClient(TestServer(R.make_app())) as a, TestClient(TestServer(R.make_app())) as b:
            await _login(a)
            j = await (await a.post("/lfme/zip", json={"files": files, "ticket": True}, headers=H)).json()
            assert (await b.get(j["url"])).status == 401          # 로그인 안 한 쪽
            await _login(b)
            assert (await b.get(j["url"])).status == 410          # 다른 세션
    asyncio.run(main())


def test_zip_ticket_expires(N, R, monkeypatch):
    files = [{"type": "input", "file": "photo.png.lfme"}]
    async def t(c):
        j = await (await c.post("/lfme/zip", json={"files": files, "ticket": True}, headers=H)).json()
        tok = j["url"].split("=", 1)[1]
        exp, tag, items, kid = R._ZIP_TICKETS[tok]
        R._ZIP_TICKETS[tok] = (exp - 120, tag, items, kid)
        assert (await c.get(j["url"])).status == 410
    run(R, t)


def test_zip_worker_stops_when_client_leaves(N, R):
    key = N.load_key("test")
    items = [("input", "blob-41943045.bin.lfme", 1700000000)] * 3
    q, err, stop = queue.Queue(maxsize=2), [], threading.Event()
    th = threading.Thread(target=R._zip_worker, args=(items, key, q, err, stop))
    th.start()
    q.get()
    stop.set()
    while th.is_alive():
        try:
            q.get(timeout=0.05)
        except queue.Empty:
            pass
    assert err and isinstance(err[0], ConnectionAbortedError)


def test_qw_join_matches_bytes(R):
    Rm = R
    q = queue.Queue()
    w = Rm._QW(q)
    data = [os.urandom(n) for n in (10, 70000, 1 << 20, 5)]
    for d in data:
        w.write(memoryview(d))
    w.flush()
    out = b""
    while not q.empty():
        out += q.get()
    assert out == b"".join(data)


# ---------- 첫 실행 설정 ----------
@pytest.fixture()
def fresh(N, R, tmp_path, monkeypatch):
    """키·비밀번호가 하나도 없는 새 설치 상태."""
    monkeypatch.setenv("LFME_KEY_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path / "nocred"))
    monkeypatch.delenv("LFME_PASSWORD_FILE", raising=False)
    monkeypatch.setattr(R.auth, "SCRYPT_N", 2 ** 14)
    monkeypatch.setattr(R.auth, "INSTALLED_PW", str(tmp_path / "no-installed-pw"))
    return tmp_path / "cfg"


def test_setup_creates_key_password_phrase(N, R, fresh, capfd):
    code = sys.modules["lfmepkg.firstrun"].ensure_setup_code()
    async def t(c):
        j = await (await c.get("/lfme/auth")).json()
        assert j["setup"] is True and j["key"] is False and j["configured"] is False
        r = await c.post("/lfme/setup", json={"password": "short", "code": code}, headers=H)
        assert r.status == 400 and not (fresh / "lfme.key").exists()          # 약한 비밀번호면 키도 안 만듦
        r = await c.post("/lfme/setup", json={"password": LFME_TEST_PASSWORD})
        assert r.status == 403                                                # X-LFME 없음
        r = await c.post("/lfme/setup", json={"password": LFME_TEST_PASSWORD}, headers=H)
        assert r.status == 403 and not (fresh / "lfme.key").exists()          # 설정 코드 없음(V-M1)
        r = await c.post("/lfme/setup", json={"password": LFME_TEST_PASSWORD, "code": code}, headers=H)
        j = await r.json()
        assert r.status == 200 and j["created_key"] and len(j["phrase"].split()) == 24
        assert not (fresh / "setup-code").exists()                            # 1회용: 성공하면 삭제
        assert r.headers["Cache-Control"].startswith("no-store") and "lfme_sess=" in r.headers.get("Set-Cookie", "")
        k = fresh / "lfme.key"
        assert stat.S_IMODE(k.stat().st_mode) == 0o600 and stat.S_IMODE(fresh.stat().st_mode) == 0o700
        assert stat.S_IMODE((fresh / "route-password").stat().st_mode) == 0o600
        master = N.lfme.parse_master(k.read_bytes())
        assert sys.modules["lfmepkg.bip39"].to_phrase(master) == j["phrase"]
        assert N.lfme.fingerprint(master) == j["fingerprint"]
        assert (await c.get("/lfme/list")).status == 200                      # 설정한 쪽은 바로 열림
        assert N.key_ids() == ["default"] and N.load_key("default")
        j2 = await (await c.get("/lfme/auth")).json()
        assert j2["setup"] is False and j2["locked"] is False
        r = await c.post("/lfme/setup", json={"password": LFME_TEST_PASSWORD}, headers=H)
        assert r.status == 409                                                # 두 번은 안 됨
        return j["phrase"]
    phrase = run(R, t, login=False)
    out, errout = capfd.readouterr()
    assert phrase not in out and phrase not in errout and phrase.split()[0] + " " + phrase.split()[1] not in out + errout


def test_setup_restore_from_phrase(N, R, fresh):
    master = bytes(range(1, 33))
    phrase = sys.modules["lfmepkg.bip39"].to_phrase(master)
    code = sys.modules["lfmepkg.firstrun"].ensure_setup_code()
    async def t(c):
        r = await c.post("/lfme/setup", json={"password": LFME_TEST_PASSWORD, "phrase": "abandon " * 24, "code": code}, headers=H)
        assert r.status == 400 and not (fresh / "lfme.key").exists()
        r = await c.post("/lfme/setup", json={"password": LFME_TEST_PASSWORD, "phrase": phrase, "code": code}, headers=H)
        j = await r.json()
        assert r.status == 200 and j["created_key"] and j["phrase"] is None
    run(R, t, login=False)
    assert N.lfme.parse_master((fresh / "lfme.key").read_bytes()) == master


def test_setup_key_only_needs_existing_password(N, R, fresh, tmp_path, monkeypatch):
    pw = tmp_path / "pw"
    R.auth.write_password_file(str(pw), LFME_TEST_PASSWORD, scrypt_n=2 ** 14)
    monkeypatch.setenv("LFME_PASSWORD_FILE", str(pw))
    async def t(c):
        r = await c.post("/lfme/setup", json={"password": "another-strong-pass-9"}, headers=H)
        assert r.status == 401 and not (fresh / "lfme.key").exists()
        r = await c.post("/lfme/setup", json={"password": LFME_TEST_PASSWORD}, headers=H)
        assert r.status == 200 and (fresh / "lfme.key").exists()
    run(R, t, login=False)


def test_setup_refused_when_systemd_key_present(N, R):
    async def t(c):
        j = await (await c.get("/lfme/auth")).json()
        assert j["key"] is True and j["setup"] is False
        r = await c.post("/lfme/setup", json={"password": LFME_TEST_PASSWORD}, headers=H)
        assert r.status == 409
    run(R, t, login=False)


def test_setup_refused_from_other_network(N, R, fresh, monkeypatch):
    monkeypatch.setattr(R.auth, "peer_ok", lambda req: False)
    async def t(c):
        r = await c.post("/lfme/setup", json={"password": LFME_TEST_PASSWORD}, headers=H)
        assert r.status == 403 and not (fresh / "lfme.key").exists()
    run(R, t, login=False)


def test_local_key_dir_must_be_private(N, fresh):
    fresh.mkdir(mode=0o755)
    (fresh / "lfme.key").write_text(os.urandom(32).hex())
    os.chmod(fresh, 0o755)
    assert N.vault.has_key() is False                                         # 남이 읽을 수 있는 폴더는 무시
    os.chmod(fresh, 0o700)
    assert N.vault.has_key() is True


def test_child_env_drops_local_key_dir(N, monkeypatch):
    monkeypatch.setenv("LFME_KEY_DIR", "/x")
    assert "LFME_KEY_DIR" not in N._child_env()


# ---------- 목록 변경 알림 ----------
def test_changed_event_on_store_save_delete(N, R, monkeypatch):
    sent = []
    class PS:
        def send_sync(self, ev, data):
            sent.append((ev, data))
    monkeypatch.setattr(N.events, "_PS", PS())
    mem = N.vault.MemFile()
    mem.write(plain(N, "photo.png.lfme"))
    rel = N.vault.store_upload(mem, "ev.png", "image", N.load_key("test"))
    assert sent[-1] == ("lfme.changed", {"type": "input"})
    N.LFMESavePhotoEncrypted().save(__import__("torch").zeros(1, 8, 8, 3), "evt", "png", 90, "test")
    assert sent[-1] == ("lfme.changed", {"type": "output"})
    async def t(c):
        await c.post("/lfme/delete", json={"files": [{"type": "input", "file": rel}]}, headers=H)
    run(R, t)
    assert sent[-1] == ("lfme.changed", {"type": "delete"})
    assert all("file" not in d and "name" not in d for _, d in sent)          # 이름은 안 보냄


def test_first_save_creates_missing_output_root(N, monkeypatch, tmp_path):
    out = tmp_path / "fresh-output"
    monkeypatch.setattr(N.folder_paths, "get_output_directory", lambda: str(out))
    rel = N._save_sealed(io.BytesIO(b"x" * 10), 10, "fresh", ".png", N.load_key("test"), "comfyui", "media")
    assert (out / rel).exists()
