"""LFMEv2 독립 모듈 (log-freely v2.36.1 core/mediacrypt.py + core/dbkey.py 에서 필요한 부분만 옮김).

LF 와 비트 단위로 호환:
- 파일 키  = HKDF-SHA256(마스터 32B, salt=b"log-freely", info="log-freely-media-v<키버전>:<주인>:<자산>")
- 조각 키  = HKDF-SHA256(파일 키, salt=헤더 salt 16B, info=b"lfme2-chunk")
- 헤더 40B = "LFME" 00 02 키버전 log2(16) 원본크기(u64 BE) salt16 nonce접두사7 00
- 조각 i   = AES-256-GCM(평문 ≤64KiB) + tag16, nonce = 접두사7 ‖ i(u32 BE) ‖ last(1)
- AAD      = 헤더 40B ‖ info.  빈 파일 = 빈 조각 1개(tag 만).
- v1(읽기만) = "LFME" 키버전(≥1) nonce12 + GCM(전체)+tag, AAD = 머리 17B ‖ info. 크기 상한 V1_MAX.

규칙: 키 바이트는 로그·예외·repr 에 넣지 않는다. 검증 전 평문은 내보내지 않는다(조각 단위 검증).
파일은 O_NOFOLLOW 로 연다(마지막 경로 요소가 심볼릭 링크면 거부). 의존성: 표준 라이브러리 + cryptography.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import stat

MAGIC = b"LFME"
SALT = b"log-freely"
KEY_VERSION = 1
V1_HDR = len(MAGIC) + 1 + 12
V1_MAX = int(os.environ.get("LFME_V1_MAX_MB", "16")) * 1024 * 1024     # L-1: v1 은 통째 검증이라 상한
TAG = 16
V2_HDR = 40
V2_FMT = 2
CHUNK_LOG2 = 16
CHUNK = 1 << CHUNK_LOG2
BATCH = 16                       # 한 번에 읽는 조각 수(1 MiB): 시스템 호출 수 줄임
_V2_INFO = b"lfme2-chunk"

DEFAULT_OWNER = "comfyui"
DEFAULT_ASSET = "media"


class LFMEError(RuntimeError):
    """형식·변조·키 문제. 메시지에 키 값은 없다."""


def hkdf(master: bytes, info: bytes, n: int = 32, salt: bytes = SALT) -> bytes:
    """RFC 5869 HKDF-SHA256 (LF core/dbkey.hkdf 와 같음)."""
    prk = hmac.new(salt, master, hashlib.sha256).digest()
    out, t, i = b"", b"", 1
    while len(out) < n:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:n]


def info(owner, asset: str, version: int = KEY_VERSION) -> bytes:
    """I-3: 자산에는 ':' 를 금지한다 → 'owner:asset' 을 마지막 ':' 로 나누면 하나로만 풀림(LF 자산 id 에는 ':' 없음)."""
    owner, asset = str(owner), str(asset)
    if ":" in asset:
        raise LFMEError("asset 에는 ':' 를 쓸 수 없어요")
    for v in (owner, asset):
        if not v or any(c in v for c in "\x00\n\r") or len(v) > 256:
            raise LFMEError("owner/asset 값이 올바르지 않아요")
    return f"log-freely-media-v{version}:{owner}:{asset}".encode()


def _weak(m: bytes) -> bool:
    """I-4: 전부 같은 바이트·반복 같은 약한 키 거부(무작위 32B 는 서로 다른 바이트가 보통 30개 안팎)."""
    return len(set(m)) < 12


def parse_master(raw: bytes) -> bytes:
    """credential 내용 → 32B 마스터. 64자리 16진수(LF 와 같은 표기) 또는 raw 32B."""
    s = raw.strip()
    m = None
    if len(s) == 64:
        try:
            m = bytes.fromhex(s.decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            m = None
    if m is None and len(raw) == 32:
        m = bytes(raw)
    if m is None:
        raise LFMEError("키 파일 형식이 틀려요(64자리 16진수 또는 32바이트여야 함)")
    if _weak(m):
        raise LFMEError("키가 너무 약해요(무작위 키가 아님)")
    return m


def fingerprint(master: bytes) -> str:
    """비밀이 아닌 키 지문(16자리). 복구 후 같은 키인지 확인용. 키를 되돌릴 수 없음."""
    return hashlib.sha256(b"lfme-fingerprint-v1\x00" + bytes(master)).hexdigest()[:16]


def _aead(key: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise LFMEError("cryptography 패키지가 없어요") from None
    return AESGCM(key)


class Key:
    """마스터 키 보관(repr 에 키 없음)."""
    __slots__ = ("_m", "kid", "_fk")

    def __init__(self, master: bytes, kid: str = "default"):
        if len(master) != 32:
            raise LFMEError("마스터 키는 32바이트여야 해요")
        self._m = bytes(master)
        self.kid = kid
        self._fk = {}

    def __repr__(self):
        return f"<lfme.Key {self.kid}>"

    __str__ = __repr__

    def file_key(self, owner, asset: str, ver: int) -> bytes:
        k = (str(owner), str(asset), ver)
        fk = self._fk.get(k)
        if fk is None:
            fk = self._fk[k] = hkdf(self._m, info(owner, asset, ver))
        return fk

    def fingerprint(self) -> str:
        return fingerprint(self._m)


def _nonce(prefix: bytes, i: int, last: bool) -> bytes:
    return prefix + i.to_bytes(4, "big") + (b"\x01" if last else b"\x00")


def _n(size: int, log2: int = CHUNK_LOG2) -> int:
    return max(1, -(-size // (1 << log2)))


def v2_total(size: int, log2: int = CHUNK_LOG2) -> int:
    return V2_HDR + size + _n(size, log2) * TAG


def parse_header(h: bytes):
    """→ (키버전, log2, 원본 크기, salt, 접두사). v2 가 아니면 LFMEError."""
    if len(h) < V2_HDR or h[:4] != MAGIC or h[4] != 0:
        raise LFMEError("LFMEv2 파일이 아니에요")
    if h[5] != V2_FMT or h[39] != 0 or not (12 <= h[7] <= 20):
        raise LFMEError("모르는 LFME 형식이에요(확장 머리)")
    return h[6], h[7], int.from_bytes(h[8:16], "big"), h[16:32], h[32:39]


def format_of_bytes(h: bytes) -> str:
    """'v2' | 'v1' | 'plain' | 'damaged'."""
    if h[:4] != MAGIC:
        return "plain"
    if len(h) > 4 and h[4] == 0:
        return "v2" if len(h) >= V2_HDR + TAG else "damaged"
    return "v1" if len(h) >= V1_HDR + TAG else "damaged"


def seal_iter(src, size: int, key: Key, owner=DEFAULT_OWNER, asset: str = DEFAULT_ASSET, ver: int = KEY_VERSION):
    """v2 암호문 조각을 내놓는다. src = bytes 또는 read(n) 가능한 객체. 크기는 미리 알아야 함(머리가 AAD)."""
    size = int(size)
    h = MAGIC + bytes([0, V2_FMT, ver, CHUNK_LOG2]) + size.to_bytes(8, "big") + os.urandom(16) + os.urandom(7) + b"\x00"
    _, log2, _, salt, pre = parse_header(h)
    aad = h + info(owner, asset, ver)
    a = _aead(hkdf(key.file_key(owner, asset, ver), _V2_INFO, salt=salt))
    n = _n(size, log2)
    mv = memoryview(src) if isinstance(src, (bytes, bytearray, memoryview)) else None
    yield h
    got = 0
    i = 0
    while i < n:
        k = min(BATCH, n - i)
        want = min(k * CHUNK, size - got)
        if mv is not None:
            blk = mv[got:got + want]
        else:
            buf = bytearray()
            while len(buf) < want:
                x = src.read(want - len(buf))
                if not x:
                    break
                buf += x
            blk = memoryview(buf)
        if len(blk) != want:
            raise LFMEError("원본이 말한 크기보다 짧아요")
        out = []
        off = 0
        for j in range(i, i + k):
            w = min(CHUNK, size - got)
            out.append(a.encrypt(_nonce(pre, j, j == n - 1), blk[off:off + w], aad))
            off += w
            got += w
        i += k
        yield b"".join(out)
    if mv is None and src.read(1):
        raise LFMEError("원본이 말한 크기보다 길어요")


def seal(data: bytes, key: Key, owner=DEFAULT_OWNER, asset: str = DEFAULT_ASSET) -> bytes:
    data = bytes(data)
    return b"".join(seal_iter(data, len(data), key, owner, asset))


class Reader:
    """v2 파일 객체 하나: 머리·길이 검사 → 조각마다 검증한 평문만. 범위 읽기 지원."""

    def __init__(self, f, file_size: int, key: Key, owner=DEFAULT_OWNER, asset: str = DEFAULT_ASSET):
        f.seek(0)
        h = f.read(V2_HDR)
        ver, log2, size, salt, pre = parse_header(h)
        if v2_total(size, log2) != file_size:
            raise LFMEError("파일 길이가 머리와 안 맞아요(잘림·덧붙임)")
        self.f, self.size, self.pre = f, size, pre
        self.c = 1 << log2
        self.n = _n(size, log2)
        self.aad = h + info(owner, asset, ver)
        self.a = _aead(hkdf(key.file_key(owner, asset, ver), _V2_INFO, salt=salt))

    def _dec(self, i: int, ct) -> bytes:
        try:
            return self.a.decrypt(_nonce(self.pre, i, i == self.n - 1), ct, self.aad)
        except Exception:
            raise LFMEError(f"조각 #{i} 을 열 수 없어요(변조·키·주인/자산 불일치)") from None

    def chunk(self, i: int) -> bytes:
        plen = min(self.c, self.size - i * self.c)
        self.f.seek(V2_HDR + i * (self.c + TAG))
        return self._dec(i, self.f.read(plen + TAG))

    def iter_chunks(self, first: int = 0, last: int | None = None, batch: int = BATCH):
        """조각 first..last(포함) 를 batch 개씩 한 번에 읽어 복호화. 조각마다 검증 후에만 내놓음."""
        last = self.n - 1 if last is None else last
        i = first
        cs = self.c + TAG
        self.f.seek(V2_HDR + i * cs)
        while i <= last:
            k = min(batch, last - i + 1)
            blob = self.f.read(k * cs)
            mv = memoryview(blob)
            out = []
            off = 0
            for j in range(i, i + k):
                plen = min(self.c, self.size - j * self.c)
                out.append(self._dec(j, mv[off:off + plen + TAG]))
                off += plen + TAG
            yield out
            i += k

    def iter(self):
        if self.size == 0:
            self.chunk(0)
            return
        for out in self.iter_chunks():
            yield from out

    def iter_range(self, start: int, end: int):
        """평문 바이트 [start, end] (포함) 를 내놓음."""
        if self.size == 0 or start > end:
            return
        c = self.c
        fi, li = start // c, end // c
        for out in self.iter_chunks(fi, li):
            for pt in out:
                base = fi * c
                lo = max(0, start - base)
                hi = min(len(pt), end - base + 1)
                fi += 1
                if hi > lo:
                    yield pt[lo:hi] if (lo or hi != len(pt)) else pt


def open_ro(path) -> int:
    """L-2: 마지막 요소가 심볼릭 링크면 거부(O_NOFOLLOW), 일반 파일만. → fd."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError as e:
        raise LFMEError(f"파일을 열 수 없어요({e.strerror})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise LFMEError("일반 파일이 아니에요")
        os.set_blocking(fd, True)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _as_file(src):
    """path | fd(int) | 파일 객체 → (파일 객체, 닫아야 하나)."""
    if isinstance(src, int):
        return os.fdopen(os.dup(src), "rb", buffering=0), True
    if hasattr(src, "read") and hasattr(src, "seek"):
        return src, False
    return os.fdopen(open_ro(src), "rb", buffering=0), True


def unseal(blob: bytes, key: Key, owner=DEFAULT_OWNER, asset: str = DEFAULT_ASSET) -> bytes:
    import io
    fmt = format_of_bytes(blob[:V2_HDR + TAG])
    if fmt == "v2":
        return b"".join(Reader(io.BytesIO(blob), len(blob), key, owner, asset).iter())
    if fmt == "v1":
        if len(blob) > V1_MAX:
            raise LFMEError("v1 파일이 너무 커요(상한 초과)")
        ver, nonce = blob[4], blob[5:V1_HDR]
        aad = blob[:V1_HDR] + info(owner, asset, ver)
        try:
            return _aead(key.file_key(owner, asset, ver)).decrypt(nonce, blob[V1_HDR:], aad)
        except Exception:
            raise LFMEError("v1 파일을 열 수 없어요(변조·키·주인/자산 불일치)") from None
    raise LFMEError("LFME 암호화 파일이 아니에요" if fmt == "plain" else "LFME 파일이 손상됐어요(잘림)")


def open_reader(f, key: Key, owner=DEFAULT_OWNER, asset: str = DEFAULT_ASSET):
    """열린 파일 → ('v2', Reader) | ('v1', 평문 bytes). v1 은 크기 상한 검사 후 통째 검증."""
    size = os.fstat(f.fileno()).st_size
    f.seek(0)
    h = f.read(V2_HDR + TAG)
    fmt = format_of_bytes(h)
    if fmt == "v1":
        if size > V1_MAX:
            raise LFMEError("v1 파일이 너무 커요(상한 초과)")
        f.seek(0)
        return "v1", unseal(f.read(), key, owner, asset)
    if fmt != "v2":
        raise LFMEError("LFME 암호화 파일이 아니에요" if fmt == "plain" else "LFME 파일이 손상됐어요(잘림)")
    return "v2", Reader(f, size, key, owner, asset)


def plain_size(f) -> int:
    """머리만 보고 평문 크기(v2). v1 은 파일 크기 - 33. 검증 아님."""
    size = os.fstat(f.fileno()).st_size
    f.seek(0)
    h = f.read(V2_HDR + TAG)
    fmt = format_of_bytes(h)
    if fmt == "v2":
        return parse_header(h)[2]
    if fmt == "v1":
        return max(0, size - V1_HDR - TAG)
    raise LFMEError("LFME 암호화 파일이 아니에요" if fmt == "plain" else "LFME 파일이 손상됐어요(잘림)")


def unseal_file_to(path, out, key: Key, owner=DEFAULT_OWNER, asset: str = DEFAULT_ASSET) -> int:
    """암호 파일(path|fd|파일 객체) → out.write(평문 조각). 반환 = 평문 크기.
    조각 하나 실패하면 그 앞까지 쓴 것은 호출자가 버려야 함(쓴 것은 모두 검증된 조각)."""
    f, own = _as_file(path)
    try:
        kind, r = open_reader(f, key, owner, asset)
        if kind == "v1":
            out.write(r)
            return len(r)
        if r.size == 0:
            r.chunk(0)
            return 0
        n = 0
        for blk in r.iter_chunks():
            for pt in blk:
                out.write(pt)
                n += len(pt)
        return n
    finally:
        if own:
            f.close()
