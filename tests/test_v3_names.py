"""한글(NFC/NFD)·공백·이모지 파일 이름: 업로드 → 저장 → 목록 → 불러오기 → 저장 prefix → 한 개 받기(filename*) → zip(UTF-8 플래그).
경로 탈출(.., /, \\, NUL, 제어문자)은 그대로 막는다."""
from __future__ import annotations
import io, unicodedata, zipfile
from urllib.parse import quote
import pytest
from conftest import FIX
from test_v2_routes import H, run

aiohttp = pytest.importorskip("aiohttp")

NFC = "사진 한글😀.png"
NFD = unicodedata.normalize("NFD", NFC)


def _png_bytes(N):
    return N.lfme.unseal((FIX / "photo.png.lfme").read_bytes(), N.load_key("test"))


async def _upload(c, name, data):
    body = (f'--b\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: image/png\r\n\r\n').encode() \
        + data + b"\r\n--b--\r\n"
    r = await c.post("/lfme/upload?mode=store", data=body, headers={**H, "Content-Type": "multipart/form-data; boundary=b"})
    return r.status, await r.json()


def test_safe_name_keeps_korean_and_blocks_paths(N):
    s = N.vault.safe_name
    assert s(NFC) == NFC and s(NFD) == NFC                    # NFD → NFC
    assert s("한글 mixed 😀.PNG") == "한글 mixed 😀.png"
    assert s("../../etc/passwd.png") == "passwd.png"
    assert s("..\\..\\x.png") == "x.png"
    assert s(".hidden.png") == "hidden.png" and s("..") == "file"
    assert s("a\x00b.png") == "a_b.png" and s("a\u202eb.png") == "a_b.png"
    assert len(s("가" * 300 + ".png").encode()) <= 250 and len((s("가" * 300 + ".png") + ".lfme").encode()) <= 255


def test_split_rel_korean_ok_traversal_blocked(N):
    assert N.vault.split_rel("image/" + NFD) == ["image", NFC]
    for bad in ("../x", "a/../../x", "/abs", "a\\b", "a\x00b", ".hidden", "a/.b", "a\nb"):
        with pytest.raises(ValueError):
            N.vault.split_rel(bad)


def test_upload_store_list_load_download_zip_korean(N, R):
    data = _png_bytes(N) + b"korean-name-test"
    async def t(c):
        st, j = await _upload(c, NFD, data)                  # macOS/iOS 식 NFD
        assert st == 200 and j["ok"], j
        rel = j["ok"][0]["file"]
        assert rel == "image/" + NFC + ".lfme", ascii(rel)
        st, j = await _upload(c, NFC, data + b"2")           # 같은 이름(NFC), 다른 내용 → 덮어쓰지 않고 _1
        assert j["ok"][0]["file"] == "image/" + NFC[:-4] + "_1.png.lfme"
        lst = await (await c.get("/lfme/list")).json()
        names = [e["file"] for e in lst["input"]]
        assert rel in names and N.vault.split_rel(rel)
        assert "image/" + NFC + ".lfme" in N.LFMELoadEncryptedPhoto.INPUT_TYPES()["required"]["file"][0]
        r = await c.get("/lfme/view", params={"type": "input", "file": "image/" + NFD + ".lfme", "dl": "1"})
        assert r.status == 200 and await r.read() == data    # NFD 로 요청해도 찾음
        cd = r.headers["Content-Disposition"]
        assert f"filename*=UTF-8''{quote(NFC, safe='')}" in cd and cd.startswith('attachment; filename="')
        r = await c.post("/lfme/zip", json={"files": [{"type": "input", "file": rel}]}, headers=H)
        z = zipfile.ZipFile(io.BytesIO(await r.read()))
        info = z.infolist()[0]
        assert info.filename == "input/image/" + NFC and info.flag_bits & 0x800 and z.read(info) == data
    run(R, t)
    img, _ = N.LFMELoadEncryptedPhoto().load("image/" + NFD + ".lfme", "test")
    assert tuple(img.shape)[0] == 1


def test_disk_nfd_file_is_listed_as_nfc_and_openable(N):
    d = N.ROOT / "input" / "encrypted" / "image"
    d.mkdir(parents=True, exist_ok=True)
    import shutil
    shutil.copy(FIX / "photo.png.lfme", d / unicodedata.normalize("NFD", "디스크.png.lfme"))
    names = [e["file"] for e in N.vault.list_enc("input")]
    assert "image/디스크.png.lfme" in names and not any(unicodedata.normalize("NFD", "디스크.png.lfme") == n.split("/")[-1] for n in names)
    N.LFMELoadEncryptedPhoto().load("image/디스크.png.lfme", "test")
    N.vault.delete_enc_file("input", "image/디스크.png.lfme")
    assert not any("디스크" in n for n in N.vault.list_enc("input"))


def test_save_with_korean_prefix(N):
    import torch
    out = N.LFMESavePhotoEncrypted().save(torch.zeros(1, 8, 8, 3), unicodedata.normalize("NFD", "결과 사진"), "png", 90, "test")
    rel = out["result"][0]
    assert rel.startswith("encrypted/결과 사진_"), ascii(rel)
    N.LFMELoadEncryptedPhoto().load(rel[len("encrypted/"):], "test", source="output")
    for bad in ("../x", "a/b", ".hidden", "a\\b", "", "x\x00"):
        with pytest.raises(ValueError):
            N.LFMESavePhotoEncrypted().save(torch.zeros(1, 8, 8, 3), bad, "png", 90, "test")
