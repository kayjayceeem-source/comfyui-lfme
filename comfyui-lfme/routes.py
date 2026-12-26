"""ComfyUI 서버(PromptServer)에 붙는 /lfme/* route. 별도 웹 서버 없음.

- GET  /lfme/list                     encrypted 폴더 목록(이름·크기만)
- GET  /lfme/view?type=&file=&thumb=&dl=  메모리에서 복호화해 스트리밍(Range 지원). thumb=1 이면 작은 JPEG.
- POST /lfme/upload?mode=stage|store  여러 파일 업로드. stage = 메모리 보관(업로드 노드), store = 바로 암호화(보관함 탭)
- POST /lfme/zip    {files:[{type,file}][,ticket:true]}  고른 파일을 복호화하며 zip 으로 스트리밍(ticket 이면 1회용 GET 주소)
- GET  /lfme/zip?ticket=  위 표로 브라우저가 바로 내려받음
- GET  /lfme/auth, POST /lfme/setup  잠김 상태·첫 실행 설정(firstrun.py)
- POST /lfme/delete {files:[{type,file}]}  암호 파일 삭제

모든 응답: Cache-Control: no-store. 디스크에 평문을 쓰지 않음. 경로는 encrypted 안만(vault, O_NOFOLLOW·dir_fd).
교차 출처 차단: Sec-Fetch-Site: cross-site 거부, Origin 이 있으면 Host 와 같아야 함.
POST 는 X-LFME: 1 헤더 필수(다른 사이트의 폼·단순 요청은 이 헤더를 못 붙임).
추가로 피어 IP·Host 허용 목록과 보관함 비밀번호 세션(쿠키)이 필요하다. 키·평문은 로그에 남기지 않는다.
삭제는 기본 켜짐(LFME_ALLOW_DELETE=0 이면 끔). LFME_ROUTES=0 이면 라우트를 등록하지 않는다.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import queue
import re
import threading
import unicodedata
import time
import zipfile
from urllib.parse import urlsplit

from aiohttp import web

from . import auth, events, firstrun, lfme, vault
from . import nodes as N

NO_STORE = {"Cache-Control": "no-store, private, max-age=0", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer"}
ZIP_MAX_FILES = int(os.environ.get("LFME_ZIP_MAX_FILES", "500"))
ZIP_MAX_BYTES = int(os.environ.get("LFME_ZIP_MAX_MB", "4096")) * 1024 * 1024
THUMB_PX = 320
THUMB_MAX_VIDEO = int(os.environ.get("LFME_THUMB_MAX_VIDEO_MB", "1024")) * 1024 * 1024
_THUMB_SEM = threading.BoundedSemaphore(2)        # 미리보기가 워크플로 실행 CPU 를 덜 뺏게
_UPLOAD_LOCK = asyncio.Semaphore(max(1, vault.UPLOAD_SEM_N))
_ZIP_SEM = asyncio.Semaphore(max(1, vault.ZIP_SEM_N))
def allow_delete() -> bool:
    """삭제는 기본 켜짐(보관함 로그인 + 같은 출처 + X-LFME 필요). LFME_ALLOW_DELETE=0 으로 끌 수 있음."""
    return os.environ.get("LFME_ALLOW_DELETE", "1") not in ("0", "false", "no")


def _hdr(**kw):
    h = dict(NO_STORE)
    h.update(kw)
    return h


def _err(status: int, msg: str):
    return web.json_response({"error": msg}, status=status, headers=_hdr())


def origin_ok(req, state_changing: bool) -> bool:
    if req.headers.get("Sec-Fetch-Site", "") == "cross-site":
        return False
    o = req.headers.get("Origin")
    if o:
        if o == "null":
            return False
        if urlsplit(o).netloc.lower() != (req.host or "").lower():
            return False
    if state_changing and req.headers.get("X-LFME") != "1":
        return False
    return True


def _q(req):
    kind = req.query.get("type", "output")
    f = req.query.get("file", "")
    kid = req.query.get("key_id", "default")
    owner = req.query.get("owner", lfme.DEFAULT_OWNER)
    asset = req.query.get("asset", lfme.DEFAULT_ASSET)
    vault.split_rel(f)
    if kind not in ("input", "output", "temp"):
        raise ValueError("type 은 input, output 또는 temp")
    return kind, f, kid, owner, asset


def _disp_name(rel: str) -> str:
    import unicodedata
    n = unicodedata.normalize("NFC", os.path.basename(rel))
    return n[:-5] if n.endswith(".lfme") else n


def _content_disposition(kind: str, name: str) -> str:
    """RFC 6266: 옛 클라이언트용 ASCII filename= 과 UTF-8 filename*= 둘 다(한글·이모지 이름 그대로)."""
    from urllib.parse import quote
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip() or "file"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


# 받는 쪽(브라우저)이 스크롤·사진 넘김·영상 Range 요청으로 중간에 끊으면 aiohttp 가
# ConnectionResetError 또는 ConnectionError("Connection lost") 를 올린다. 고장이 아니므로 조용히 멈춘다.
CLIENT_GONE = (ConnectionError,)          # ConnectionResetError·BrokenPipeError 도 ConnectionError 의 하위 클래스


async def _send(resp, data: bytes) -> bool:
    """조각 하나를 보낸다. 받는 쪽이 이미 끊었으면 False(호출한 쪽이 더 읽지 않고 멈춤)."""
    try:
        await resp.write(data)
        return True
    except CLIENT_GONE:
        return False


async def _finish(resp) -> None:
    """응답 끝을 알린다. 받는 쪽이 끊었으면 그냥 둔다."""
    try:
        await resp.write_eof()
    except CLIENT_GONE:
        pass


async def list_handler(req):
    if not origin_ok(req, False):
        return _err(403, "다른 출처 요청은 막혀 있어요")
    def work():
        return {"input": vault.list_enc("input"), "output": vault.list_enc("output"), "key_ids": vault.key_ids(),
                "allow_delete": allow_delete()}
    return web.json_response(await asyncio.to_thread(work), headers=_hdr())


# ---------- view ----------
def _thumb_cmd(exe: str, path: str, decoder: str | None = None, pick: bool = False) -> list[str]:
    """영상 1프레임 → JPEG(stdout). decoder 는 -i 앞(입력 디코더 지정, AV1 은 libdav1d).
    pick=True 면 thumbnail 필터로 앞쪽 몇십 프레임 중 대표 프레임(첫 프레임이 검은 영상·시작 pts 가 0 이 아닌 영상 대비)."""
    pre = ["-c:v", decoder] if decoder else []
    vf = ("thumbnail," if pick else "") + f"scale='min({THUMB_PX},iw)':-2"
    return [exe, "-v", "error", "-nostdin", *pre, *N.FF_IN, "-i", path, "-map", "0:v:0",
            "-frames:v", "1", "-vf", vf, "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "5", "pipe:1"]


class _ThumbAborted(Exception):
    """요청한 브라우저가 끊겨 썸네일 작업을 그만둠(L1)."""


class _ThumbCancel:
    """요청 하나의 취소 표시. 핸들러(이벤트 루프)가 켜고, 썸네일 스레드가 읽는다.
    실행 중인 ffmpeg 를 바로 끝낼 수 있게 자식 프로세스를 기억해 둔다."""

    def __init__(self):
        self.event = threading.Event()
        self._lock = threading.Lock()
        self._proc = None

    def cancelled(self) -> bool:
        return self.event.is_set()

    def cancel(self) -> None:
        self.event.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            _kill_child(proc)

    def attach(self, proc) -> None:
        with self._lock:
            self._proc = proc
            already = self.event.is_set()     # 띄우는 사이에 취소됐으면 여기서 끝냄
        if already:
            _kill_child(proc)

    def detach(self, proc) -> None:
        with self._lock:
            if self._proc is proc:
                self._proc = None


def _kill_child(proc) -> None:
    if proc.poll() is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass


def _run_thumb(cmd: list[str], fd: int, deadline: float, cancel: _ThumbCancel | None = None):
    import subprocess
    left = deadline - time.monotonic()
    if left <= 1:
        return None
    if cancel is not None and cancel.cancelled():
        raise _ThumbAborted()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            pass_fds=(fd,), env=N._child_env())
    if cancel is not None:
        cancel.attach(proc)
    try:
        try:
            out, err = proc.communicate(timeout=left)
        except subprocess.TimeoutExpired:
            _kill_child(proc)
            proc.communicate()
            if cancel is not None and cancel.cancelled():
                raise _ThumbAborted()
            return None
    finally:
        if cancel is not None:
            cancel.detach(proc)
        if proc.poll() is None:          # 예외로 빠져나가도 자식을 남기지 않음
            _kill_child(proc)
            proc.wait()
    if cancel is not None and cancel.cancelled():
        raise _ThumbAborted()            # 끊긴 요청의 실패를 재시도 이유로 쓰지 않음
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _frame_is_dark(jpg: bytes) -> bool:
    """거의 새까만 프레임인지(대표 프레임을 다시 골라 볼지 판단). 판단 못 하면 False."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(jpg)).convert("L")
        im.thumbnail((64, 64))
        px = im.tobytes()
        return bool(px) and sum(px) / len(px) < 12
    except Exception:
        return False


def _video_thumb(m, cancel: _ThumbCancel | None = None) -> bytes:
    """메모리 평문 영상 → 썸네일 JPEG. 순서: 기본 디코더 첫 프레임 → (실패 시) libdav1d → (그래도 실패 시) /usr/bin/ffmpeg+libdav1d.
    성공했지만 거의 검은 프레임이면 대표 프레임을 한 번 더 골라 덜 검은 쪽을 쓴다. 전체 60초 안에 끝낸다. 평문은 메모리(memfd)에만."""
    deadline = time.monotonic() + 60
    exe = N._ffmpeg()
    tries = [(exe, None)]
    last = None
    for decoder_exe, decoder in tries:
        r = _run_thumb(_thumb_cmd(decoder_exe, m.path, decoder), m.fd, deadline, cancel)
        if r is not None and r.returncode == 0 and r.stdout:
            break
        last = r
    else:
        r = None
    if r is None or r.returncode != 0 or not r.stdout:
        # AV1(.webm 등)은 기본 디코더가 실패할 수 있어 libdav1d 로 다시. 쓰던 ffmpeg 에 없으면 시스템 ffmpeg 도 시도.
        fallbacks = [(exe, "libdav1d")]
        if os.path.realpath(exe) != "/usr/bin/ffmpeg" and os.access("/usr/bin/ffmpeg", os.X_OK):
            fallbacks.append(("/usr/bin/ffmpeg", "libdav1d"))
        for decoder_exe, decoder in fallbacks:
            r = _run_thumb(_thumb_cmd(decoder_exe, m.path, decoder), m.fd, deadline, cancel)
            if r is not None and r.returncode == 0 and r.stdout:
                exe = decoder_exe
                break
        else:
            why = N._err(last.stderr) if last is not None else "시간 초과"
            raise RuntimeError(f"썸네일 실패: {why}")
    data = r.stdout
    if _frame_is_dark(data):
        alt = _run_thumb(_thumb_cmd(exe, m.path, None, pick=True), m.fd, deadline, cancel)
        if alt is not None and alt.returncode == 0 and alt.stdout and not _frame_is_dark(alt.stdout):
            data = alt.stdout
    return data


def _take_thumb_slot(cancel: _ThumbCancel | None) -> bool:
    """썸네일 자리를 잡는다. 기다리는 동안 요청이 끊기면 잡지 않고 False."""
    if cancel is None:
        _THUMB_SEM.acquire()
        return True
    while not cancel.cancelled():
        if _THUMB_SEM.acquire(timeout=0.1):
            if cancel.cancelled():
                _THUMB_SEM.release()
                return False
            return True
    return False


def _thumb(kind, f, kid, owner, asset, cancel: _ThumbCancel | None = None):
    """썸네일 (JPEG, 길이). 요청이 끊겨 cancel 이 켜지면 하던 일을 멈추고 None."""
    if not _take_thumb_slot(cancel):
        return None
    try:
        return _thumb_locked(kind, f, kid, owner, asset, cancel)
    except _ThumbAborted:
        return None
    finally:
        _THUMB_SEM.release()


def _thumb_locked(kind, f, kid, owner, asset, cancel):
    from PIL import Image
    fd = vault.open_enc_file(kind, f)
    try:
        key = vault.load_key(kid)
        k = vault.kind_of_name(f)
        if k == "video":
            with os.fdopen(os.dup(fd), "rb", buffering=0) as fh:
                if lfme.plain_size(fh) > THUMB_MAX_VIDEO:
                    raise ValueError("영상이 커서 썸네일을 만들지 않아요")
            with vault.decrypt_fd_to_mem(fd, key, owner, asset) as m:
                data = _video_thumb(m, cancel)
                dur = None
                if cancel is not None and cancel.cancelled():
                    return None          # 끊긴 요청이면 길이 표시용 ffprobe 도 돌리지 않음
                try:
                    info = N._probe(m)
                    d = (info.get("format") or {}).get("duration")
                    if d is not None:
                        dur = float(d)
                except Exception:
                    dur = None
                return data, dur
        buf = io.BytesIO()
        lfme.unseal_file_to(fd, buf, key, owner, asset)
    finally:
        os.close(fd)
    try:
        buf.seek(0)
        Image.init()
        im = Image.open(buf, formats=[x for x in N.PIL_FORMATS if x in Image.OPEN])
        if im.width * im.height > N.MAX_PIXELS:
            raise ValueError("사진이 너무 커요")
        im.draft("RGB", (THUMB_PX * 2, THUMB_PX * 2))
        from PIL import ImageOps
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((THUMB_PX, THUMB_PX))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=80)
        return out.getvalue(), None
    finally:
        buf.seek(0); buf.truncate(0)


def _parse_range(h: str | None, size: int):
    if not h or not h.startswith("bytes=") or "," in h:
        return None
    a, _, b = h[6:].strip().partition("-")
    try:
        if a == "":
            n = int(b)
            if n <= 0:
                return "bad"
            return max(0, size - n), size - 1
        s = int(a)
        e = int(b) if b else size - 1
    except ValueError:
        return "bad"
    if s >= size or e < s:
        return "bad"
    return s, min(e, size - 1)


def _client_gone(req, had_transport: bool) -> bool:
    """브라우저가 연결을 끊었는지. 전송 계층이 닫히는 중이거나, 있던 전송 계층이 사라졌으면 True.
    처음부터 전송 계층이 없는 요청 객체(시험용 가짜 등)는 끊긴 것으로 보지 않는다."""
    if not hasattr(req, "transport"):
        return False
    tr = req.transport
    if tr is None:
        return had_transport
    try:
        return bool(tr.is_closing())
    except Exception:
        return False


async def _await_thumb(req, work, cancel: _ThumbCancel):
    """썸네일 스레드를 기다리되, 핸들러가 취소되거나 연결이 닫히면 스레드에 취소를 알린다(L1).
    취소되면 원래 CancelledError 를 그대로 올린다."""
    had_transport = getattr(req, "transport", None) is not None
    try:
        while True:
            done, _ = await asyncio.wait({work}, timeout=0.2)
            if work in done:
                return work.result()
            if _client_gone(req, had_transport):
                cancel.cancel()
    except asyncio.CancelledError:
        cancel.cancel()
        raise
    finally:
        # 취소된 뒤 스레드가 늦게 실패해도 'exception was never retrieved' 경고가 나지 않게
        work.add_done_callback(lambda t: t.cancelled() or t.exception())


async def view_handler(req):
    if not origin_ok(req, False):
        return _err(403, "다른 출처 요청은 막혀 있어요")
    try:
        kind, f, kid, owner, asset = _q(req)
    except (ValueError, TypeError) as e:
        return _err(400, str(e))
    if req.query.get("thumb") == "1":
        cancel = _ThumbCancel()
        work = asyncio.ensure_future(asyncio.to_thread(_thumb, kind, f, kid, owner, asset, cancel))
        try:
            packed = await _await_thumb(req, work, cancel)
            if packed is None or cancel.cancelled():
                return _err(499, "요청이 끊겼어요")
            data, dur = packed if isinstance(packed, tuple) else (packed, None)
        except (ValueError, lfme.LFMEError, RuntimeError, OSError) as e:
            return _err(404 if isinstance(e, ValueError) else 422, str(e))
        except Exception:
            return _err(422, "썸네일을 만들 수 없어요")
        h = _hdr()
        if dur is not None and dur >= 0:
            h["X-LFME-Duration"] = f"{dur:.3f}"
        return web.Response(body=data, content_type="image/jpeg", headers=h)
    ext = vault.inner_ext(f)
    ctype = vault.MIME.get(ext, "application/octet-stream")
    dl = req.query.get("dl") == "1" or ctype == "application/octet-stream" or ext in ("heic", "heif")
    try:
        fd = vault.open_enc_file(kind, f)
    except (ValueError, TypeError) as e:
        return _err(404, str(e))
    fh = os.fdopen(fd, "rb", buffering=0)
    try:
        key = await asyncio.to_thread(vault.load_key, kid)
        kind_r, r = await asyncio.to_thread(lfme.open_reader, fh, key, owner, asset)
        size = len(r) if kind_r == "v1" else r.size
        rng = _parse_range(req.headers.get("Range"), size) if size else None
        if rng == "bad":
            fh.close()
            return web.Response(status=416, headers=_hdr(**{"Content-Range": f"bytes */{size}"}))
        s, e = rng if rng else (0, size - 1)
        h = _hdr(**{"Accept-Ranges": "bytes", "Content-Type": ctype,
                    "Content-Disposition": _content_disposition("attachment" if dl else "inline", _disp_name(f)),
                    "Content-Security-Policy": "sandbox; default-src 'none'"})
        if rng:
            h["Content-Range"] = f"bytes {s}-{e}/{size}"
        first = b""
        gen = None
        if size and kind_r == "v1":
            first = r[s:e + 1]
        elif size:
            gen = r.iter_range(s, e)

            def nxt():
                out = []
                n = 0
                for x in gen:
                    out.append(x)
                    n += len(x)
                    if n >= 1 << 20:
                        break
                return b"".join(out)
            first = await asyncio.to_thread(nxt)       # 첫 묶음을 검증한 뒤에야 응답 시작(변조면 422)
        resp = web.StreamResponse(status=206 if rng else 200, headers=h)
        resp.content_length = max(0, e - s + 1) if size else 0
        await resp.prepare(req)
        try:
            if first and not await _send(resp, first):
                return resp
            while gen is not None:
                b = await asyncio.to_thread(nxt)
                if not b:
                    break
                if not await _send(resp, b):
                    return resp       # 끊긴 뒤로는 다음 조각을 복호화하지 않음
            await _finish(resp)
            return resp
        finally:
            if gen is not None:
                try:
                    gen.close()       # 중간에 멈춰도 생성기(와 그 안의 읽기)를 바로 정리
                except ValueError:
                    pass              # AB-L1: to_thread(nxt) 도중 취소되면 스레드가 아직 gen 을 돌리는 중 → 닫기는 스레드가 끝난 뒤 GC 에 맡김
    except (lfme.LFMEError, RuntimeError) as e:
        if "resp" in locals() and resp.prepared:
            raise          # 이미 보낸 뒤면 연결을 끊음(검증 안 된 평문은 보내지 않음)
        return _err(422, str(e))
    except (ConnectionResetError, asyncio.CancelledError):
        raise
    finally:
        try:
            fh.close()
        except Exception:
            pass


# ---------- upload ----------
async def upload_handler(req):
    if not origin_ok(req, True):
        return _err(403, "다른 출처 요청은 막혀 있어요(X-LFME 헤더 필요)")
    mode = req.query.get("mode", "stage")
    kid = req.query.get("key_id", "default")
    name_mode = req.query.get("name_mode", "keep")
    if mode not in ("stage", "store") or name_mode not in ("keep", "random"):
        return _err(400, "mode/name_mode 값이 틀려요")
    key = None
    if mode == "store":
        try:
            key = await asyncio.to_thread(vault.load_key, kid)
        except RuntimeError as e:
            return _err(422, str(e))
    vault.STAGE.sweep()
    got = False
    try:
        await asyncio.wait_for(_UPLOAD_LOCK.acquire(), timeout=30)
        got = True
    except Exception:
        return _err(429, "업로드가 혼잡해요. 잠시 뒤에 다시 시도하세요")
    try:
        return await _upload_body(req, mode, key, name_mode)
    finally:
        if got:
            _UPLOAD_LOCK.release()


async def _upload_body(req, mode, key, name_mode):
    try:
        reader = await req.multipart()
    except Exception:
        return _err(400, "multipart 형식이 아니에요")
    done, errors, duplicates = [], [], []
    count = 0
    while True:
        try:
            part = await reader.next()
        except Exception:                       # W-I7: 멀티파트 헤더 파싱 실패(예: filename 에 NUL) → 500 대신 400
            return _err(400, "multipart 헤더를 읽을 수 없어요(파일 이름에 쓸 수 없는 글자)")
        if part is None:
            break
        if part.name != "file" or not part.filename:
            await part.release()
            continue
        count += 1
        if count > vault.UPLOAD_MAX_FILES:
            await part.release()
            errors.append({"name": part.filename, "error": "파일 수 상한 초과"})
            continue
        name = part.filename
        mem = vault.MemFile("lfme-up", limit=vault.UPLOAD_MAX)
        ok = False
        try:
            budget = vault.STAGE_MAX - vault.STAGE.total() if mode == "stage" else vault.UPLOAD_MAX
            n = 0
            while True:
                chunk = await part.read_chunk(1 << 20)
                if not chunk:
                    break
                n += len(chunk)
                if n > vault.UPLOAD_MAX or n > budget:
                    raise ValueError("크기 상한을 넘었어요")
                mem.write(chunk)
            kind = vault.sniff(mem.head(64), name)
            if kind is None:
                raise ValueError("사진(png/jpg/webp/gif/heic/avif/bmp)·영상(mp4/mov/m4v/mkv/webm/avi)만 받아요")
            if mode == "stage":
                tok = vault.STAGE.put(mem, name, kind)
                done.append({"token": tok, "name": vault.safe_name(name), "kind": kind, "size": n})
                ok = True                       # mem 은 STAGE 가 가짐
            else:
                if not vault.store_fits(n):
                    raise ValueError("보관함 저장 상한(LFME_STORE_MAX_MB)을 넘어요")
                rel, same = await asyncio.to_thread(vault.store_upload_dedup, mem, name, kind, key, name_mode)
                if same:
                    duplicates.append({"name": vault.safe_name(name), "existing": same[0], "all": same})
                else:
                    done.append({"type": "input", "file": rel, "kind": kind, "size": n})
        except ValueError as e:
            errors.append({"name": vault.safe_name(name), "error": str(e)})
            try:
                await part.release()
            except Exception:
                pass
        finally:
            if not ok:
                mem.close()
    return web.json_response({"ok": done, "errors": errors, "duplicates": duplicates}, headers=_hdr())


# ---------- zip ----------
class _QW(io.RawIOBase):
    """zipfile 이 쓰는 바이트를 큐로(디스크 없음). 탐색 불가 스트림 → zipfile 이 데이터 서술자 사용.
    stop(Event)이 켜지면(받는 쪽이 끊음) 한 번 예외를 올려 작업을 멈추고, 그 뒤 쓰기(zipfile 정리)는 버린다."""

    def __init__(self, q, stop=None):
        self.q = q
        self.stop = stop
        self.dead = False
        self.parts: list = []      # 조각 참조만 모았다가 1MB 마다 한 번 join(bytearray 키우기·복사 반복 없음)
        self.n = 0

    def writable(self):
        return True

    def write(self, b):
        n = len(b)
        if self.dead:
            return n
        if self.stop is not None and self.stop.is_set():
            self.dead = True
            self.parts = []
            raise ConnectionAbortedError("받는 쪽이 끊음")
        self.parts.append(b if isinstance(b, bytes) else bytes(b))
        self.n += n
        if self.n >= 1 << 20:
            self.flush()
        return n

    def flush(self):
        if self.parts and not self.dead:
            self.q.put(b"".join(self.parts))
            self.parts = []
            self.n = 0


def _check_files(body) -> list[tuple[str, str]]:
    fs = body.get("files") if isinstance(body, dict) else None
    if not isinstance(fs, list) or not fs:
        raise ValueError("files 가 비어 있어요")
    if len(fs) > ZIP_MAX_FILES:
        raise ValueError(f"파일이 너무 많아요(상한 {ZIP_MAX_FILES})")
    out = []
    for x in fs:
        if not isinstance(x, dict):
            raise ValueError("files 형식이 틀려요")
        t, f = x.get("type"), x.get("file")
        if t not in ("input", "output"):
            raise ValueError("type 은 input 또는 output")
        vault.split_rel(f)
        out.append((t, f))
    return out


def _zip_worker(items, key, q, err, stop=None):
    try:
        qw = _QW(q, stop)
        zf = zipfile.ZipFile(qw, "w", compression=zipfile.ZIP_STORED, allowZip64=True)
        used = set()
        for t, f, mtime in items:
            nm = unicodedata.normalize("NFC", f"{t}/{f[:-5] if f.endswith('.lfme') else f}")   # zip 안 이름도 NFC + UTF-8 플래그
            base, i = nm, 1
            while nm in used:
                stem, dot, ext = base.rpartition(".")
                nm = f"{stem}_{i}.{ext}" if dot else f"{base}_{i}"
                i += 1
            used.add(nm)
            zi = zipfile.ZipInfo(nm, date_time=time.localtime(max(mtime, 315532800))[:6])
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = 0o600 << 16
            fd = vault.open_enc_file(t, f)
            try:
                with os.fdopen(fd, "rb", buffering=0) as fh, zf.open(zi, "w", force_zip64=True) as w:
                    lfme.unseal_file_to(fh, w, key)
            except BaseException:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
        zf.close()
        qw.flush()
    except BaseException as e:      # noqa: BLE001
        err.append(e)
    finally:
        q.put(None)


def _plain_size_of(kind, f):
    fd = vault.open_enc_file(kind, f)
    try:
        with os.fdopen(os.dup(fd), "rb", buffering=0) as fh:
            return lfme.plain_size(fh), int(os.fstat(fd).st_mtime)
    finally:
        os.close(fd)


ZIP_TICKET_TTL = 60.0
_ZIP_TICKETS: dict[str, tuple] = {}      # 표 -> (만료 monotonic, 세션 쿠키 해시, items, key_id). 한 번 쓰면 지움.


def _sess_tag(req) -> str:
    import hashlib
    return hashlib.sha256((req.cookies.get(auth.COOKIE) or "").encode()).hexdigest()


def _put_ticket(req, items, kid) -> str:
    import secrets
    now = time.monotonic()
    for t in [t for t, v in _ZIP_TICKETS.items() if v[0] < now]:     # 타이머 없이, 새 표를 만들 때만 정리
        _ZIP_TICKETS.pop(t, None)
    while len(_ZIP_TICKETS) >= 16:
        _ZIP_TICKETS.pop(next(iter(_ZIP_TICKETS)))
    t = secrets.token_urlsafe(24)
    _ZIP_TICKETS[t] = (now + ZIP_TICKET_TTL, _sess_tag(req), items, kid)
    return t


def _take_ticket(req, t: str):
    """V-I4: 표를 만든 세션일 때만 표를 꺼낸다(다른 세션이 불러도 주인 표는 남음)."""
    v = _ZIP_TICKETS.get(t or "")
    if not v or v[1] != _sess_tag(req):
        return None
    _ZIP_TICKETS.pop(t, None)
    if v[0] < time.monotonic():
        return None
    return v[2], v[3]


async def zip_handler(req):
    """POST {files, key_id}: 바로 zip 스트림(예전 방식, fetch 가 통째로 받음).
    POST {files, key_id, ticket:true}: 검사만 하고 1회용 표(60초, 같은 세션만) → GET /lfme/zip?ticket= 로
    브라우저 다운로드 관리자가 바로 받아 디스크에 흘려 씀(탭 메모리에 zip 을 통째로 들지 않음)."""
    if req.method == "GET":
        if not origin_ok(req, False):
            return _err(403, "다른 출처 요청은 막혀 있어요")
        got_t = _take_ticket(req, req.query.get("ticket", ""))
        if got_t is None:
            return _err(410, "zip 표가 없거나 만료됐어요. 다시 누르세요")
        items, kid = got_t
        try:
            key = await asyncio.to_thread(vault.load_key, kid)
        except RuntimeError as e:
            return _err(422, str(e))
        return await _zip_stream(req, items, key)
    if not origin_ok(req, True):
        return _err(403, "다른 출처 요청은 막혀 있어요(X-LFME 헤더 필요)")
    try:
        body = await req.json()
        files = _check_files(body)
        kid = body.get("key_id", "default")
        key = await asyncio.to_thread(vault.load_key, kid)
    except (ValueError, TypeError) as e:
        return _err(400, str(e))
    except RuntimeError as e:
        return _err(422, str(e))
    # 크기만 먼저 확인하고 fd 는 나중에 하나씩 연다(B-M1)
    items, total = [], 0
    try:
        for kind, f in files:
            sz, mtime = _plain_size_of(kind, f)
            total += sz
            if total > ZIP_MAX_BYTES:
                raise ValueError(f"총 크기가 상한({ZIP_MAX_BYTES >> 20} MB)을 넘어요")
            items.append((kind, f, mtime))
    except (ValueError, TypeError, lfme.LFMEError) as e:
        return _err(400, str(e))
    if body.get("ticket") is True:
        t = _put_ticket(req, items, kid)
        return web.json_response({"url": f"/lfme/zip?ticket={t}", "files": len(items), "bytes": total}, headers=_hdr())
    return await _zip_stream(req, items, key)


async def _zip_stream(req, items, key):
    got = False
    try:
        await asyncio.wait_for(_ZIP_SEM.acquire(), timeout=30)
        got = True
    except Exception:
        return _err(429, "zip 이 혼잡해요. 잠시 뒤에 다시 시도하세요")
    q: queue.Queue = queue.Queue(maxsize=8)
    err: list = []
    stop = threading.Event()
    th = threading.Thread(target=_zip_worker, args=(items, key, q, err, stop), daemon=True)
    try:
        # W-I6: 응답(200)을 시작하기 전에 목록의 파일이 모두 열리는지 확인(표를 받은 뒤 지운 파일 등) → 끊긴 다운로드 대신 410 + 안내
        # X-L1: 이 확인도 세마포어를 돌려주는 finally 가 있는 try 안에서 한다(확인 중 받는 쪽이 끊겨도 자리가 새지 않게).
        try:
            for t, f, _m in items:
                os.close(await asyncio.to_thread(vault.open_enc_file, t, f))
        except (ValueError, OSError) as e:
            return _err(410, "zip 에 넣을 파일이 그사이 없어졌어요(삭제됨). 목록을 새로 고치고 다시 고르세요")
        resp = web.StreamResponse(status=200, headers=_hdr(**{
            "Content-Type": "application/zip",
            "Content-Disposition": f'attachment; filename="lfme-{time.strftime("%Y%m%d-%H%M%S")}.zip"'}))
        await resp.prepare(req)
        th.start()
        gone = False
        cancel_exc = None
        try:
            while True:
                b = await asyncio.to_thread(q.get)
                if b is None:
                    break
                if not await _send(resp, b):
                    gone = True
                    break
        except ConnectionResetError:
            gone = True                   # q.get 대기 중 등에 올라온 끊김도 같게 처리
        except asyncio.CancelledError as e:
            gone = True
            cancel_exc = e                # AB-I2: 원래 취소 예외를 그대로 다시 올림
        if gone:
            stop.set()                    # 받는 쪽이 끊으면 남은 파일을 복호화하지 않고 바로 멈춤
            while th.is_alive():
                try:
                    q.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.01)
            if cancel_exc is not None:
                raise cancel_exc
            return resp                   # 정상 끊김이라 오류 기록 없이 끝냄
        if err:
            # 중간 실패: zip 을 끝내지 않고 연결을 끊는다(받은 쪽에서 깨진 zip 으로 보임)
            raise ConnectionResetError("zip 중단: " + str(err[0])[:100])
        await _finish(resp)
        return resp
    finally:
        if got:
            _ZIP_SEM.release()


_SCAN_GATE = threading.Lock()


async def duplicates_handler(req):
    """POST /lfme/duplicates: 요청할 때만 같은 내용 묶음을 찾는다(색인에 없거나 바뀐 파일만 복호화해 해시). 폴링 없음."""
    if not origin_ok(req, True):
        return _err(403, "다른 출처 요청은 막혀 있어요(X-LFME 헤더 필요)")
    from . import dedup
    try:
        body = await req.json() if req.can_read_body else {}
    except Exception:
        body = {}
    kid = body.get("key_id", "default") if isinstance(body, dict) else "default"
    try:
        key = await asyncio.to_thread(vault.load_key, kid)
        # W-L4: 스캔은 한 번에 하나만. 진행 중이면 스레드를 잡고 기다리지 않고 바로 busy(409).
        if not _SCAN_GATE.acquire(blocking=False):
            return _err(409, "이미 같은 파일을 찾는 중이에요. 끝나면 다시 누르세요")
        try:
            res = await asyncio.to_thread(dedup.scan, key)
        finally:
            _SCAN_GATE.release()
    except RuntimeError as e:
        return _err(422, str(e))
    return web.json_response(res, headers=_hdr())


async def delete_handler(req):
    if not origin_ok(req, True):
        return _err(403, "다른 출처 요청은 막혀 있어요(X-LFME 헤더 필요)")
    if not allow_delete():
        return _err(403, "삭제가 꺼져 있어요(LFME_ALLOW_DELETE=1 일 때만)")
    try:
        files = _check_files(await req.json())
    except (ValueError, TypeError) as e:
        return _err(400, str(e))
    done, errors = [], []
    for t, f in files:
        try:
            vault.delete_enc_file(t, f)
            done.append({"type": t, "file": f})
        except (ValueError, OSError) as e:
            errors.append({"type": t, "file": f, "error": str(e)})
    if done:
        events.changed("delete")
    return web.json_response({"ok": done, "errors": errors}, headers=_hdr())


def register(routes) -> None:
    routes.get("/lfme/list")(list_handler)
    routes.get("/lfme/view")(view_handler)
    routes.get("/lfme/auth")(firstrun.status_handler)
    routes.post("/lfme/setup")(firstrun.setup_handler)
    routes.post("/lfme/login")(auth.login_handler)
    routes.post("/lfme/logout")(auth.logout_handler)
    routes.post("/lfme/upload")(upload_handler)
    routes.post("/lfme/zip")(zip_handler)
    routes.get("/lfme/zip")(zip_handler)
    routes.post("/lfme/delete")(delete_handler)
    routes.post("/lfme/duplicates")(duplicates_handler)


def make_app() -> web.Application:
    """테스트용: 같은 handler 로 작은 앱."""
    rt = web.RouteTableDef()
    register(rt)
    app = web.Application(middlewares=[auth.middleware])
    app.add_routes(rt)
    return app


def _routes_enabled() -> bool:
    return os.environ.get("LFME_ROUTES", "1") not in ("0", "false", "no")


REGISTERED = False


def announce_setup_code() -> None:
    """시작 때 설정이 안 끝났으면 1회용 설정 코드를 콘솔에 한 번 찍고 키 폴더의 setup-code(0600)에 둔다(V-M1).
    복구 문구·키는 찍지 않는다. W-M1: 출력은 sys.__stderr__(진짜 콘솔·journald)로만 — ComfyUI 코어 LogInterceptor 가 가로채는
    sys.stderr 로 찍으면 GET /internal/logs/raw 로 로그인 없이 코드가 보인다."""
    import sys
    try:
        if firstrun.credential_key_present() and not auth.password_configured():
            print("[LFME] 설치판 키가 있는데 보관함 비밀번호가 없어요. 서버에서 `lfme_keytool.py set-password` 로 정하세요.",
                  file=sys.__stderr__, flush=True)
            return
        w = vault.key_source_warning()
        if w:
            print(f"[LFME] 경고: {w}", file=sys.__stderr__, flush=True)
        code = firstrun.ensure_setup_code()
        if code:
            print(f"[LFME] 처음 설정 코드: {code}\n"
                  f"[LFME] 보관함 탭의 '처음 설정'에 이 코드를 넣으세요(파일: {firstrun.code_path()}, 0600). 설정이 끝나면 지워집니다.",
                  file=sys.__stderr__, flush=True)
    except Exception as e:
        hint = ""
        if isinstance(e, FileExistsError):     # W-L1: 옛 setup-code 가 넓은 권한·남의 소유·심볼릭 링크라 못 믿음 → 지우고 다시 시작
            hint = (f"\n[LFME] 옛 설정 코드 파일({firstrun.code_path()})을 믿을 수 없어요(권한이 넓거나 다른 사용자 소유·심볼릭 링크)."
                    " 이 파일을 지우고 ComfyUI 를 다시 시작하면 새 설정 코드가 만들어져요.")
        print(f"[LFME] 설정 코드를 준비하지 못했어요: {e}{hint}", file=sys.__stderr__, flush=True)
try:
    if _routes_enabled():
        from server import PromptServer
        register(PromptServer.instance.routes)
        app = getattr(PromptServer.instance, "app", None)
        if app is not None and auth.middleware not in getattr(app, "middlewares", []):
            app.middlewares.append(auth.middleware)
        REGISTERED = True
        announce_setup_code()
except Exception:          # ComfyUI 밖(테스트·CLI)에서는 route 없음
    pass
