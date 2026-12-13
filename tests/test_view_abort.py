"""보기(view)·zip 스트림 도중 받는 쪽(브라우저)이 끊었을 때: 오류 없이 조용히 끝나고, 생성기를 닫고, 더 읽지 않는다.
가짜 응답(write 가 ConnectionError 를 올림)과 테스트 키·테스트 파일만 쓴다."""
from __future__ import annotations
import asyncio
import os
import types

import pytest


class FakeReq:
    def __init__(self, query, headers=None):
        self.query = query
        self.headers = headers or {}
        self.host = "localhost"


class FakeResp:
    """aiohttp StreamResponse 흉내. fail_at 번째 write 부터 ConnectionError('Connection lost')."""
    instances: list = []

    def __init__(self, status=200, headers=None, fail_at=1):
        self.status, self.headers = status, headers
        self.prepared = False
        self.content_length = None
        self.writes = 0
        self.fail_at = fail_at
        FakeResp.instances.append(self)

    async def prepare(self, req):
        self.prepared = True

    async def write(self, data):
        self.writes += 1
        if self.writes >= self.fail_at:
            raise ConnectionError("Connection lost")

    async def write_eof(self):
        pass


def _spy_iter_range(N, monkeypatch):
    """Reader.iter_range 를 감싸 몇 조각을 꺼냈는지와 close 됐는지 기록."""
    Reader = N.lfme.Reader
    orig = Reader.iter_range
    log = {"yields": 0, "closed": 0}

    def spy(self, s, e):
        g = orig(self, s, e)
        try:
            for x in g:
                log["yields"] += 1
                yield x
        finally:
            g.close()
            log["closed"] += 1
    monkeypatch.setattr(Reader, "iter_range", spy)
    return log


first_batch_yields = 0                  # 첫 시험에서 잰 첫 묶음의 조각 수
BIG = "blob-41943045.bin.lfme"          # 약 40MB → 1MB 묶음이 여러 번 나감


def _open_fds() -> int:
    return len(os.listdir("/proc/self/fd"))


def test_view_client_gone_quiet_and_closes_generator(N, R, monkeypatch):
    log = _spy_iter_range(N, monkeypatch)
    monkeypatch.setattr(R, "web", types.SimpleNamespace(
        StreamResponse=FakeResp, Response=R.web.Response))
    before = _open_fds()
    out = asyncio.run(R.view_handler(FakeReq({"type": "input", "file": BIG})))
    assert isinstance(out, FakeResp) and out.prepared
    assert out.writes == 1                     # 첫 묶음에서 끊김 → 더 보내지 않음
    assert log["closed"] == 1                  # 생성기 정리됨
    # 첫 묶음(약 1MB)만 읽었다
    global first_batch_yields
    first_batch_yields = log["yields"]
    assert first_batch_yields > 0
    assert _open_fds() <= before


def test_view_client_gone_midway_stops_reading(N, R, monkeypatch):
    log = _spy_iter_range(N, monkeypatch)
    monkeypatch.setattr(R, "web", types.SimpleNamespace(
        StreamResponse=lambda **kw: FakeResp(fail_at=3, **kw), Response=R.web.Response))
    out = asyncio.run(R.view_handler(FakeReq({"type": "input", "file": BIG})))
    assert out.writes == 3
    assert log["closed"] == 1
    # 3묶음(약 3MB)만 읽었다: 첫 묶음 조각 수의 4배를 넘지 않고, 전체(약 40MB)보다 훨씬 적다
    assert log["yields"] <= first_batch_yields * 4       # 끊긴 뒤 남은 조각을 읽지 않음


def test_view_ok_still_streams_all(N, R, monkeypatch):
    log = _spy_iter_range(N, monkeypatch)
    monkeypatch.setattr(R, "web", types.SimpleNamespace(
        StreamResponse=lambda **kw: FakeResp(fail_at=10 ** 9, **kw), Response=R.web.Response))
    out = asyncio.run(R.view_handler(FakeReq({"type": "input", "file": BIG})))
    assert out.writes > 3
    assert log["closed"] == 1


def test_view_tamper_after_prepare_still_raises(N, R, monkeypatch, tmp_path):
    """보안 동작 유지: 보낸 뒤 변조가 드러나면 그대로 예외(연결 끊김)로 끝난다."""
    raw = bytearray((N.ROOT / "input" / "encrypted" / BIG).read_bytes())
    raw[-100] ^= 1                              # 마지막 조각 변조
    (N.ROOT / "input" / "encrypted" / "abort-tamper.bin.lfme").write_bytes(bytes(raw))
    monkeypatch.setattr(R, "web", types.SimpleNamespace(
        StreamResponse=lambda **kw: FakeResp(fail_at=10 ** 9, **kw), Response=R.web.Response))
    try:
        with pytest.raises((N.lfme.LFMEError, RuntimeError)):
            asyncio.run(R.view_handler(FakeReq({"type": "input", "file": "abort-tamper.bin.lfme"})))
    finally:
        (N.ROOT / "input" / "encrypted" / "abort-tamper.bin.lfme").unlink()
