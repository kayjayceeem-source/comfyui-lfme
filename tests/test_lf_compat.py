"""LFMEv2 양방향 호환: LF 원본 코드(core/mediacrypt, v2.36.1) <-> comfyui-lfme/lfme.py. 테스트 키만(메모리)."""
from __future__ import annotations
import io, os, secrets, sys
from pathlib import Path
import pytest
pytest.importorskip("core.mediacrypt")

from conftest import PKG
sys.path.insert(0, str(PKG))
import lfme  # noqa: E402

C = 1 << 16
SIZES = [0, 1, 1000, C - 1, C, C + 1, 3 * C, 5 * C + 17, 2 * 1024 * 1024 + 3, 40 * 1024 * 1024 + 5]
CTX = [(3, "gif/7"), ("comfyui", "media"), (12, "photo/0123456789abcdef")]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from core import sqldb, mediacrypt, dbpaths
    monkeypatch.setenv("LF_DB", str(tmp_path / "data" / "mom.db"))
    (tmp_path / "data").mkdir()
    hexkey = secrets.token_hex(32)
    monkeypatch.setattr(sqldb, "_KEY", hexkey)
    mediacrypt._FK.clear(); mediacrypt._lru.clear()
    dbpaths._DD.clear()
    yield mediacrypt, lfme.Key(lfme.parse_master(hexkey.encode()))
    mediacrypt._FK.clear(); mediacrypt._lru.clear()


@pytest.mark.parametrize("n", SIZES)
@pytest.mark.parametrize("ctx", CTX)
def test_lf_to_node(env, n, ctx):
    mc, k = env
    d = os.urandom(n)
    assert lfme.unseal(mc.seal(d, *ctx), k, *ctx) == d


@pytest.mark.parametrize("n", SIZES)
@pytest.mark.parametrize("ctx", CTX)
def test_node_to_lf(env, n, ctx):
    mc, k = env
    d = os.urandom(n)
    b = lfme.seal(d, k, *ctx)
    assert len(b) == 40 + n + max(1, -(-n // C)) * 16
    assert mc.unseal(b, *ctx) == d


def test_streaming_file(env, tmp_path):
    mc, k = env
    d = os.urandom(7 * C + 9)
    p = tmp_path / "x.lfme"
    with open(p, "wb") as f:
        for x in lfme.seal_iter(io.BytesIO(d), len(d), k):
            f.write(x)
    out = io.BytesIO()
    assert lfme.unseal_file_to(p, out, k) == len(d) and out.getvalue() == d
    assert mc.unseal(p.read_bytes(), "comfyui", "media") == d


def test_v1_read(env):
    mc, k = env
    d = os.urandom(5000)
    assert lfme.unseal(mc.seal_v1(d, 3, "gif/7"), k, 3, "gif/7") == d


def test_raw_key_parse():
    raw = os.urandom(32)
    assert lfme.parse_master(raw)  # 32 raw bytes
    assert lfme.parse_master(raw.hex().encode() + b"\n") == raw
    with pytest.raises(lfme.LFMEError):
        lfme.parse_master(b"short")


def _bad(blob, k, ctx=("comfyui", "media")):
    with pytest.raises(lfme.LFMEError):
        lfme.unseal(blob, k, *ctx)


def test_tamper_truncate(env):
    mc, k = env
    d = os.urandom(3 * C + 5)
    b = bytearray(lfme.seal(d, k))
    for off in (0, 6, 9, 20, 35, 39, 40, 41 + C, len(b) - 1):   # 머리·조각·tag
        x = bytearray(b); x[off] ^= 1; _bad(bytes(x), k)
    _bad(bytes(b[:-1]), k)                      # 1바이트 잘림
    _bad(bytes(b[:40 + C + 16]), k)             # 조각 단위 잘림
    _bad(bytes(b) + b"\0", k)                   # 덧붙임
    # 마지막 조각 떼고 원본 크기 위조
    h = bytearray(b[:40]); h[8:16] = (3 * C).to_bytes(8, "big")
    _bad(bytes(h) + bytes(b[40:40 + 3 * (C + 16)]), k)
    # 조각 순서 바꿈
    c0, c1 = b[40:40 + C + 16], b[40 + C + 16:40 + 2 * (C + 16)]
    _bad(bytes(b[:40]) + bytes(c1) + bytes(c0) + bytes(b[40 + 2 * (C + 16):]), k)
    _bad(bytes(b), k, ("comfyui", "other"))     # 다른 자산
    _bad(bytes(b), lfme.Key(os.urandom(32)))    # 다른 키
    _bad(b"plain data", k)
    _bad(b"LFME\0\2", k)
