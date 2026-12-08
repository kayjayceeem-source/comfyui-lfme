"""첫 실행 설정(install.sh 없이): ComfyUI 화면에서 키 만들기(또는 복구 문구로 되살리기) + 보관함 비밀번호.

- 키가 이미 있으면(systemd credential 또는 로컬 키 폴더) 키는 건드리지 않는다. 비밀번호도 있으면 설정 자체를 거부(409).
- 로컬 키 = local_dir()/lfme.key (64자리 16진수, 0600, 폴더 0700, O_EXCL — 덮어쓰지 않음).
- 복구 문구(24단어)는 새로 만든 키일 때 이 응답 한 번만 돌려준다(no-store). 서버는 로그·파일에 남기지 않는다.
- 입구 검사는 로그인 전 라우트와 같다: 피어 IP·Host 허용 목록 + 같은 출처 + X-LFME 헤더.
"""
from __future__ import annotations

import asyncio
import os
import stat
import threading

from aiohttp import web

from . import auth, bip39, lfme, vault

_LOCK = threading.Lock()

# ---------- 설정 코드(V-M1·V-M2): 콘솔과 키 폴더의 0600 파일에만 ----------
CODE_NAME = "setup-code"
_CODE: dict = {"v": None}


def code_path() -> str:
    return os.path.join(auth.local_dir(), CODE_NAME)


def _read_code_file() -> str | None:
    try:
        fd = os.open(code_path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            return None
        return os.read(fd, 256).decode("ascii", "ignore").strip() or None
    finally:
        os.close(fd)


def ensure_setup_code() -> str | None:
    """설정이 필요하면 1회용 설정 코드를 준비한다(이미 있으면 그대로). 콘솔 출력용으로 돌려준다. 설정이 끝났으면 파일을 지운다."""
    import secrets
    if not needed():
        discard_setup_code()
        return None
    if _CODE["v"]:
        return _CODE["v"]
    old = _read_code_file()
    if old:
        _CODE["v"] = old
        return old
    code = secrets.token_urlsafe(9)
    d = auth.local_dir()
    _private_dir(d)
    fd = os.open(code_path(), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, (code + "\n").encode())
    finally:
        os.close(fd)
    _CODE["v"] = code
    return code


def check_setup_code(given) -> bool:
    import hmac
    want = ensure_setup_code()
    if not want or not isinstance(given, str):
        return False
    return hmac.compare_digest(given.strip().encode(), want.encode())


def discard_setup_code() -> None:
    _CODE["v"] = None
    try:
        os.unlink(code_path())
    except OSError:
        pass


def state() -> dict:
    return {"key": vault.has_key(), "password": auth.password_configured()}


def needed() -> bool:
    s = state()
    return not (s["key"] and s["password"])


def _private_dir(d: str) -> None:
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.lstat(d)
    if os.path.islink(d) or st.st_uid != os.getuid():
        raise RuntimeError("키 폴더가 심볼릭 링크이거나 내 소유가 아니에요")
    if st.st_mode & 0o077:
        # V-L3: 이미 있던 넓은 폴더를 조용히 고치지 않는다(그 사이 다른 계정이 키를 읽었을 수 있음)
        raise RuntimeError(f"키 폴더 {d} 가 다른 사용자에게 열려 있어요(권한 {oct(st.st_mode & 0o777)}). "
                           "안의 키가 노출됐을 수 있어요. 폴더를 다른 곳으로 옮기고 복구 문구로 새 폴더(0700)에 키를 되살리거나 새 키를 만드세요")


def write_local_key(master: bytes) -> str:
    """32B 키 → local_dir()/lfme.key. 이미 있으면 FileExistsError(덮어쓰지 않음)."""
    d = auth.local_dir()
    _private_dir(d)
    dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fd = os.open("lfme.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
        try:
            os.write(fd, master.hex().encode() + b"\n")
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)
    return os.path.join(d, "lfme.key")


def new_master() -> bytes:
    k = os.urandom(32)
    while lfme._weak(k):
        k = os.urandom(32)
    return k


def do_setup(password: str, phrase: str | None = None) -> dict:
    """설정 한 번. 반환: {"created_key": bool, "phrase": str|None, "fingerprint": str|None}. 오류는 ValueError/RuntimeError."""
    with _LOCK:
        s = state()
        if s["key"] and s["password"]:
            raise PermissionError("이미 설정돼 있어요")
        if not s["password"]:
            auth.check_password_strength(password)      # 키를 만들기 전에 먼저 거름(반쯤 된 설정 방지)
        out = {"created_key": False, "phrase": None, "fingerprint": None}
        if not s["key"]:
            master = bip39.from_phrase(phrase) if phrase else new_master()
            if lfme._weak(master):
                raise ValueError("키가 너무 약해요")
            write_local_key(master)
            out["created_key"] = True
            out["fingerprint"] = lfme.fingerprint(master)
            if not phrase:
                out["phrase"] = bip39.to_phrase(master)     # 새 키일 때만 한 번 돌려줌
            master = None
        if not s["password"]:
            try:
                pp = auth.password_path()
                if os.path.dirname(pp) == auth.local_dir():
                    _private_dir(auth.local_dir())
                auth.write_password_file(pp, password)
            except BaseException:
                if out["created_key"]:          # V-L2: 방금 우리가 만든 키만 되돌림(문구를 못 보여 준 키가 남지 않게)
                    try:
                        os.unlink(os.path.join(auth.local_dir(), "lfme.key"))
                    except OSError:
                        pass
                raise
        return out


def key_source() -> str | None:
    s = vault.key_sources()
    return "credential" if s["credential"] else ("local" if s["local"] else None)


def credential_key_present() -> bool:
    d = vault._cred_dir()
    return bool(d) and vault._has_key_file(d)


async def setup_handler(req):
    g = auth.gate_public(req, True)
    if g is not None:
        return g
    if not needed():
        return auth._err(409, "이미 설정돼 있어요")
    if credential_key_present() and not auth.password_configured():
        # V-M2: 설치판(systemd credential 키)은 웹 설정 대신 서버의 keytool 로 비밀번호를 정한다
        return auth._err(409, "설치판 키가 있어요. 서버에서 `lfme_keytool.py set-password` 로 보관함 비밀번호를 정하세요")
    try:
        body = await req.json()
    except Exception:
        return auth._err(400, "JSON 이 필요해요")
    pw = body.get("password") if isinstance(body, dict) else None
    phrase = body.get("phrase") if isinstance(body, dict) else None
    if not isinstance(pw, str) or (phrase is not None and not isinstance(phrase, str)):
        return auth._err(400, "password(문자열)가 필요해요")
    if not auth.session_ok(req) and not auth.password_configured():
        # V-M1·V-M2: 세션 없는 설정은 콘솔/키 폴더의 1회용 설정 코드가 필요(loopback·허용 망만으로는 주인 증명이 아님)
        ok, wait = auth.login_allowed(req)
        if not ok:
            return auth._err(429, "잠시 뒤에 다시 시도하세요", retry_after=round(wait, 1))
        try:
            good = await asyncio.to_thread(check_setup_code, body.get("code"))
        except (RuntimeError, OSError):
            good = False
        if not good:
            auth.record_failure(req)
            return auth._err(403, "설정 코드가 필요해요. ComfyUI 콘솔이나 키 폴더의 setup-code 파일(0600)에 있는 코드를 넣으세요",
                             need_code=True)
        auth.record_success(req)
    elif auth.password_configured() and not auth.session_ok(req):
        # 비밀번호는 이미 있고 키만 없음: 그 비밀번호를 아는 사람만 키를 만들 수 있게(로그인과 같은 시도 제한)
        ok, wait = auth.login_allowed(req)
        if not ok:
            return auth._err(429, "잠시 뒤에 다시 시도하세요", retry_after=round(wait, 1))
        if not await asyncio.to_thread(auth.try_login, req, pw):
            auth.record_failure(req)
            return auth._err(401, "비밀번호가 틀렸어요")
        auth.record_success(req)
    try:
        out = await asyncio.to_thread(do_setup, pw, phrase or None)
    except PermissionError as e:
        return auth._err(409, str(e))
    except (ValueError, bip39.PhraseError) as e:
        return auth._err(400, str(e))
    except (RuntimeError, OSError):
        return auth._err(500, "키·비밀번호를 저장하지 못했어요(폴더 권한 확인)")
    finally:
        pw = phrase = None
    discard_setup_code()                               # 1회용: 성공하면 코드 삭제
    tok = auth.new_session(auth._ip_key(req))          # 설정한 사람은 바로 열린 상태
    resp = web.json_response({"ok": True, **out, "ttl": auth.session_ttl()}, headers=dict(auth.NO_STORE))
    resp.headers["Set-Cookie"] = auth.cookie_header(tok, req)
    return resp


async def status_handler(req):
    """GET /lfme/auth: 잠김 여부 + 첫 실행 설정 필요 여부(키·비밀번호 있음/없음만, 비밀 아님)."""
    g = auth.gate_public(req, False)
    if g is not None:
        return g
    try:
        s = state()
    except RuntimeError as e:                           # W-I9: LFME_KEY_DIR 가 ComfyUI 폴더 안(V-I2) 등 → 500 대신 422 + 이유(비밀 없음)
        return web.json_response({"error": str(e), "locked": True, "configured": False, "key": False, "setup": False},
                                 status=422, headers=dict(auth.NO_STORE))
    setup = not (s["key"] and s["password"])
    cred_only = credential_key_present() and not s["password"]
    if cred_only:
        setup = False                                   # V-M2: 설치판은 웹 설정 화면 대신 keytool
    return web.json_response({"locked": not auth.session_ok(req), "configured": s["password"], "key": s["key"],
                              "setup": setup, "need_code": setup and not s["password"],
                              "key_source": key_source(),
                              **({"setup_blocked": "credential"} if cred_only else {})}, headers=dict(auth.NO_STORE))
