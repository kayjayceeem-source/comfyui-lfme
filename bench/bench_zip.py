"""/lfme/zip 전체 경로(aiohttp 실제 소켓) 시간 측정. 가짜 데이터 + fixtures/test.key 만 씀.
실행: tvenv/bin/python bench/bench_zip.py [반복=3]"""
from __future__ import annotations
import asyncio, importlib.util, os, random, shutil, statistics, sys, tempfile, time, types
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
PKG = HERE / "comfyui-lfme"
FIX = HERE / "fixtures"
REPS = int(sys.argv[1]) if len(sys.argv) > 1 else 3

cred = tempfile.mkdtemp(prefix="lfme-bench-cred-")
shutil.copy(FIX / "test.key", os.path.join(cred, "lfme.key"))
os.environ["CREDENTIALS_DIRECTORY"] = cred
root = Path(tempfile.mkdtemp(prefix="lfme-bench-root-"))
fp = types.ModuleType("folder_paths")
fp.get_input_directory = lambda: str(root / "input")
fp.get_output_directory = lambda: str(root / "output")
fp.get_temp_directory = lambda: str(root / "temp")
for d in ("input", "output", "temp"):
    (root / d).mkdir()
sys.modules["folder_paths"] = fp
sys.path.insert(0, str(PKG))
spec = importlib.util.spec_from_file_location("lfmepkg", PKG / "__init__.py", submodule_search_locations=[str(PKG)])
mod = importlib.util.module_from_spec(spec); sys.modules["lfmepkg"] = mod; spec.loader.exec_module(mod)
routes = sys.modules["lfmepkg.routes"]; lfme = sys.modules["lfmepkg.lfme"]; vault = sys.modules["lfmepkg.vault"]
pw = root / "pw"
routes.auth.write_password_file(str(pw), "bench-vault-pass-xyz", scrypt_n=2 ** 14)
os.environ["LFME_PASSWORD_FILE"] = str(pw)

key = vault.load_key("default")
r = random.Random(1)
files = []
for kind, n, size, ext in (("video", 6, 48 << 20, "mp4"), ("image", 60, 1536 << 10, "png")):
    d = root / "input" / "encrypted" / kind
    d.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        name = f"m{i:03d}.{ext}.lfme"
        (d / name).write_bytes(lfme.seal(r.randbytes(size), key))
        files.append({"type": "input", "file": f"{kind}/{name}"})
total = 6 * (48 << 20) + 60 * (1536 << 10)

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402


async def once(c):
    """예전 화면 방식: POST → fetch 가 끝까지 받아야(blob) 저장이 시작됨. 반환 (첫 바이트, 끝, 바이트)."""
    t = time.perf_counter()
    resp = await c.post("/lfme/zip", json={"files": files}, headers={"X-LFME": "1"})
    assert resp.status == 200, await resp.text()
    n, first = 0, None
    async for b in resp.content.iter_chunked(1 << 20):
        first = first or time.perf_counter() - t
        n += len(b)
    return first, time.perf_counter() - t, n


async def once_ticket(c):
    """새 방식: POST(표) → GET 을 브라우저 다운로드가 받음. 저장 시작 = GET 첫 바이트."""
    t = time.perf_counter()
    j = await (await c.post("/lfme/zip", json={"files": files, "ticket": True}, headers={"X-LFME": "1"})).json()
    resp = await c.get(j["url"])
    assert resp.status == 200
    n, first = 0, None
    async for b in resp.content.iter_chunked(1 << 20):
        first = first or time.perf_counter() - t
        n += len(b)
    return first, time.perf_counter() - t, n


async def main():
    async with TestClient(TestServer(routes.make_app())) as c:
        rr = await c.post("/lfme/login", json={"password": "bench-vault-pass-xyz"}, headers={"X-LFME": "1"})
        assert rr.status == 200
        ticket = hasattr(routes, "_put_ticket")
        for name, fn in (("POST(예전)", once), ("표+GET(새)", once_ticket if ticket else None)):
            if fn is None:
                continue
            await fn(c)                       # 데움
            rs = [await fn(c) for _ in range(REPS)]
            cpu0 = time.process_time(); await fn(c); cpu = time.process_time() - cpu0
            first = statistics.median(r[0] for r in rs); full = statistics.median(r[1] for r in rs)
            # 예전 화면은 r.blob() 이 끝나야 저장 → 저장 시작 = 끝. 새 화면은 GET 첫 바이트부터 디스크로.
            start = full if fn is once else first
            print(f"{name}: zip {len(files)}개 평문 {total/2**20:.0f}MiB  끝까지 {full:.3f}s ({total/2**20/full:.0f} MiB/s)  "
                  f"첫 바이트 {first*1000:.1f}ms  저장 시작 {start*1000:.1f}ms  탭 메모리에 드는 zip {rs[0][2]/2**20 if fn is once else 0:.0f}MiB  CPU {cpu:.3f}s/회")

asyncio.run(main())
shutil.rmtree(root, ignore_errors=True); shutil.rmtree(cred, ignore_errors=True)
