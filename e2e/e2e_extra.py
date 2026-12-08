#!/usr/bin/env python3
"""한글 이름·UI 삭제·같은 내용 찾기 브라우저 확인(가짜 데이터). 이미 설정된 e2e 서버(8198)에서 돈다.
실행: tvenv/bin/python e2e/e2e_extra.py http://127.0.0.1:8198/ <base> <keydir>"""
from __future__ import annotations
import io, json, sys, time, unicodedata, zipfile
from pathlib import Path
from urllib.parse import quote
from playwright.sync_api import sync_playwright

URL, BASE, KEYDIR = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
PW = "e2e-vault-pass-" + "x7Qm"
OUT = {}
NFC = "사진 한글😀.png"
NFD = unicodedata.normalize("NFD", NFC)


def png(color, size=(40, 30)):
    from PIL import Image
    b = io.BytesIO(); Image.new("RGB", size, color).save(b, "PNG"); return b.getvalue()


with sync_playwright() as p:
    br = p.chromium.launch()
    ctx = br.new_context(accept_downloads=True)
    page = ctx.new_page()
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(URL)
    page.wait_for_selector("button:has(.pi-lock)", timeout=30000)
    page.locator("button:has(.pi-lock)").first.click()
    page.wait_for_selector(".lfme-vault input[type=password]", timeout=20000)
    page.locator(".lfme-vault input[type=password]").first.fill(PW)
    page.locator(".lfme-vault button:has-text('열기'), .lfme-vault button:has-text('로그인')").first.click()
    time.sleep(1.5)
    req = ctx.request
    H = {"X-LFME": "1"}

    def upload(name, data):
        r = req.post(URL + "api/lfme/upload?mode=store", headers=H, multipart={
            "file": {"name": name, "mimeType": "image/png", "buffer": data}})
        return r.status, r.json()

    # ---- 한글 이름
    data = png((10, 200, 30))
    st, j = upload(NFD, data)
    rel = j["ok"][0]["file"] if j.get("ok") else None
    OUT["korean_upload_status"] = st
    OUT["korean_saved_as_nfc"] = rel == "image/" + NFC + ".lfme"
    lst = req.get(URL + "api/lfme/list").json()
    OUT["korean_in_list_nfc"] = any(e["file"] == "image/" + NFC + ".lfme" for e in lst["input"])
    r = req.get(URL + "api/lfme/view", params={"type": "input", "file": "image/" + NFD + ".lfme", "dl": "1"})
    cd = r.headers.get("content-disposition", "")
    OUT["korean_download_ok"] = r.status == 200 and r.body() == data
    OUT["korean_filename_star"] = f"filename*=UTF-8''{quote(NFC, safe='')}" in cd
    r = req.post(URL + "api/lfme/zip", headers={**H, "Content-Type": "application/json"},
                 data=json.dumps({"files": [{"type": "input", "file": rel}]}))
    z = zipfile.ZipFile(io.BytesIO(r.body()))
    info = z.infolist()[0]
    OUT["korean_zip_name_nfc_utf8flag"] = info.filename == "input/image/" + NFC and bool(info.flag_bits & 0x800)

    # ---- 같은 내용
    st, j = upload("다른 이름.png", data)
    OUT["dup_upload_not_stored"] = j.get("ok") == [] and len(j.get("duplicates", [])) == 1
    OUT["dup_existing_name"] = (j.get("duplicates") or [{}])[0].get("existing", {}).get("file")
    r = req.post(URL + "api/lfme/duplicates", headers={**H, "Content-Type": "application/json"}, data="{}")
    dj = r.json()
    OUT["dup_scan_status"] = r.status
    OUT["dup_scan_groups"] = len(dj.get("groups", []))

    # ---- UI 삭제(보관함 ✕ 두 번)
    if not page.locator(".lfme-vault button[title='삭제']").count():
        page.locator("button:has(.pi-lock)").first.click()
        time.sleep(1.5)
    page.wait_for_function("document.querySelector('.lfme-vault')?.innerText.includes(" + json.dumps(NFC) + ")", timeout=10000)   # 업로드 알림으로 목록 갱신
    x = page.locator(".lfme-vault button[title='삭제']")
    OUT["delete_x_buttons"] = x.count()
    before = len(req.get(URL + "api/lfme/list").json()["input"])
    target = None
    for i in range(x.count()):
        cell = x.nth(i).locator("xpath=..")
        if NFC in cell.inner_text():
            target = x.nth(i); break
    if target:
        target.click()
        OUT["delete_first_click_label"] = target.inner_text()
        target.click()
        time.sleep(1.5)
    after_names = [e["file"] for e in req.get(URL + "api/lfme/list").json()["input"]]
    OUT["delete_removed_korean"] = ("image/" + NFC + ".lfme") not in after_names
    OUT["delete_input_count"] = [before, len(after_names)]
    OUT["page_errors"] = errs
    br.close()
print(json.dumps(OUT, ensure_ascii=False, indent=1))
