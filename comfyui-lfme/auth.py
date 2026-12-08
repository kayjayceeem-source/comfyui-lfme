"""보관함 라우트 인증(B-H1). 마스터 키·24단어와 무관.

계층: (1) 피어 IP 가 loopback 또는 LFME_ALLOW_CIDRS (2) Host 가 LFME_ALLOW_HOSTS
(3) 비밀번호 로그인 → HttpOnly SameSite=Strict 세션 쿠키(메모리, 유휴 만료).
해시만 0600 파일에 둔다(scrypt, argon2id 가 있으면 그쪽으로 저장).
"""
from __future__ import annotations

import hmac
import hashlib
import ipaddress
import json
import os
import re
import secrets
import stat
import threading
import sys
import time
from urllib.parse import urlsplit

try:
    from aiohttp import web
except ImportError:  # CLI(lfme_keytool set-password)는 sudo 시스템 python 에서 aiohttp 없이 돈다
    class _NoWeb:
        @staticmethod
        def middleware(f):
            return f
    web = _NoWeb()

COOKIE = "lfme_sess"
DEFAULT_TTL = int(os.environ.get("LFME_SESSION_TTL_S", "1800"))  # 30분(유휴)
DEFAULT_MAX_LIFE = 12 * 3600                                      # C-I4: 절대 수명 12시간(폴링으로 연장 못 함)
_FAIL_WINDOW = 60.0
_FAIL_MAX = 5
_LOCK = threading.Lock()
_SESS: dict[str, dict] = {}          # token -> {last, ip}
_FAILS: dict[str, list[float]] = {}  # ip -> failure timestamps
_BACKOFF_UNTIL: dict[str, float] = {}

NO_STORE = {"Cache-Control": "no-store, private, max-age=0", "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; sandbox"}


INSTALLED_PW = "/var/lib/comfyui-lfme/route-password"      # install-ws.sh 가 만드는 곳


def _comfy_roots() -> list[str]:
    """ComfyUI 가 웹으로 내주거나 쓰는 폴더들(V-I2: 키 폴더를 여기 아래 두면 안 됨)."""
    import sys
    fp = sys.modules.get("folder_paths")
    out = []
    if fp is None:
        return out
    for attr in ("base_path", "models_dir", "user_directory"):
        v = getattr(fp, attr, None)
        if isinstance(v, str) and v:
            out.append(v)
    for fn in ("get_input_directory", "get_output_directory", "get_temp_directory", "get_user_directory"):
        f = getattr(fp, fn, None)
        try:
            v = f() if callable(f) else None
        except Exception:
            v = None
        if isinstance(v, str) and v:
            out.append(v)
    roots = []
    for r in out:
        r = os.path.realpath(r)
        roots.append(r)
    return roots


def check_key_dir_location(d: str) -> None:
    """V-I2: 키 폴더가 ComfyUI 폴더(base/input/output/temp/user) 안이면 거부."""
    real = os.path.realpath(d)
    for r in _comfy_roots():
        if real == r or real.startswith(r.rstrip("/") + "/"):
            raise RuntimeError(f"키 폴더를 ComfyUI 폴더 안({r})에 둘 수 없어요. LFME_KEY_DIR 를 ~/.config/comfyui-lfme 같은 바깥 폴더로 바꾸세요")


def local_dir() -> str:
    """install.sh 없이 쓸 때 키·비밀번호 해시를 두는 폴더(LFME_KEY_DIR, 기본 ~/.config/comfyui-lfme). 0700.
    ComfyUI 폴더 안이면 RuntimeError(V-I2)."""
    d = os.environ.get("LFME_KEY_DIR")
    if not d:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        d = os.path.join(base, "comfyui-lfme")
    check_key_dir_location(d)
    return d


def password_path() -> str:
    """LFME_PASSWORD_FILE > 설치판 경로(있으면) > 로컬 폴더(첫 실행 설정)."""
    p = os.environ.get("LFME_PASSWORD_FILE")
    if p:
        return p
    if os.path.lexists(INSTALLED_PW):
        return INSTALLED_PW
    return os.path.join(local_dir(), "route-password")


def session_ttl() -> int:
    try:
        return max(60, int(os.environ.get("LFME_SESSION_TTL_S", str(DEFAULT_TTL))))
    except ValueError:
        return DEFAULT_TTL


def max_life() -> int:
    """C-I4: 세션 절대 수명(초). 유휴 만료와 별개로, 로그인한 때부터 이 시간이 지나면 폴링 중이어도 만료."""
    try:
        return max(300, int(os.environ.get("LFME_SESSION_MAX_S", str(DEFAULT_MAX_LIFE))))
    except ValueError:
        return DEFAULT_MAX_LIFE


def _parse_nets(raw: str) -> list:
    out = []
    for p in (raw or "").split(","):
        p = p.strip()
        if p:
            try:
                out.append(ipaddress.ip_network(p, strict=False))
            except ValueError:
                continue
    return out


def trusted_proxies() -> list:
    """C-L4: 리버스 프록시(tailscale serve, nginx 등)의 피어 주소. 기본은 없음 = X-Forwarded-* 를 전혀 믿지 않음."""
    return _parse_nets(os.environ.get("LFME_TRUSTED_PROXIES", ""))


def _in(ip: str | None, nets: list) -> bool:
    if not ip or not nets:
        return False
    if ip.startswith("::ffff:"):
        ip = ip[7:]
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in n for n in nets)


def _loopback_cidrs():
    return [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")]


def allow_cidrs() -> list:
    raw = os.environ.get("LFME_ALLOW_CIDRS", "").strip()
    out = list(_loopback_cidrs())
    for p in raw.split(","):
        p = p.strip()
        if not p:
            continue
        try:
            out.append(ipaddress.ip_network(p, strict=False))
        except ValueError:
            continue
    return out


def allow_hosts() -> set[str]:
    raw = os.environ.get("LFME_ALLOW_HOSTS", "").strip()
    base = {"localhost", "127.0.0.1", "::1", "[::1]"}
    for h in raw.split(","):
        h = h.strip().lower()
        if h:
            base.add(h)
    return base


def peer_ip(req) -> str | None:
    """전송 계층 피어만(X-Forwarded-For 는 신뢰하지 않음)."""
    try:
        tr = req.transport
        if tr is not None:
            pn = tr.get_extra_info("peername")
            if pn:
                return str(pn[0])
    except Exception:
        pass
    r = getattr(req, "remote", None)
    return str(r) if r else None


def client_ip(req) -> str | None:
    """접속자 주소. 피어가 LFME_TRUSTED_PROXIES 에 있을 때만 X-Forwarded-For 의 오른쪽부터 첫 비-프록시 주소를 쓴다(C-L4).
    그 밖에는 전송 계층 피어만 — 임의 클라이언트가 헤더로 주소를 속일 수 없다."""
    peer = peer_ip(req)
    px = trusted_proxies()
    if not _in(peer, px):
        return peer
    xff = req.headers.get("X-Forwarded-For", "")
    for part in reversed([x.strip() for x in xff.split(",") if x.strip()]):
        try:
            ipaddress.ip_address(part[7:] if part.startswith("::ffff:") else part)
        except ValueError:
            return None            # 형식이 이상하면 허용하지 않음(fail-closed)
        if not _in(part, px):
            return part
    return peer


def peer_ok(req) -> bool:
    ip = client_ip(req)
    if not ip:
        return False
    if ip.startswith("::ffff:"):
        ip = ip[7:]
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in n for n in allow_cidrs())


def _host_name(host: str) -> str:
    h = (host or "").strip().lower()
    if not h:
        return ""
    if h.startswith("["):
        end = h.find("]")
        return h[: end + 1] if end > 0 else h
    # host:port (not IPv6)
    if h.count(":") == 1:
        return h.split(":", 1)[0]
    return h


_TS_V4 = ipaddress.ip_network("100.64.0.0/10")          # Tailscale CGNAT
_TS_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")       # Tailscale ULA


def _ip_literal_host_ok(name: str) -> bool:
    """D-L1: Host 가 IP 리터럴이면 DNS rebinding 이 불가능하다. loopback·Tailscale(100.64.0.0/10, fd7a:115c:a1e0::/48)은 허용,
    사설 LAN 대역은 LFME_ALLOW_CIDRS(허용 피어 대역)에 들어 있을 때만 허용. 접속자 IP 검사(peer_ok)는 그대로."""
    n = name[1:-1] if name.startswith("[") and name.endswith("]") else name
    try:
        ip = ipaddress.ip_address(n)
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip in _TS_V4 or ip in _TS_V6:
        return True
    if ip.is_private:
        return any(ip.version == net.version and ip in net for net in allow_cidrs())
    return False


def host_ok(req) -> bool:
    name = _host_name(req.headers.get("Host") or req.host or "")
    if not name:
        return False
    allowed = allow_hosts()
    if name in allowed:
        return True
    if _ip_literal_host_ok(name):
        return True
    # bare ipv6 without brackets
    if name.startswith("::") and f"[{name}]" in allowed:
        return True
    # C-H1b: Tailscale MagicDNS 이름(*.ts.net)은 기본 허용 — tailnet 이름(예: accel-agi.tail17353a.ts.net:8188)으로 계속 접속되게.
    # LFME_ALLOW_TSNET=0 이면 끔(그러면 LFME_ALLOW_HOSTS 에 적어야 함).
    if name.endswith(".ts.net") and os.environ.get("LFME_ALLOW_TSNET", "1").strip().lower() not in ("0", "off", "no", "false"):
        return True
    return False


def origin_ok(req, state_changing: bool) -> bool:
    if req.headers.get("Sec-Fetch-Site", "") == "cross-site":
        return False
    o = req.headers.get("Origin")
    if o:
        if o == "null":
            return False
        if urlsplit(o).netloc.lower() != (req.host or "").lower():
            return False
    if state_changing and req.headers.get("X-LFME") != "1":
        return False
    return True


def _err(status: int, msg: str, **extra):
    body = {"error": msg, **extra}
    return web.json_response(body, status=status, headers=dict(NO_STORE))


def gate_public(req, state_changing: bool = False):
    """로그인 전에도 적용: IP + Host + CSRF."""
    if not peer_ok(req):
        return _err(403, "forbidden")
    if not host_ok(req):
        return _err(403, "forbidden")
    if not origin_ok(req, state_changing):
        return _err(403, "다른 출처 요청은 막혀 있어요(X-LFME 헤더 필요)" if state_changing else "forbidden")
    return None


# ---------- password hash ----------
def _kdf(pw: bytes, salt: bytes, kdf: str, params: dict) -> bytes:
    if kdf == "argon2id":
        from argon2.low_level import Type, hash_secret_raw
        return hash_secret_raw(pw, salt, time_cost=int(params.get("t", 3)),
                               memory_cost=int(params.get("m", 65536)),
                               parallelism=int(params.get("p", 1)),
                               hash_len=32, type=Type.ID)
    n = int(params.get("n", 2 ** 14))
    r = int(params.get("r", 8))
    p = int(params.get("p", 1))
    if not (2 ** 12 <= n <= 2 ** 21) or n & (n - 1) or not (1 <= r <= 32) or not (1 <= p <= 16):
        raise ValueError("scrypt 매개변수가 범위 밖이에요")
    # OpenSSL 기본 메모리 한도(~32MiB)보다 크게 필요하면 maxmem 을 명시(128*n*r + 여유).
    need = 128 * r * (n + p + 2) + (16 << 20)
    return hashlib.scrypt(pw, salt=salt, n=n, r=r, p=p, dklen=32, maxmem=need)


def _has_argon2() -> bool:
    try:
        import argon2.low_level  # noqa: F401
        return True
    except ImportError:
        return False


PW_MIN = 12
SCRYPT_N = 2 ** 17      # C-I1: OWASP 최소(n=2^17, r=8, p=1 ≈ 128MiB). 매개변수는 해시 파일에 같이 저장되어 옛 파일도 그대로 검증됨.
_COMMON = {"password", "passw0rd", "p@ssw0rd", "qwerty", "qwertyuiop", "letmein", "welcome", "iloveyou", "admin", "administrator",
           "changeme", "default", "comfyui", "lfme", "logfreely", "monkey", "dragon", "football", "baseball", "abc123", "trustno1"}


def check_password_strength(password) -> None:
    """C-I1: 12자 이상, 서로 다른 글자 5개 이상, 흔한 비밀번호(+숫자·기호 덧붙임)·단순 반복/연속 거부. 통과 못 하면 ValueError."""
    if not isinstance(password, str) or len(password) < PW_MIN or len(password.encode()) > 1024:
        raise ValueError(f"비밀번호는 {PW_MIN}자 이상이어야 해요(문장형 권장)")
    low = password.lower()
    core = re.sub(r"[^a-z]+", "", low)
    if len(set(low)) < 5 or low.isdigit() or low in _COMMON or (core in _COMMON and len(low) - len(core) <= 4) or \
            any(c * 5 in low for c in set(low)) or low in ("1234567890123", "0123456789012", "abcdefghijkl", "qwertyuiopas"):
        raise ValueError("너무 흔하거나 단순한 비밀번호예요")
    seq = "0123456789abcdefghijklmnopqrstuvwxyz"
    if any(low[i:i + 6] in seq or low[i:i + 6] in seq[::-1] for i in range(len(low) - 5)) and len(set(low)) < 9:
        raise ValueError("너무 흔하거나 단순한 비밀번호예요")


def make_hash(password: str, scrypt_n: int | None = None) -> str:
    """scrypt_n 은 시험·저사양 장비용(기본 2^17). 해시 파일에 같이 저장된다."""
    check_password_strength(password)
    n = int(scrypt_n or SCRYPT_N)
    salt = os.urandom(16)
    pw = password.encode()
    try:
        if _has_argon2():
            digest = _kdf(pw, salt, "argon2id", {})
            return (f"lfme-pw-v1\nkdf=argon2id\nt=3\nm=65536\np=1\n"
                    f"salt={salt.hex()}\nhash={digest.hex()}\n")
        digest = _kdf(pw, salt, "scrypt", {"n": n, "r": 8, "p": 1})
        return (f"lfme-pw-v1\nkdf=scrypt\nn={n}\nr=8\np=1\n"
                f"salt={salt.hex()}\nhash={digest.hex()}\n")
    finally:
        pw = None


def _parse_hash_file(text: str) -> tuple[str, dict, bytes, bytes]:
    kv = {}
    for line in text.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            kv[k.strip()] = v.strip()
    kdf = kv.get("kdf") or "scrypt"
    salt = bytes.fromhex(kv["salt"])
    digest = bytes.fromhex(kv["hash"])
    return kdf, kv, salt, digest


def verify_password(password: str, text: str) -> bool:
    try:
        kdf, kv, salt, digest = _parse_hash_file(text)
    except (KeyError, ValueError):
        return False
    pw = password.encode() if isinstance(password, str) else b""
    try:
        got = _kdf(pw, salt, kdf, kv)
        return hmac.compare_digest(got, digest)
    except Exception:
        return False
    finally:
        pw = None


def write_password_file(path: str, password: str, scrypt_n: int | None = None) -> None:
    blob = make_hash(password, scrypt_n)
    d = os.path.dirname(path) or "."
    os.makedirs(d, mode=0o755, exist_ok=True)
    tmp = path + ".tmp-" + secrets.token_hex(6)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    # C-L2: 이미 있는 파일의 그룹과 0640 은 유지(설치가 root:서비스그룹 0640 으로 둠). 그 밖의 권한 비트는 안 가져옴.
    mode, gid = 0o600, -1
    try:
        old = os.lstat(path)
        if stat.S_ISREG(old.st_mode):
            mode = 0o640 if (old.st_mode & 0o040) else 0o600
            gid = old.st_gid
    except OSError:
        pass
    try:
        with os.fdopen(fd, "w") as f:
            f.write(blob)
            f.flush()
            if gid != -1:
                try:
                    os.fchown(f.fileno(), -1, gid)
                except OSError:
                    mode = 0o600
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _load_pw_text() -> str | None:
    p = password_path()
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            st = os.fstat(fd)
            if not (st.st_mode & 0o170000 == 0o100000):  # regular
                return None
            return os.read(fd, 4096).decode()
        finally:
            os.close(fd)
    except OSError:
        return None


def password_configured() -> bool:
    """비밀번호 파일이 '있으면' 설정됨(V-L1: 못 읽는 파일·심볼릭 링크도 있음으로 보고 닫힌 실패 — 로그인은 실패하고 설정도 안 열림)."""
    return os.path.lexists(password_path())


# ---------- sessions / rate limit ----------
def _purge_sess():
    ttl, life = session_ttl(), max_life()
    now = time.monotonic()
    dead = [t for t, s in _SESS.items() if now - s["last"] > ttl or now - s.get("created", s["last"]) > life]
    for t in dead:
        _SESS.pop(t, None)


def new_session(ip: str) -> str:
    tok = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _LOCK:
        _purge_sess()
        _SESS[tok] = {"last": now, "created": now, "ip": ip}
    return tok


def drop_session(tok: str | None) -> None:
    if not tok:
        return
    with _LOCK:
        _SESS.pop(tok, None)


def session_ok(req) -> bool:
    tok = req.cookies.get(COOKIE)
    if not tok:
        return False
    with _LOCK:
        _purge_sess()
        s = _SESS.get(tok)
        if not s:
            return False
        s["last"] = time.monotonic()
        return True


def https_request(req) -> bool:
    """HTTPS 로 들어온 요청인가. 신뢰 프록시(LFME_TRUSTED_PROXIES)가 보낸 X-Forwarded-Proto: https 도 인정(C-I4)."""
    try:
        if req.secure or (req.scheme or "").endswith("s"):
            return True
        if _in(peer_ip(req), trusted_proxies()):
            return req.headers.get("X-Forwarded-Proto", "").split(",")[-1].strip().lower() == "https"
    except Exception:
        pass
    return False


def cookie_header(tok: str, req, clear: bool = False) -> str:
    secure = "; Secure" if https_request(req) else ""
    if clear:
        return f"{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0{secure}"
    return f"{COOKIE}={tok}; Path=/; HttpOnly; SameSite=Strict{secure}"


def _ip_key(req) -> str:
    """잠금 단위(C-L4): 신뢰 프록시 뒤에서는 접속자 주소, 아니면 피어 주소."""
    return client_ip(req) or peer_ip(req) or "?"


def login_allowed(req) -> tuple[bool, float]:
    """속도 제한: 1분에 5회 실패, 이후 지수 백오프. (allowed, retry_after_s)."""
    ip = _ip_key(req)
    now = time.monotonic()
    with _LOCK:
        until = _BACKOFF_UNTIL.get(ip, 0)
        if now < until:
            return False, until - now
        recent = [t for t in _FAILS.get(ip, []) if now - t < _FAIL_WINDOW]
        _FAILS[ip] = recent
        if len(recent) >= _FAIL_MAX:
            extra = min(60.0, 2 ** (len(recent) - _FAIL_MAX))  # 1,2,4,... cap 60
            _BACKOFF_UNTIL[ip] = now + extra
            return False, extra
        return True, 0.0


def record_failure(req) -> None:
    ip = _ip_key(req)
    now = time.monotonic()
    with _LOCK:
        _FAILS.setdefault(ip, []).append(now)
        recent = [t for t in _FAILS[ip] if now - t < _FAIL_WINDOW]
        _FAILS[ip] = recent
        if len(recent) >= _FAIL_MAX:
            extra = min(60.0, 2 ** (len(recent) - _FAIL_MAX))
            _BACKOFF_UNTIL[ip] = now + extra


def record_success(req) -> None:
    ip = _ip_key(req)
    with _LOCK:
        _FAILS.pop(ip, None)
        _BACKOFF_UNTIL.pop(ip, None)


def try_login(req, password: str) -> bool:
    text = _load_pw_text()
    if text is None:
        # 설정 안 됨: 추측 방지용으로 더미 비교 후 실패
        hmac.compare_digest(hashlib.sha256(b"x").digest(), hashlib.sha256(b"y").digest())
        return False
    return verify_password(password or "", text)


def require_session(req):
    g = gate_public(req, state_changing=req.method not in ("GET", "HEAD"))
    if g is not None:
        return g
    if not session_ok(req):
        return _err(401, "locked")
    return None


# ---------- handlers ----------
async def auth_status(req):
    g = gate_public(req, False)
    if g is not None:
        return g
    return web.json_response(
        {"locked": not session_ok(req), "configured": password_configured()},
        headers=dict(NO_STORE),
    )


async def login_handler(req):
    g = gate_public(req, True)
    if g is not None:
        return g
    ok, wait = login_allowed(req)
    if not ok:
        extra = {}
        if not trusted_proxies() and _in(peer_ip(req), _loopback_cidrs()) and any(
                h in req.headers for h in ("X-Forwarded-For", "Forwarded", "X-Real-IP")):
            extra["hint"] = "프록시 뒤에서는 모든 접속이 같은 주소로 보여 함께 잠겨요(LFME_TRUSTED_PROXIES 설정)"
        return _err(429, "잠시 뒤에 다시 시도하세요", retry_after=round(wait, 1), **extra)
    try:
        body = await req.json()
        pw = body.get("password") if isinstance(body, dict) else None
    except Exception:
        return _err(400, "JSON 이 필요해요")
    if not password_configured() or not try_login(req, pw if isinstance(pw, str) else ""):
        record_failure(req)
        return _err(401, "비밀번호가 틀렸거나 아직 설정되지 않았어요")
    record_success(req)
    tok = new_session(_ip_key(req))
    resp = web.json_response({"ok": True, "ttl": session_ttl(), "max_life": max_life()}, headers=dict(NO_STORE))
    resp.headers["Set-Cookie"] = cookie_header(tok, req)
    return resp


async def logout_handler(req):
    g = gate_public(req, True)
    if g is not None:
        return g
    drop_session(req.cookies.get(COOKIE))
    resp = web.json_response({"ok": True, "locked": True}, headers=dict(NO_STORE))
    resp.headers["Set-Cookie"] = cookie_header("", req, clear=True)
    return resp


PUBLIC = {
    ("GET", "/lfme/auth"),
    ("POST", "/lfme/login"),
    ("POST", "/lfme/logout"),
    ("POST", "/lfme/setup"),       # firstrun: 자체 검사(입구 + 이미 설정됐으면 409, 비밀번호 있으면 그 비밀번호)
}


_SCAN_WARNED: set = set()


def prompt_scan_limit() -> int:
    """/prompt 본문을 살펴볼 최대 크기(바이트). D-I2: LFME_PROMPT_SCAN_MAX_MB 가 정수가 아니면 경고 후 64, 1 보다 작으면 1."""
    raw = os.environ.get("LFME_PROMPT_SCAN_MAX_MB", "64").strip()
    try:
        mb = int(raw)
    except ValueError:
        if raw not in _SCAN_WARNED:
            _SCAN_WARNED.add(raw)
            print(f"[LFME] LFME_PROMPT_SCAN_MAX_MB={raw!r} 는 정수가 아니에요 — 기본 64MiB 를 써요", file=sys.stderr)
        mb = 64
    return max(1, mb) << 20


def _lfme_node_names() -> frozenset:
    try:
        from .nodes import NODE_CLASS_MAPPINGS
        return frozenset(NODE_CLASS_MAPPINGS)
    except Exception:
        return frozenset()


def _replacement_is_lfme(class_type: str) -> bool:
    """D-I4: class_type 이 ComfyUI node_replace_manager 에서 LFME 노드로 교체되도록 등록됐나(게이트는 교체 훅보다 먼저 보므로 LFME 로 본다)."""
    try:
        srv = sys.modules.get("server")
        ps = getattr(getattr(srv, "PromptServer", None), "instance", None)
        nrm = getattr(ps, "node_replace_manager", None)
        if nrm is None:
            return False
        if hasattr(nrm, "get_replacement"):
            lst = nrm.get_replacement(class_type)
        else:
            reps = getattr(nrm, "_replacements", None)
            lst = reps.get(class_type) if isinstance(reps, dict) else None
        names = _lfme_node_names()
        for r in (lst or []):
            new = getattr(r, "new_node_id", None)
            if isinstance(new, str) and (new in names or new.startswith("LFME")):
                return True
    except Exception:
        pass
    return False


def graph_has_lfme(graph) -> bool:
    """API 형식 그래프({노드id: {class_type, inputs}})에 LFME 노드가 있나. 부분 그래프 정의(definitions.subgraphs)도 본다.
    D-I4: LFME 노드로 교체되도록 등록된 옛 이름도 LFME 로 본다."""
    names = _lfme_node_names()
    stack = [graph]
    while stack:
        g = stack.pop()
        if isinstance(g, dict):
            ct = g.get("class_type")
            if isinstance(ct, str) and (ct in names or ct.startswith("LFME") or _replacement_is_lfme(ct)):
                return True
            stack.extend(g.values())
        elif isinstance(g, list):
            stack.extend(g)
    return False


class _ReplayPayload:
    """D-I3: 이미 읽은 본문을 다시 내주는 스트림(aiohttp 내부 캐시 속성이 없을 때 처리기가 같은 바이트를 보게)."""

    def __init__(self, data: bytes):
        self._data = data
        self._pos = 0

    async def readany(self):
        chunk, self._pos = self._data[self._pos:], len(self._data)
        return chunk

    async def read(self, n: int = -1):
        if n is None or n < 0:
            return await self.readany()
        chunk = self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def at_eof(self) -> bool:
        return self._pos >= len(self._data)

    def exception(self):
        return None

    def set_read_chunk_size(self, n: int) -> None:
        pass


def _cached_body(req):
    try:
        return req._read_bytes
    except AttributeError:
        return None


def _store_body(req, data: bytes) -> None:
    """읽은 본문을 aiohttp 캐시에 넣는다. 캐시 속성(비공개 _read_bytes)이 없으면 페이로드를 재생 스트림으로 바꾼다."""
    try:
        req._read_bytes = data
        return
    except AttributeError:
        pass
    try:
        req._payload = _ReplayPayload(data)
    except AttributeError:
        raise RuntimeError("본문 캐시를 둘 곳이 없어요")


def _aiohttp_body_cache_ok() -> bool:
    """시작 자가 점검: aiohttp Request 가 본문 캐시(_read_bytes)나 페이로드(_payload)를 갖고 있나."""
    try:
        return hasattr(web.BaseRequest, "_read_bytes") or hasattr(web.BaseRequest, "_payload")
    except Exception:
        return False


_BODY_CACHE_OK = _aiohttp_body_cache_ok()
if not _BODY_CACHE_OK:
    print("[LFME] aiohttp Request 에 본문 캐시가 보이지 않아요 — /prompt 게이트는 닫힌 쪽(400)으로 동작해요", file=sys.stderr)


class _TooLarge(Exception):
    pass


async def _read_capped(req, limit: int) -> bytes:
    """본문을 limit 바이트까지만 읽는다(넘는 순간 중단 → _TooLarge). 읽은 것은 aiohttp 캐시(req._read_bytes)에 넣어 뒤 핸들러가 같은 바이트를 본다.
    Content-Length 가 있으면 읽기 전에 먼저 본다(청크 전송은 오는 대로 센다)."""
    cl = req.content_length
    if cl is not None and cl > limit:
        raise _TooLarge
    cached = _cached_body(req)
    if cached is not None:
        if len(cached) > limit:
            raise _TooLarge
        return cached
    body = bytearray()
    while True:
        chunk = await req.content.readany()
        body.extend(chunk)
        if len(body) > limit:
            raise _TooLarge
        if not chunk:
            break
    data = bytes(body)
    _store_body(req, data)
    return data


def _dup_hook_factory(flag: dict):
    def hook(pairs):
        d = {}
        for k, v in pairs:
            if k in d:
                flag["dup"] = True
            d[k] = v
        return d
    return hook


def _locked_response():
    return web.json_response(
        {"error": {"type": "lfme_vault_locked",
                   "message": "LFME 노드가 들어 있는 워크플로예요. 왼쪽 사이드바의 '암호화 보관함'에서 먼저 로그인한 뒤 다시 실행하세요.",
                   "details": ""},
         "node_errors": {}},
        status=401, headers=dict(NO_STORE))


def _bad_body(why: str):
    return web.json_response(
        {"error": {"type": "lfme_bad_prompt_body",
                   "message": f"/prompt 본문을 읽을 수 없어요({why}). ComfyUI 도 이런 본문은 실행하지 못해요.", "details": ""},
         "node_errors": {}},
        status=400, headers=dict(NO_STORE))


async def _prompt_gate(req):
    """C-H1: POST /prompt 본문의 그래프에 LFME 노드가 있으면 peer + 보관함 세션을 요구(X-LFME 는 요구하지 않음 — ComfyUI 프런트는 안 보냄).
    상한(LFME_PROMPT_SCAN_MAX_MB)을 넘는 본문은 413(닫힌 실패). D-M2: 우리가 확실히 해석할 수 없는 본문
    (JSON 해석 실패·중복 키·비UTF-8 charset)은 원문을 다시 훑지 않고 바로 400."""
    limit = prompt_scan_limit()
    if not _BODY_CACHE_OK:
        return _bad_body("본문 캐시 자가 점검 실패")
    try:
        raw = await _read_capped(req, limit)
    except _TooLarge:
        return _err(413, f"/prompt 본문이 상한({limit >> 20} MiB)을 넘어요")
    except Exception:
        return _bad_body("본문 읽기 실패")          # D-I3: 닫힌 실패
    charset = None
    try:
        charset = req.charset
    except Exception:
        pass
    if charset and charset.lower().replace("_", "-") not in ("utf-8", "utf8"):
        return _bad_body("UTF-8 이 아닌 문자 인코딩")
    flag: dict = {}
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_dup_hook_factory(flag))
    except Exception:
        return _bad_body("JSON 해석 실패")
    if flag.get("dup"):
        return _bad_body("중복 키")
    if not (isinstance(data, dict) and graph_has_lfme(data.get("prompt"))):
        return None
    if not peer_ok(req):
        return _err(403, "forbidden")
    if not session_ok(req):
        return _locked_response()
    # D-M3: 세션이 있어도 같은 tailnet 의 다른 웹 서비스(same-site)에서 온 요청이면 거부 — Origin 이 Host 와 같아야 함(X-LFME 는 요구하지 않음)
    if not origin_ok(req, False):
        return _err(403, "forbidden")
    return None


@web.middleware
async def middleware(req, handler):
    path = req.path
    # C-H1b: Host 허용 목록은 모든 라우트에(DNS rebinding 으로 /prompt·/view 가 열리지 않게)
    if not host_ok(req):
        return _err(403, "forbidden")
    # ComfyUI 는 /api 접두를 붙이기도 함
    p = path[4:] if path.startswith("/api/") else path
    if req.method == "POST" and p == "/prompt":
        err = await _prompt_gate(req)
        if err is not None:
            return err
    if path.startswith("/api/lfme/"):
        path = path[4:]
    if path.startswith("/lfme/"):
        key = (req.method, path.split("?", 1)[0])
        if key in PUBLIC:
            return await handler(req)
        err = require_session(req)
        if err is not None:
            return err
    return await handler(req)
