"""공용 부분: 키, encrypted 폴더 안 경로(fd 기준), 메모리 파일, 업로드 임시 보관, 암호화 저장.

- 경로: input/encrypted, output/encrypted 안만. 폴더 fd 에서 한 요소씩 O_NOFOLLOW 로 연다(L-2 TOCTOU 방지).
- 평문은 memfd(이름 없는 메모리 파일)에만. 디스크 임시 파일은 암호문(.lfme-tmp-*)만.
- 키는 $CREDENTIALS_DIRECTORY(설치판) 또는 첫 실행 설정이 만든 로컬 키 폴더(local_key_dir, 0700)의
  lfme.key 또는 comfyui-lfme.key(systemd 254–256 이름 바꾸기 없음), lfme-<id>.key 에서만.
- 웹·노드 입력으로 키를 받지 않는다. 보관함 라우트 비밀번호와는 별개.
"""
from __future__ import annotations

import os
import unicodedata
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time

import folder_paths

from . import auth, events, lfme
from .media import _CTRL_RE

SUB = "encrypted"
KINDS = ("image", "video")
TMP_PREFIX = ".lfme-tmp-"
_SHM = f"/dev/shm/comfyui-lfme-{os.getuid()}"
_KEY_RE = re.compile(r"^lfme(?:-([A-Za-z0-9_]{1,32}))?\.key$")
_O_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _env_mb(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default)) * 1024 * 1024
    except ValueError:
        return default * 1024 * 1024


UPLOAD_MAX = _env_mb("LFME_UPLOAD_MAX_MB", 512)         # 파일 하나(B-M1)
STAGE_MAX = _env_mb("LFME_STAGE_MAX_MB", 2048)          # 메모리에 잠시 둘 총량
STORE_MAX = _env_mb("LFME_STORE_MAX_MB", 32768)         # input/encrypted 총량
STAGE_TTL = int(os.environ.get("LFME_STAGE_TTL_S", "3600"))
UPLOAD_MAX_FILES = int(os.environ.get("LFME_UPLOAD_MAX_FILES", "500"))
UPLOAD_SEM_N = int(os.environ.get("LFME_UPLOAD_CONCUR", "2"))
ZIP_SEM_N = int(os.environ.get("LFME_ZIP_CONCUR", "2"))


# ---------- 키 ----------
def _cred_dir() -> str | None:
    d = os.environ.get("CREDENTIALS_DIRECTORY")
    return d if d and os.path.isdir(d) else None


def local_key_dir() -> str:
    """install.sh 없이 쓸 때 첫 실행 설정이 키를 두는 곳(0700 폴더, 0600 파일). ComfyUI 폴더·웹 경로 밖."""
    return auth.local_dir()


def _private_dir(d: str) -> bool:
    """내 소유·심볼릭 링크 아님·그룹/남 권한 없음일 때만 키 폴더로 인정(ssh 와 같은 규칙)."""
    try:
        st = os.lstat(d)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not (st.st_mode & 0o077)


def _has_key_file(d: str) -> bool:
    """이름이 맞고 '일반 파일'일 때만(V-I3: 심볼릭 링크·폴더는 키로 안 봄)."""
    try:
        names = os.listdir(d)
    except OSError:
        return False
    for n in names:
        if n == "comfyui-lfme.key" or _KEY_RE.match(n):
            try:
                if stat.S_ISREG(os.lstat(os.path.join(d, n)).st_mode):
                    return True
            except OSError:
                pass
    return False


def key_dir() -> str | None:
    """키 폴더: systemd credential(설치판)이 우선, 없으면 첫 실행 설정이 만든 로컬 폴더."""
    d = _cred_dir()
    if d and _has_key_file(d):
        return d
    loc = local_key_dir()
    if _private_dir(loc) and _has_key_file(loc):
        return loc
    return d


def has_key() -> bool:
    d = key_dir()
    return bool(d) and _has_key_file(d)


def _key_names(kid: str) -> list[str]:
    """default 는 lfme.key 와 comfyui-lfme.key 둘 다 시도(A-M4r: systemd 254–256 은 이름을 안 바꿈)."""
    if kid == "default":
        return ["lfme.key", "comfyui-lfme.key"]
    return [f"lfme-{kid}.key"]


def _read_master_in(d: str):
    for name in _key_names("default"):
        try:
            fd = os.open(os.path.join(d, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            continue
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                continue
            return lfme.parse_master(os.read(fd, 256))
        except Exception:
            return None
        finally:
            os.close(fd)
    return None


def key_sources() -> dict:
    """키 출처(비밀 아님): {"credential": 지문|None, "local": 지문|None}. 지문은 키를 되돌릴 수 없는 16자리."""
    out = {"credential": None, "local": None}
    c = _cred_dir()
    if c and _has_key_file(c):
        m = _read_master_in(c)
        out["credential"] = lfme.fingerprint(m) if m else "?"
    try:
        loc = local_key_dir()
    except RuntimeError:
        loc = None
    if loc and _private_dir(loc) and _has_key_file(loc):
        m = _read_master_in(loc)
        out["local"] = lfme.fingerprint(m) if m else "?"
    return out


def key_source_warning() -> str | None:
    """V-I3: credential 키와 로컬 키가 둘 다 있고 지문이 다르면 경고 문구."""
    s = key_sources()
    if s["credential"] and s["local"] and s["credential"] != s["local"]:
        return (f"systemd credential 키(지문 {s['credential']})와 로컬 키(지문 {s['local']})가 달라요. "
                "credential 키를 씁니다. 로컬 키로 만든 파일은 credential 을 빼야 열려요.")
    return None


def key_ids() -> list[str]:
    d = key_dir()
    ids = []
    if d:
        for n in sorted(os.listdir(d)):
            if n == "comfyui-lfme.key":
                ids.append("default")
                continue
            m = _KEY_RE.match(n)
            if m:
                ids.append(m.group(1) or "default")
    ids = list(dict.fromkeys(ids))
    ids.sort(key=lambda x: (x != "default", x))
    return ids or ["default"]


def load_key(kid: str) -> lfme.Key:
    """키가 없거나 못 읽으면 이 노드만 오류(M-4: ComfyUI 는 계속 뜬다)."""
    d = key_dir()
    if not d:
        raise RuntimeError("LFME 키가 없어요: 왼쪽 '암호화 보관함' 탭에서 처음 설정을 하세요(설치판은 README '키 문제 해결')")
    if kid != "default" and not re.fullmatch(r"[A-Za-z0-9_]{1,32}", kid or ""):
        raise RuntimeError("키 id 형식이 틀려요")
    last = None
    for name in _key_names(kid):
        try:
            fd = os.open(os.path.join(d, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                raw = os.read(fd, 256)
            finally:
                os.close(fd)
            try:
                return lfme.Key(lfme.parse_master(raw), kid)
            finally:
                raw = None
        except OSError as e:
            last = e
            continue
    raise RuntimeError(f"LFME 키 '{kid}' 를 읽을 수 없어요") from None


# ---------- 경로 ----------

def store_usage() -> int:
    """input/encrypted 아래 암호문 총량(바이트)."""
    try:
        root = os.path.join(folder_paths.get_input_directory(), SUB)
    except Exception:
        return 0
    n = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fn in filenames:
            if not fn.endswith(".lfme") or fn.startswith("."):
                continue
            try:
                n += os.stat(os.path.join(dirpath, fn), follow_symlinks=False).st_size
            except OSError:
                pass
    return n


def store_fits(extra: int) -> bool:
    return store_usage() + extra <= STORE_MAX


def root_of(kind: str) -> str:
    if kind == "input":
        return folder_paths.get_input_directory()
    if kind == "output":
        return folder_paths.get_output_directory()
    if kind == "temp":
        return folder_paths.get_temp_directory()
    raise ValueError("type 은 input, output 또는 temp 여야 해요")


def split_rel(name) -> list[str]:
    if not isinstance(name, str):
        raise TypeError("파일 이름은 문자열이어야 해요")
    if not name or "\x00" in name or "\\" in name or name.startswith("/") or len(name) > 1024:
        raise ValueError("파일 이름이 올바르지 않아요")
    name = unicodedata.normalize("NFC", name)       # macOS/iOS 가 보내는 NFD 한글도 같은 파일로
    if _CTRL_RE.search(name):
        raise ValueError("파일 이름이 올바르지 않아요")
    parts = name.split("/")
    for p in parts:
        if p in ("", ".", "..") or p.startswith(".") or len(p.encode()) > 255:
            raise ValueError("파일 이름이 올바르지 않아요")
    return parts


def open_enc_dir(kind: str, create: bool = False) -> int:
    """<root>/encrypted 폴더 fd. encrypted 자체가 심볼릭 링크면 거부."""
    base = os.path.realpath(root_of(kind))
    if create:
        os.makedirs(base, exist_ok=True)       # 새 설치: ComfyUI 가 output/ 을 아직 안 만들었어도 첫 저장이 되게
    rfd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        if create:
            try:
                os.mkdir(SUB, 0o700, dir_fd=rfd)
            except FileExistsError:
                pass
        try:
            return os.open(SUB, _O_DIR, dir_fd=rfd)
        except OSError:
            raise ValueError("encrypted 폴더가 없거나 심볼릭 링크예요") from None
    finally:
        os.close(rfd)


def _walk_dirs(dfd: int, parts: list[str], create: bool = False) -> int:
    """dfd 에서 parts 폴더들을 O_NOFOLLOW 로 내려간 fd(새 fd). dfd 는 닫지 않는다."""
    cur = os.dup(dfd)
    try:
        for p in parts:
            if create:
                try:
                    os.mkdir(p, 0o700, dir_fd=cur)
                except FileExistsError:
                    pass
            nxt = os.open(p, _O_DIR, dir_fd=cur)
            os.close(cur)
            cur = nxt
        return cur
    except OSError:
        os.close(cur)
        raise ValueError("허용된 폴더 밖이거나 없는 폴더예요") from None


def _disk_name(dfd: int, name: str) -> str:
    """폴더 dfd 에서 NFC 가 같은 실제 이름(디스크가 NFD 로 저장돼 있어도 찾음). 없으면 그대로(여는 쪽에서 오류).
    목록에 있는 이름만 돌려주므로 경로 검사는 그대로."""
    try:
        os.stat(name, dir_fd=dfd, follow_symlinks=False)
        return name
    except OSError:
        pass
    want = unicodedata.normalize("NFC", name)
    try:
        for n in os.listdir(dfd):
            if unicodedata.normalize("NFC", n) == want:
                return n
    except OSError:
        pass
    return name


def _open_parts(kind: str, rel):
    """(폴더 fd, 실제 파일 이름). 폴더 fd 는 부르는 쪽이 닫는다."""
    parts = split_rel(rel)
    efd = open_enc_dir(kind)
    try:
        dfd = _walk_dirs(efd, parts[:-1])
    finally:
        os.close(efd)
    # W-I1: 요청이 디스크의 실제 이름과 글자 그대로 같으면(NFD 쌍둥이 포함) 그 파일을 먼저 쓴다. 아니면 NFC 가 같은 이름.
    leaf = rel.rsplit("/", 1)[-1] if isinstance(rel, str) else ""
    if leaf and leaf != parts[-1]:
        try:
            os.stat(leaf, dir_fd=dfd, follow_symlinks=False)
            return dfd, leaf
        except OSError:
            pass
    return dfd, _disk_name(dfd, parts[-1])


def open_enc_file(kind: str, rel) -> int:
    """encrypted 안 일반 파일만 → 읽기 fd. 심볼릭 링크(폴더·파일)·.. ·숨김 거부."""
    dfd, leaf = _open_parts(kind, rel)
    try:
        try:
            fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
        except OSError:
            raise ValueError(f"파일이 없어요: {rel}") from None
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            raise ValueError(f"파일이 없어요: {rel}")
        os.set_blocking(fd, True)
        return fd
    finally:
        os.close(dfd)


def enc_path(kind: str, rel) -> str:
    """검사만 하고 문자열 경로를 돌려준다(표시·IS_CHANGED 용). 실제 열기는 open_enc_file."""
    os.close(open_enc_file(kind, rel))
    return os.path.join(os.path.realpath(root_of(kind)), SUB, rel)


def delete_enc_file(kind: str, rel) -> None:
    if not split_rel(rel)[-1].endswith(".lfme"):
        raise ValueError(".lfme 파일만 지울 수 있어요")
    dfd, leaf = _open_parts(kind, rel)
    try:
        st = os.stat(leaf, dir_fd=dfd, follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("일반 파일이 아니에요")
        os.unlink(leaf, dir_fd=dfd)
        from . import dedup
        try:
            # X-I1: 색인은 목록(list_enc)의 이름으로 쌓인다 — 실제로 지운 디스크 이름(leaf)을 넘긴다(NFC/NFD 쌍둥이에서 남은 쪽 항목을 지우지 않게)
            parent = rel.rsplit("/", 1)[0] + "/" if isinstance(rel, str) and "/" in rel else ""
            dedup.forget(kind, parent + leaf)
        except Exception:
            pass
    except FileNotFoundError:
        raise ValueError(f"파일이 없어요: {rel}") from None
    finally:
        os.close(dfd)


def _twin_names(names) -> set:
    """폴더 안 이름들 중 NFC 가 같은 다른 이름이 따로 있는 것(NFC/NFD 쌍둥이)의 집합. 폴더마다 한 번만 계산한다(X-L2)."""
    count: dict = {}
    for x in names:
        k = unicodedata.normalize("NFC", x)
        count[k] = count.get(k, 0) + 1
    return {x for x in names if count[unicodedata.normalize("NFC", x)] > 1}


def _list_name(r: str, n: str, base: str, twins: set) -> str:
    """목록에 보일 이름: 보통 NFC. 같은 폴더에 NFC 가 같은 다른 파일(NFC/NFD 쌍둥이)이 따로 있으면 디스크의 실제 이름 그대로(W-I1)."""
    rel = os.path.relpath(os.path.join(r, n), base)
    if n in twins:
        return rel
    return unicodedata.normalize("NFC", rel)


def list_enc(kind: str, prefix: str = "") -> list[dict]:
    """encrypted(/prefix) 안 파일 목록. 심볼릭 링크·숨김 파일 제외."""
    out = []
    base = os.path.join(os.path.realpath(root_of(kind)), SUB)
    top = os.path.join(base, prefix) if prefix else base
    if not os.path.isdir(top) or os.path.islink(top) or os.path.islink(base):
        return out
    for r, dirs, files in os.walk(top):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and not os.path.islink(os.path.join(r, x)))
        twins = _twin_names(files)                  # os.walk 가 읽은 폴더 목록을 재사용(파일마다 다시 읽지 않음)
        for n in sorted(files):
            if n.startswith("."):
                continue
            p = os.path.join(r, n)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            out.append({"type": kind, "file": _list_name(r, n, base, twins), "size": st.st_size,
                        "mtime": int(st.st_mtime), "kind": kind_of_name(n)})
    return out


from .media import IMAGE_EXT, VIDEO_EXT, MIME, inner_ext, kind_of_name, sniff, sniff_video_in, safe_name  # noqa: E402,F401


# ---------- 경로가 필요한 다른 노드에 넘길 메모리 파일 ----------
PATH_TTL = int(os.environ.get("LFME_PATH_TTL_S", "3600"))
_EXPOSED: list = []            # (MemFile, 만든 시각)
EXPOSED_NODES: set = set()     # 지난 실행에서 path 를 낸 노드(다음 실행에서 캐시 대신 다시 실행)
_EXP_LOCK = threading.Lock()


PATH_MODE = os.environ.get("LFME_PATH_MODE", "memfd")      # memfd(기본) | shm


class ShmPath:
    """LFME_PATH_MODE=shm: /dev/shm(램, 디스크 아님)의 0700 폴더에 0600 파일. 자식 프로세스(ffmpeg)도 열 수 있고 확장자가 붙음.
    memfd 보다 약함: 실행 중에는 같은 계정 프로세스가 이름으로 열 수 있음. 실행이 끝나면 지움."""

    def __init__(self, data, ext: str):
        os.makedirs(_SHM, mode=0o700, exist_ok=True)
        st = os.stat(_SHM, follow_symlinks=False)
        if os.path.islink(_SHM) or stat.S_ISLNK(st.st_mode) or (st.st_mode & 0o077) or st.st_uid != os.getuid():
            raise RuntimeError("/dev/shm 임시 폴더 권한·소유자가 이상해요")
        self.path = os.path.join(_SHM, f"lfme-{secrets.token_hex(8)}.{ext}")
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            mv = memoryview(data)
            while mv:
                mv = mv[os.write(fd, mv):]
        except BaseException:
            os.close(fd); self.close(); raise
        os.close(fd)

    def close(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass


def _register(obj, uid):
    now = time.time()
    with _EXP_LOCK:
        for o, t in [x for x in _EXPOSED if now - x[1] > PATH_TTL]:
            o.close(); _EXPOSED.remove((o, t))
        _EXPOSED.append((obj, now))
        EXPOSED_NODES.add(str(uid))


def expose(mem, uid) -> str:
    """mem(memfd)을 프롬프트가 끝날 때까지 열어 두고 '/proc/<pid>/fd/N' 경로를 준다. 디스크 평문 없음."""
    _register(mem, uid)
    return f"/proc/{os.getpid()}/fd/{mem.fd}"


def expose_bytes(data, ext: str, uid) -> str:
    """평문 bytes → 경로(LFME_PATH_MODE 에 따라 memfd 또는 /dev/shm). 프롬프트가 끝나면 닫힘/지움."""
    if PATH_MODE == "shm":
        o = ShmPath(data, ext)
        _register(o, uid)
        return o.path
    m = MemFile(f"lfme-path.{ext}")
    try:
        m.write(data)
    except BaseException:
        m.close(); raise
    return expose(m, uid)


def close_exposed() -> int:
    with _EXP_LOCK:
        n = len(_EXPOSED)
        for m, _ in _EXPOSED:
            m.close()
        _EXPOSED.clear()
    return n


# ---------- 메모리 파일 ----------
class MemFile:
    """평문을 담는 이름 없는 메모리 파일(memfd). 안 되면 /dev/shm 0700 폴더의 파일을 열자마자 unlink."""

    def __init__(self, name="lfme", limit: int | None = None):
        self.limit = limit
        try:
            self.fd = os.memfd_create(name, os.MFD_CLOEXEC)
        except (AttributeError, OSError):
            os.makedirs(_SHM, mode=0o700, exist_ok=True)
            os.chmod(_SHM, 0o700)
            st = os.stat(_SHM, follow_symlinks=False)
            if os.path.islink(_SHM) or (st.st_mode & 0o077) or st.st_uid != os.getuid():
                raise RuntimeError('평문 작업 파일을 둘 메모리 fd 를 만들 수 없어요')
            self.fd, p = tempfile.mkstemp(dir=_SHM)
            os.unlink(p)  # 이름 없는 fd 만 남김(memfd 와 같게)
        self._n = 0

    @property
    def path(self) -> str:      # 자식 프로세스(pass_fds) 안에서 같은 번호
        return f"/proc/self/fd/{self.fd}"

    def write(self, b):
        mv = memoryview(b)
        if self.limit is not None and self._n + len(mv) > self.limit:
            raise ValueError("크기 상한을 넘었어요")
        self._n += len(mv)
        while mv:
            n = os.write(self.fd, mv)
            mv = mv[n:]

    def size(self) -> int:
        return os.fstat(self.fd).st_size

    def reader(self):
        f = os.fdopen(os.dup(self.fd), "rb")
        f.seek(0)
        return f

    def head(self, n: int = 64) -> bytes:
        return os.pread(self.fd, n, 0)

    def read_all(self) -> bytes:
        with self.reader() as f:
            return f.read()

    def close(self):
        if getattr(self, "fd", None) is not None:
            try:
                os.ftruncate(self.fd, 0)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def decrypt_fd_to_mem(fd: int, key, owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET) -> MemFile:
    m = MemFile()
    try:
        lfme.unseal_file_to(fd, m, key, owner, asset)
        return m
    except BaseException:
        m.close()
        raise


# ---------- 암호화 저장 ----------
def _dup_name(name: str, i: int) -> str:
    """같은 이름이 있을 때 i번째 후보: 첫 '.' 앞에 '_i' (예전과 같은 규칙).
    이름이 255바이트 한도에 가까우면 앞부분을 UTF-8 글자 경계에서 줄여 디스크 이름이 255바이트를 넘지 않게 한다."""
    stem, dot, ext = name.partition(".")
    suffix = f"_{i}"
    room = 255 - len((suffix + dot + ext).encode())
    if len(stem.encode()) > room:
        stem = stem.encode()[:max(room, 0)].decode("utf-8", "ignore") or "file"
    return f"{stem}{suffix}{dot}{ext}"


def write_encrypted(dfd: int, name: str, src, size: int, key, owner=lfme.DEFAULT_OWNER, asset=lfme.DEFAULT_ASSET) -> str:
    """dfd 폴더에 암호문을 임시(0600)→fsync→link(덮어쓰기 없음). 이름이 있으면 _1, _2 … → 최종 이름."""
    tmp = TMP_PREFIX + secrets.token_hex(8)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
    try:
        with os.fdopen(fd, "wb") as f:
            for x in lfme.seal_iter(src, size, key, owner, asset):
                f.write(x)
            f.flush()
            os.fsync(f.fileno())
        for i in range(10000):
            final = name if i == 0 else _dup_name(name, i)
            try:
                os.link(tmp, final, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
                break
            except FileExistsError:
                continue
        else:
            raise RuntimeError("같은 이름 파일이 너무 많아요")
        os.unlink(tmp, dir_fd=dfd)
        return final
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dfd)
        except OSError:
            pass
        raise


def store_upload(mem: MemFile, name: str, kind: str, key, name_mode: str = "keep", index: bool = True, h: str | None = None):
    """메모리 평문 → input/encrypted/<kind>/<이름>.lfme. 반환 = encrypted 기준 상대 경로.
    index=False: 같은 내용 찾기 색인에 기록하지 않음. h: 이미 계산한 평문 HMAC(없으면 여기서 계산)."""
    if kind not in KINDS:
        raise ValueError("사진·영상만 받아요")
    n = safe_name(name)
    if name_mode == "random":
        n = secrets.token_hex(8) + ("." + inner_ext(n) if inner_ext(n) else "")
    from . import dedup
    rel = _store_new(mem, n, kind, key)
    if index:
        try:
            dedup.record("input", rel, h if h is not None else dedup.hmac_mem(dedup.dedup_key(key), mem), mem.size())
        except Exception:
            pass                           # 색인 문제로 업로드를 막지 않음
    return rel


def dedup_upload_on() -> bool:
    return os.environ.get("LFME_DEDUP_UPLOAD", "1").strip().lower() not in ("0", "off", "no", "false")


def store_upload_dedup(mem: MemFile, name: str, kind: str, key, name_mode: str = "keep") -> tuple:
    """웹 업로드: 저장 전에 같은 내용을 확인. 이미 있으면 저장하지 않고 (기존 파일, 같은 내용 목록), 없으면 (새 경로, []).
    W-I5: LFME_DEDUP_UPLOAD=0 이면 해시·색인 확인·색인 기록을 모두 건너뛰고 그냥 저장한다."""
    from . import dedup
    if kind not in KINDS:
        raise ValueError("사진·영상만 받아요")
    if not dedup_upload_on():
        return store_upload(mem, name, kind, key, name_mode, index=False), []
    with dedup._LOCK:                      # 확인 → 저장 → 색인 기록을 한 번에(동시에 같은 내용이 두 번 저장되지 않게)
        h = None
        try:
            h = dedup.hmac_mem(dedup.dedup_key(key), mem)        # 한 번만 계산해 색인 기록에도 씀
            dedup.before_upload()
            same = dedup.find_same(h, mem.size())
            same.sort(key=lambda x: x["type"] != "input")       # 보관함(input) 쪽을 먼저
        except Exception:
            same = []
        if same:
            return same[0]["file"], same
        return store_upload(mem, name, kind, key, name_mode, h=h), []


def _store_new(mem: MemFile, n: str, kind: str, key) -> str:
    efd = open_enc_dir("input", create=True)
    try:
        dfd = _walk_dirs(efd, [kind], create=True)
    finally:
        os.close(efd)
    try:
        with mem.reader() as src:
            final = write_encrypted(dfd, n + ".lfme", src, mem.size(), key)
    finally:
        os.close(dfd)
    events.changed("input")
    return f"{kind}/{final}"


# ---------- 업로드 임시 보관(메모리) ----------
class Stage:
    """업로드 노드가 받은 평문(memfd)을 암호화 노드가 가져갈 때까지 잠시 보관. TTL·총량 상한."""

    def __init__(self):
        self._d: dict[str, tuple] = {}
        self._lock = threading.Lock()

    def total(self) -> int:
        with self._lock:
            return sum(v[3] for v in self._d.values())

    def sweep(self, now: float | None = None):
        now = time.time() if now is None else now
        with self._lock:
            old = [t for t, v in self._d.items() if now - v[4] > STAGE_TTL]
            gone = [self._d.pop(t) for t in old]
        for v in gone:
            v[0].close()

    def reserve_ok(self, n: int) -> bool:
        return self.total() + n <= STAGE_MAX

    def put(self, mem: MemFile, name: str, kind: str) -> str:
        t = secrets.token_urlsafe(16)
        with self._lock:
            self._d[t] = (mem, name, kind, mem.size(), time.time())
        return t

    def take(self, token: str):
        with self._lock:
            v = self._d.pop(token, None)
        return v

    def peek(self, token: str):
        with self._lock:
            return self._d.get(token)

    def clear(self):
        with self._lock:
            vs = list(self._d.values())
            self._d.clear()
        for v in vs:
            v[0].close()


STAGE = Stage()


# ---------- 시작 정리 ----------
def purge_temp_encrypted() -> int:
    """temp/encrypted 아래 .lfme 와 임시 파일을 지운다(미리보기용). 평문 경로는 만들지 않는다."""
    n = 0
    try:
        base = os.path.join(root_of("temp"), SUB)
    except Exception:
        return 0
    if not os.path.isdir(base) or os.path.islink(base):
        return 0
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fn in filenames:
            if not (fn.endswith(".lfme") or fn.startswith(TMP_PREFIX)):
                continue
            try:
                os.unlink(os.path.join(dirpath, fn))
                n += 1
            except OSError:
                pass
    return n


def startup_cleanup():
    """예전 실행이 남긴 /dev/shm 임시 폴더, encrypted 안의 중단된 암호문 임시 파일(.lfme-tmp-*) 정리."""
    try:
        purge_temp_encrypted()
    except Exception:
        pass
    try:
        if os.path.isdir(_SHM) and not os.path.islink(_SHM):
            shutil.rmtree(_SHM, ignore_errors=True)
    except OSError:
        pass
    for kind in ("input", "output", "temp"):
        base = os.path.join(root_of(kind), SUB)
        for d in (base, os.path.join(base, "image"), os.path.join(base, "video")):
            if os.path.isdir(d) and not os.path.islink(d):
                for n in os.listdir(d):
                    if n.startswith(TMP_PREFIX):
                        try:
                            os.unlink(os.path.join(d, n))
                        except OSError:
                            pass


def ensure_dirs():
    for kind, subs in (("input", KINDS), ("output", ()), ("temp", ())):
        try:
            efd = open_enc_dir(kind, create=True)
            try:
                for s in subs:
                    os.close(_walk_dirs(efd, [s], create=True))
            finally:
                os.close(efd)
        except (OSError, ValueError):
            pass
