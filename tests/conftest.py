"""공용 fixture: 노드 패키지를 folder_paths 스텁과 함께 한 번만 불러온다. 테스트 키(fixtures/test.key)만 씀."""
from __future__ import annotations
import importlib.util, json, os, shutil, sys, tempfile, types
from pathlib import Path
import pytest

HERE = Path(__file__).resolve().parents[1]
FIX = Path(os.environ.get("LFME_FIX", HERE / "fixtures"))
PKG = Path(os.environ.get("LFME_PKG", next((p for p in (HERE / "comfyui-lfme", HERE / "src") if (p / "lfme.py").exists()), HERE / "src")))
MAN = json.loads((FIX / "manifest.json").read_text())
sys.path.insert(0, str(PKG / "tools"))
sys.path.insert(0, str(PKG))
sys.path.insert(0, str(Path(__file__).resolve().parent))

if not os.environ.get("CREDENTIALS_DIRECTORY"):
    _cred = tempfile.mkdtemp(prefix="lfme-cred-")
    for n in ("lfme.key", "lfme-test.key"):
        shutil.copy(FIX / "test.key", os.path.join(_cred, n))
    os.environ["CREDENTIALS_DIRECTORY"] = _cred
os.environ.setdefault("LFME_KEY_DIR", tempfile.mkdtemp(prefix="lfme-localkey-"))   # 첫 실행 로컬 키 폴더(시험마다 빈 곳)


@pytest.fixture(scope="session")
def N(tmp_path_factory):
    root = tmp_path_factory.mktemp("comfy")
    fp = types.ModuleType("folder_paths")
    fp.get_input_directory = lambda: str(root / "input")
    fp.get_output_directory = lambda: str(root / "output")
    fp.get_temp_directory = lambda: str(root / "temp")
    for d in ("input", "output", "temp"):
        (root / d).mkdir()
    sys.modules["folder_paths"] = fp
    spec = importlib.util.spec_from_file_location("lfmepkg", PKG / "__init__.py", submodule_search_locations=[str(PKG)])
    mod = importlib.util.module_from_spec(spec); sys.modules["lfmepkg"] = mod; spec.loader.exec_module(mod)
    nodes = sys.modules[mod.__name__ + ".nodes"]
    for f in MAN:
        shutil.copy(FIX / f, root / "input" / "encrypted" / f)
    nodes.ROOT = root
    return nodes


# 보관함 비밀번호가 있는 라우트 앱(테스트용). 해시는 임시 파일, 평문 비밀번호는 코드 상수만.
LFME_TEST_PASSWORD = "test-vault-pass"


@pytest.fixture(scope="module")
def R(N, tmp_path_factory):
    import os, sys
    routes = sys.modules["lfmepkg.routes"]
    pw = tmp_path_factory.mktemp("pw") / "route-password"
    routes.auth.write_password_file(str(pw), LFME_TEST_PASSWORD, scrypt_n=2 ** 14)   # 시험 속도용(기본값 2^17 은 test_v2_cr4 에서 확인)
    os.environ["LFME_PASSWORD_FILE"] = str(pw)
    os.environ["LFME_ALLOW_DELETE"] = "1"
    return routes
