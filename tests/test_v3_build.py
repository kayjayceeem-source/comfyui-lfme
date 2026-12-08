"""build_update_zip.py: comfyui-lfme/ 폴더 하나만, 시험·캐시·키·fixtures 없음, 실행 비트 유지."""
from __future__ import annotations
import importlib.util, stat, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_update_zip_contents(tmp_path):
    spec = importlib.util.spec_from_file_location("buz", ROOT / "build_update_zip.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    p = m.build(str(tmp_path), allow_dirty=True)
    with zipfile.ZipFile(p) as z:
        names = z.namelist()
        assert names and all(n.startswith("comfyui-lfme/") for n in names)
        for bad in ("__pycache__", ".pyc", "/tests/", "fixtures", "notes/", ".key", "tvenv", ".log"):
            assert not any(bad in n for n in names), bad
        for need in ("__init__.py", "nodes.py", "routes.py", "firstrun.py", "events.py", "web/lfme.js", "bip39_english.txt",
                     "tools/verify-no-plaintext", "README.md"):
            assert "comfyui-lfme/" + need in names, need
        assert stat.S_IMODE(z.getinfo("comfyui-lfme/tools/verify-no-plaintext").external_attr >> 16) & 0o100
