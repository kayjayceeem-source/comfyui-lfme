"""보기(view)·zip 스트림 도중 받는 쪽(브라우저)이 끊었을 때: 오류 없이 조용히 끝나고, 생성기를 닫고, 더 읽지 않는다.
가짜 응답(write 가 ConnectionError 를 올림)과 테스트 키·테스트 파일만 쓴다."""
from __future__ import annotations
import asyncio
import os
import threading
import time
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
    assert log["yields"] > 0
    assert _open_fds() <= before


def test_view_client_gone_midway_stops_reading(N, R, monkeypatch):
    log = _spy_iter_range(N, monkeypatch)
    monkeypatch.setattr(R, "web", types.SimpleNamespace(
        StreamResponse=lambda **kw: FakeResp(fail_at=3, **kw), Response=R.web.Response))
    out = asyncio.run(R.view_handler(FakeReq({"type": "input", "file": BIG})))
    assert out.writes == 3
    assert log["closed"] == 1
    # 이 시험 안에서 끝까지 보냈을 때의 조각 수를 따로 재서 비교한다(다른 시험에 기대지 않음, AB-I1)
    midway = log["yields"]
    log["yields"] = 0
    monkeypatch.setattr(R, "web", types.SimpleNamespace(
        StreamResponse=lambda **kw: FakeResp(fail_at=10 ** 9, **kw), Response=R.web.Response))
    asyncio.run(R.view_handler(FakeReq({"type": "input", "file": BIG})))
    full = log["yields"]
    assert 0 < midway < full // 4          # 3묶음(약 3MB)만 읽었다: 끊긴 뒤 남은 조각을 읽지 않음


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


def test_view_cancel_during_read_keeps_cancelled_error(N, R, monkeypatch):
    """AB-L1: 첫 묶음 뒤 조각을 읽는 스레드가 도는 중에 요청이 취소되면 CancelledError 가 그대로 올라온다(ValueError 로 덮이지 않음)."""
    Reader = N.lfme.Reader
    orig = Reader.iter_range
    later_read = threading.Event()     # 첫 묶음(약 1MB)을 지나 다음 묶음을 읽는 중

    def slow(self, s, e):
        n = 0
        for x in orig(self, s, e):
            n += len(x)
            if n > (1 << 20) + 4096:
                later_read.set()
            time.sleep(0.01)              # 읽는 동안 취소가 들어올 틈을 만듦
            yield x
    monkeypatch.setattr(Reader, "iter_range", slow)
    monkeypatch.setattr(R, "web", types.SimpleNamespace(
        StreamResponse=lambda **kw: FakeResp(fail_at=10 ** 9, **kw), Response=R.web.Response))

    async def main():
        task = asyncio.create_task(R.view_handler(FakeReq({"type": "input", "file": BIG})))
        while not later_read.is_set():
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(main())


class ZipReq:
    """zip 은 prepare 에만 요청을 쓰므로 가짜 응답으로 충분하다."""


def _zip_items():
    return [("input", BIG, 1700000000)] * 3


def _capture_zip_threads(R, monkeypatch):
    """_zip_stream 이 만드는 작업 스레드와 stop 이벤트를 붙잡는다."""
    made = []
    real = threading.Thread

    class T(real):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            if kw.get("target") is R._zip_worker:
                self.stop_evt = kw["args"][4]
                made.append(self)
    monkeypatch.setattr(R.threading, "Thread", T)
    return made


def test_zip_client_gone_quiet_and_worker_stops(N, R, monkeypatch):
    """AB-L2: zip 을 보내다 받는 쪽이 끊으면 예외 없이 끝나고, stop 이 켜지고, 작업 스레드가 끝난다."""
    made = _capture_zip_threads(R, monkeypatch)
    monkeypatch.setattr(R, "web", types.SimpleNamespace(
        StreamResponse=lambda **kw: FakeResp(fail_at=2, **kw), Response=R.web.Response))
    key = N.load_key("test")
    out = asyncio.run(R._zip_stream(ZipReq(), _zip_items(), key))
    assert isinstance(out, FakeResp) and out.writes == 2
    assert len(made) == 1
    th = made[0]
    stop = th.stop_evt
    assert stop.is_set()
    th.join(5)
    assert not th.is_alive()


def test_zip_cancel_reraises_original_and_worker_stops(N, R, monkeypatch):
    """AB-L2/AB-I2: zip 보내는 중 취소되면 원래 CancelledError 가 그대로 올라오고 작업 스레드가 끝난다."""
    made = _capture_zip_threads(R, monkeypatch)

    class CancelResp(FakeResp):
        async def write(self, data):
            self.writes += 1
            if self.writes >= 2:
                raise asyncio.CancelledError("original-cancel")
    monkeypatch.setattr(R, "web", types.SimpleNamespace(
        StreamResponse=lambda **kw: CancelResp(fail_at=10 ** 9, **kw), Response=R.web.Response))
    key = N.load_key("test")

    async def main():
        with pytest.raises(asyncio.CancelledError) as ei:
            await R._zip_stream(ZipReq(), _zip_items(), key)
        assert ei.value.args == ("original-cancel",)
    asyncio.run(main())
    assert len(made) == 1
    th = made[0]
    assert th.stop_evt.is_set()
    th.join(5)
    assert not th.is_alive()
