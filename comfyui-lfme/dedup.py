"""같은 내용 찾기: 평문의 HMAC-SHA256(보관함 키에서 따로 뽑은 열쇠) 색인.

- 열쇠 = HKDF(마스터, "lfme-dedup-v1"). 파일 암호화 열쇠와 다르다. 열쇠 없이는 해시로 내용을 알아볼 수 없다.
- 색인 자체도 LFME 로 암호화해 <키 폴더>/dedup-index.lfme 에 둔다(웹 경로·input/output/temp 밖). 항목: "type/상대경로" → {h, size, mtime_ns}.
- 메모리 캐시는 색인 파일의 (mtime, 크기)가 바뀔 때만 다시 읽는다. 타이머·폴링 없음.
- 비교는 해시가 같고 크기가 같을 때. 업로드 때는 저장 전에 확인해 같은 내용이면 새로 저장하지 않는다.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
import tempfile
import threading
import unicodedata

from . import auth, lfme, vault

INDEX_NAME = "dedup-index.lfme"
_INFO = b"lfme-dedup-v1"
_LOCK = threading.RLock()
_CACHE: dict = {}          # path -> ((mtime_ns, size), entries)


def dedup_key(key: lfme.Key) -> bytes:
    return lfme.hkdf(key._m, _INFO)


def hmac_bytes(dk: bytes, data) -> str:
    return hmac.new(dk, bytes(data), hashlib.sha256).hexdigest()


def hmac_mem(dk: bytes, mem) -> str:
    h = hmac.new(dk, digestmod=hashlib.sha256)
    with mem.reader() as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def hmac_enc_file(dk: bytes, kind: str, rel: str, key) -> tuple[str, int]:
    """암호 파일을 메모리에서 풀어 가며 HMAC(평문 디스크 없음). → (hex, 평문 크기)"""
    h = hmac.new(dk, digestmod=hashlib.sha256)
    n = 0
    fd = vault.open_enc_file(kind, rel)
    with os.fdopen(fd, "rb", buffering=0) as fh:
        k, r = lfme.open_reader(fh, key)
        if k == "v1":
            h.update(r); n = len(r)
        else:
            if r.size == 0:
                r.chunk(0)
            else:
                for blk in r.iter_chunks():
                    for pt in blk:
                        h.update(pt); n += len(pt)
    return h.hexdigest(), n


def index_path() -> str:
    return os.path.join(auth.local_dir(), INDEX_NAME)


def _load() -> dict:
    p = index_path()
    try:
        st = os.stat(p, follow_symlinks=False)
    except OSError:
        return {}
    if not stat.S_ISREG(st.st_mode):
        return {}
    sig = (st.st_mtime_ns, st.st_size)
    c = _CACHE.get(p)
    if c and c[0] == sig:
        return dict(c[1])
    try:
        key = vault.load_key("default")
        with open(p, "rb") as f:
            data = json.loads(lfme.unseal(f.read(), key))
        entries = data.get("files", {}) if isinstance(data, dict) else {}
    except Exception:
        return {}                                   # 깨진 색인은 새로 만든다(스캔으로 복구)
    _CACHE[p] = (sig, entries)
    return dict(entries)


def _save(entries: dict) -> None:
    d = auth.local_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    key = vault.load_key("default")
    blob = lfme.seal(json.dumps({"v": 1, "files": entries}, ensure_ascii=False).encode(), key)
    fd, tmp = tempfile.mkstemp(prefix=f".{INDEX_NAME}.", suffix=".tmp", dir=d)   # W-L2: 무작위 이름(옛 임시 파일이 남아 있어도 충돌 없음)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(blob)
        os.replace(tmp, os.path.join(d, INDEX_NAME))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _CACHE.pop(index_path(), None)


def _id(kind: str, rel: str) -> str:
    return f"{kind}/{rel}"


def _stat(kind: str, rel: str):
    try:
        fd = vault.open_enc_file(kind, rel)
    except (ValueError, OSError):
        return None
    try:
        st = os.fstat(fd)
        return st.st_size, st.st_mtime_ns
    finally:
        os.close(fd)


def find_same(h: str, size: int) -> list[dict]:
    """색인에서 해시·크기가 같고 디스크에 그대로 있는 파일."""
    out = []
    with _LOCK:
        entries = _load()
        for fid, e in entries.items():
            if e.get("h") != h or e.get("size") != size:
                continue
            kind, _, rel = fid.partition("/")
            st = _stat(kind, rel)
            if st and st[0] == e.get("fsize") and st[1] == e.get("mtime_ns"):
                out.append({"type": kind, "file": rel})
    return out


def record(kind: str, rel: str, h: str, size: int) -> None:
    with _LOCK:
        st = _stat(kind, rel)
        if not st:
            return
        entries = _load()
        entries[_id(kind, rel)] = {"h": h, "size": size, "fsize": st[0], "mtime_ns": st[1]}
        _save(entries)


def forget(kind: str, rel: str) -> None:
    with _LOCK:
        entries = _load()
        fid = _id(kind, rel)                              # X-I1: 실제로 지운 이름 먼저
        if fid not in entries:
            fid = _id(kind, unicodedata.normalize("NFC", rel))   # W-I4: 없으면 NFC 이름으로(단독 NFD 파일은 색인에 NFC 로 있음)
        if entries.pop(fid, None) is not None:
            _save(entries)


def refresh(key, backfill: bool = True) -> tuple[dict, int]:
    """input/output 목록과 색인을 맞춘다: 없어진 파일은 빼고, 새 파일·바뀐 파일은 해시를 다시 계산.
    backfill=False 면 이미 색인에 있던 항목만 남기고, 새 파일·바뀐 파일의 해시는 계산하지 않는다.
    → (색인, 확인한 파일 수)"""
    dk = dedup_key(key) if backfill else None
    with _LOCK:
        old = _load()
        new = {}
        for kind in ("input", "output"):
            for e in vault.list_enc(kind):
                rel = e["file"]
                if not rel.endswith(".lfme"):
                    continue
                fid = _id(kind, rel)
                st = _stat(kind, rel)
                if not st:
                    continue
                o = old.get(fid)
                if o and o.get("fsize") == st[0] and o.get("mtime_ns") == st[1]:
                    new[fid] = o
                    continue
                if not backfill:
                    continue
                try:
                    h, n = hmac_enc_file(dk, kind, rel, key)
                except (lfme.LFMEError, OSError):
                    continue                        # 다른 키·손상·읽기 오류(I/O·삭제 경합): 묶지 않음(W-L3)
                new[fid] = {"h": h, "size": n, "fsize": st[0], "mtime_ns": st[1]}
        if new != old:
            _save(new)
    return new, len(new)


INDEXED_NAME = "dedup-indexed"


def _indexed_flag() -> str:
    return os.path.join(auth.local_dir(), INDEXED_NAME)


def before_upload() -> None:
    """업로드(skip) 전 확인: 한 번이라도 '같은 파일 찾기'를 돌렸으면 새 파일·바뀐 파일도 색인에 채운다.
    돌린 적이 없으면 업로드 때 기록된 항목만 본다 → 기존에 있던 파일은 스캔하기 전까지 업로드를 '이미 있음'으로 막지 않는다."""
    full = os.path.lexists(_indexed_flag())
    refresh(vault.load_key("default"), backfill=full) if full else refresh(None, backfill=False)


def mark_indexed() -> None:
    d = auth.local_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    fd = os.open(_indexed_flag(), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    os.close(fd)


def scan(key) -> dict:
    """요청할 때만: 색인을 새로 맞추고 같은 내용 묶음을 돌려준다."""
    new, count = refresh(key, backfill=True)
    try:
        mark_indexed()
    except OSError:
        pass
    groups: dict = {}
    for fid, e in new.items():
        groups.setdefault((e["h"], e["size"]), []).append(fid)
    dups = []
    for (_, size), fids in groups.items():
        if len(fids) > 1:
            files = []
            for fid in sorted(fids):
                kind, _, rel = fid.partition("/")
                files.append({"type": kind, "file": rel})
            dups.append({"size": size, "files": files})
    dups.sort(key=lambda g: g["files"][0]["file"])
    return {"scanned": count, "groups": dups}
