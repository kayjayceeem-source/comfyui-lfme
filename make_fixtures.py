"""합성 미디어만 만들어 테스트 키로 암호화 → fixtures/. LF 코드 없이 노드의 lfme.py 만 씀.
실행: python make_fixtures.py [출력폴더(기본 ./fixtures)]  — 필요: ffmpeg, Pillow, cryptography."""
import hashlib, json, os, random, secrets, subprocess, sys, tempfile
from pathlib import Path
HERE = Path(__file__).resolve().parent
PKG = next(p for p in (HERE / "comfyui-lfme", HERE / "src") if (p / "lfme.py").exists())
sys.path.insert(0, str(PKG))
import lfme  # noqa: E402
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "fixtures"
OUT.mkdir(exist_ok=True)
k = OUT / "test.key"
if not k.exists():
    k.write_text(secrets.token_hex(32) + "\n"); k.chmod(0o600)
KEY = lfme.Key(lfme.parse_master(k.read_bytes()), "test")
tmp = Path(tempfile.mkdtemp())
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=24:duration=2",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2", "-ac", "2",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(tmp / "v.mp4")], check=True)
from PIL import Image  # noqa: E402
im = Image.new("RGBA", (257, 129), (10, 200, 30, 255))
for x in range(0, 128):
    for y in range(129):
        im.putpixel((x, y), (200, 10, 30, 0))
im.save(tmp / "p.png")
Image.new("RGB", (64, 48), (1, 2, 3)).save(tmp / "p.jpg", quality=95)
man = {}
def put(name, data, ctx=("comfyui", "media")):
    (OUT / name).write_bytes(lfme.seal(data, KEY, *ctx))
    man[name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "owner": ctx[0], "asset": ctx[1]}
put("video.mp4.lfme", (tmp / "v.mp4").read_bytes())
put("photo.png.lfme", (tmp / "p.png").read_bytes())
put("photo.jpg.lfme", (tmp / "p.jpg").read_bytes())
put("photo-lfctx.png.lfme", (tmp / "p.png").read_bytes(), ("3", "photo/0123456789abcdef"))
r = random.Random(7)
for n in (0, 1, 65535, 65536, 65537, 40 * 1024 * 1024 + 5):
    put(f"blob-{n}.bin.lfme", r.randbytes(n))
(OUT / "manifest.json").write_text(json.dumps(man, indent=1))
print("ok", len(man))
