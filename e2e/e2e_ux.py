#!/usr/bin/env python3
"""lfme-ux-install 실제 ComfyUI + 헤드리스 Chromium 확인(가짜 데이터·새 키만).

순서: 첫 실행 설정(복구 문구 확인) → 잠금 → Load 노드 '잠김' → 보관함 열기 → 노드가 새로고침 없이 갱신(시간 측정)
→ 디스크에 직접 넣은 파일은 R 로 보임 → 업로드는 알림으로 보임 → Load→Save 실행 → 출력 목록 알림·미리보기·평문 받기
→ zip 받기(브라우저 다운로드) → 결과 JSON. 복구 문구·비밀번호는 출력하지 않는다.
실행: /workspace/pwvenv/bin/python e2e/e2e_ux.py http://127.0.0.1:8198/ <ComfyUI 기준 폴더> <LFME_KEY_DIR>
"""
from __future__ import annotations
import io, json, sys, time, zipfile
from pathlib import Path
from PIL import Image
from playwright.sync_api import sync_playwright

URL, BASE, KEYDIR = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
PKG = BASE / "custom_nodes" / "comfyui-lfme"
PW = "e2e-vault-pass-" + "x7Qm"
OUT = {}


def png(color, size=(48, 32)):
    b = io.BytesIO(); Image.new("RGB", size, color).save(b, "PNG"); return b.getvalue()


def wait(page, js, arg=None, timeout=15.0):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        v = page.evaluate(js, arg)
        if v:
            return time.perf_counter() - t0, v
        time.sleep(0.05)
    return None, page.evaluate(js, arg)


def node_files(page, nid):
    return page.evaluate("""(id) => { const n = window.app.graph.getNodeById(id); const w = n.widgets.find(w => w.name === 'file');
      return {values: [...(w.options.values || [])], value: w.value}; }""", nid)


def main():
    t_all = time.perf_counter()
    with sync_playwright() as p:
        br = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
        ctx = br.new_context(viewport={"width": 1600, "height": 1100}, accept_downloads=True)
        page = ctx.new_page()
        logs = []
        page.on("console", lambda m: logs.append(m.text))
        page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        wait(page, "() => !!(window.app && window.app.graph && window.app.extensionManager)", timeout=60)
        time.sleep(1.5)
        for _ in range(3):
            page.keyboard.press("Escape"); time.sleep(0.2)
        # ---- 5. 첫 실행 설정
        btn = page.locator("button:has(.pi-lock)")
        btn.first.click()
        page.wait_for_selector(".lfme-vault :text('처음 설정')", timeout=20000)
        pws = page.locator(".lfme-vault input[type=password]")
        pws.nth(0).fill(PW); pws.nth(1).fill(PW)
        code_in = page.locator(".lfme-vault input[placeholder^='설정 코드']")
        OUT["setup_code_field"] = code_in.count() > 0
        if code_in.count():
            code_in.first.fill((KEYDIR / "setup-code").read_text().strip())   # 콘솔/파일의 1회용 코드(V-M1)
        page.locator(".lfme-vault button:has-text('설정하기')").click()
        page.wait_for_selector(".lfme-vault :text('복구 문구(24단어)')", timeout=20000)
        words = page.evaluate("""() => [...document.querySelectorAll('.lfme-vault div')].map(d => d.textContent)
            .filter(t => /^\\d+\\. [a-z]+$/.test(t)).map(t => t.split(' ')[1])""")
        OUT["phrase_words_shown"] = len(words)
        keyf = KEYDIR / "lfme.key"
        OUT["key_file_mode"] = oct(keyf.stat().st_mode & 0o777); OUT["key_dir_mode"] = oct(KEYDIR.stat().st_mode & 0o777)
        page.locator(".lfme-vault button:has-text('적어 두었어요')").click()
        ins = page.locator(".lfme-vault input[type=text]")
        for i in range(2):
            ph = ins.nth(i).get_attribute("placeholder"); k = int(ph.split("번째")[0]) - 1
            ins.nth(i).fill(words[k])
        page.locator(".lfme-vault button:has-text('확인')").click()
        page.wait_for_selector(".lfme-vault button:has-text('잠그기')", timeout=15000)
        OUT["phrase_left_in_dom"] = page.evaluate("(w) => document.body.innerText.includes(w.join(' ').slice(0, 40))", words[:6])
        log_txt = (BASE.parent / "logs" / "zip.log").read_text(errors="ignore")
        OUT["phrase_in_server_log"] = any(" ".join(words[i:i + 3]) in log_txt for i in range(22))
        OUT["phrase_in_console"] = any(words[0] in l and words[1] in l for l in logs)
        words = None
        # ---- 업로드 2장(보관함)
        page.set_input_files(".lfme-vault input[type=file]", files=[
            {"name": "a.png", "mimeType": "image/png", "buffer": png((200, 30, 30))},
            {"name": "b.png", "mimeType": "image/png", "buffer": png((30, 200, 30))}])
        wait(page, "() => document.querySelector('.lfme-vault').innerText.includes('입력 · 사진 (input/encrypted/image) (2)')")
        # ---- 잠금 → Load 노드 → 열기(3)
        page.locator(".lfme-vault button:has-text('잠그기')").click()
        page.wait_for_selector(".lfme-vault input[type=password]", timeout=10000)
        nid = page.evaluate("""() => { const n = LiteGraph.createNode('LFMELoadImageGallery'); n.pos = [80, 80]; window.app.graph.add(n); return n.id; }""")
        dt, _ = wait(page, "(id) => { const n = window.app.graph.getNodeById(id); return /잠김/.test(n.widgets.find(w=>w.name==='lfme_preview')?.element?.innerText || ''); }", nid)
        OUT["load_node_locked_shown"] = dt is not None
        page.locator(".lfme-vault input[type=password]").fill(PW)
        t0 = time.perf_counter()
        page.locator(".lfme-vault button:has-text('열기')").click()
        dt, v = wait(page, "(id) => { const n = window.app.graph.getNodeById(id); const w = n.widgets.find(w=>w.name==='file');"
                           " const box = n.widgets.find(w=>w.name==='lfme_preview').element;"
                           " return (w.options.values||[]).filter(x => x.startsWith('image/')).length === 2 && !/잠김/.test(box.innerText) &&"
                           " box.querySelectorAll('img[src^=\"blob:\"]').length >= 2 ? box.querySelectorAll('img').length : 0; }", nid)
        OUT["unlock_to_node_updated_s"] = round(time.perf_counter() - t0, 3) if dt is not None else None
        OUT["reloads"] = 0
        # ---- 2. 디스크에 직접 넣은 파일(알림 없음) → R
        src = PKG / "lfme.py"
        sys.path.insert(0, str(PKG))
        import lfme  # noqa
        key = lfme.Key(lfme.parse_master(keyf.read_bytes()), "default")
        (BASE / "input" / "encrypted" / "image" / "disk.png.lfme").write_bytes(lfme.seal(png((30, 30, 200)), key))
        key = None
        time.sleep(0.5)
        before = "image/disk.png.lfme" in node_files(page, nid)["values"]
        page.mouse.click(800, 900)
        page.keyboard.press("r")
        dt, _ = wait(page, "(id) => { const n = window.app.graph.getNodeById(id); const w = n.widgets.find(w=>w.name==='file');"
                           " return (w.options.values||[]).includes('image/disk.png.lfme') && n.widgets.find(w=>w.name==='lfme_preview').element.querySelectorAll('button[data-file=\"image/disk.png.lfme\"]').length === 1; }", nid)
        OUT["R_shows_disk_file"] = (not before) and dt is not None
        OUT["R_s"] = round(dt, 3) if dt else None
        # ---- 업로드(API) → 알림으로 노드 갱신(R 없이)
        t0 = time.perf_counter()
        page.evaluate("""async (b64) => { const bin = Uint8Array.from(atob(b64), c => c.charCodeAt(0)); const fd = new FormData();
            fd.append('file', new Blob([bin], {type: 'image/png'}), 'c.png');
            await fetch('/api/lfme/upload?mode=store', {method: 'POST', body: fd, headers: {'X-LFME': '1'}}); }""",
                      __import__("base64").b64encode(png((220, 220, 30))).decode())
        dt, _ = wait(page, "(id) => node_has(id)".replace("node_has(id)", "(window.app.graph.getNodeById(id).widgets.find(w=>w.name==='file').options.values||[]).includes('image/c.png.lfme')"), nid)
        OUT["upload_event_to_node_s"] = round(time.perf_counter() - t0, 3) if dt is not None else None
        # ---- 4. Load → Save 실행 → 출력 목록·미리보기·평문 받기
        ids = page.evaluate("""(lid) => { const L = window.app.graph.getNodeById(lid);
            L.widgets.find(w=>w.name==='file').value = 'image/a.png.lfme'; L.widgets.find(w=>w.name==='file').callback?.();
            const S = LiteGraph.createNode('LFMESavePhotoEncrypted'); S.pos = [700, 80]; window.app.graph.add(S);
            L.connect(0, S, 0);
            const O = LiteGraph.createNode('LFMELoadEncryptedPhoto'); O.pos = [80, 700]; window.app.graph.add(O);
            const sw = O.widgets.find(w=>w.name==='source'); sw.value = 'output'; sw.callback?.();
            return [S.id, O.id]; }""", nid)
        time.sleep(1.0)
        n_out_before = len([x for x in node_files(page, ids[1])["values"] if not x.startswith("(")])
        t0 = time.perf_counter()
        page.evaluate("async () => { await window.app.queuePrompt(0); }")
        dt, v = wait(page, "(sid) => { const S = window.app.graph.getNodeById(sid); const a = S.widgets.find(w=>w.name==='lfme_preview')?.element?.querySelector('a');"
                           " return a ? a.href : null; }", ids[0], timeout=60)
        OUT["run_to_save_preview_s"] = round(time.perf_counter() - t0, 3) if dt is not None else None
        dl_href = v
        OUT["dl_href"] = (v or "")[:60]
        dt, _ = wait(page, "(a) => (window.app.graph.getNodeById(a[0]).widgets.find(w=>w.name==='file').options.values||[]).filter(x=>!x.startsWith('(')).length > a[1]",
                     [ids[1], n_out_before], timeout=20)
        OUT["output_list_updated_by_event"] = dt is not None
        with page.expect_download() as d:
            page.evaluate("(h) => { const a = document.createElement('a'); a.href = h; document.body.append(a); a.click(); a.remove(); }", dl_href)
        got = Path(d.value.path()).read_bytes()
        im = Image.open(io.BytesIO(got))
        OUT["download_plain_png"] = (im.format, im.size, im.getpixel((5, 5)))
        # ---- 1. zip 받기(브라우저 다운로드)
        page.locator(".lfme-vault button:has-text('↻')").click(); time.sleep(0.8)
        page.locator(".lfme-vault button:has-text('전체')").first.click()
        t0 = time.perf_counter()
        with page.expect_download() as d:
            page.locator(".lfme-vault button:has-text('zip 받기')").click()
        OUT["zip_click_to_download_start_s"] = round(time.perf_counter() - t0, 3)
        z = zipfile.ZipFile(d.value.path())
        OUT["zip_names"] = sorted(z.namelist()); OUT["zip_ok"] = z.testzip() is None
        OUT["console_errors"] = [l for l in logs if "error" in l.lower() and "lfme" in l.lower()][:5]
        br.close()
    OUT["total_s"] = round(time.perf_counter() - t_all, 1)


try:
    main()
finally:
    print(json.dumps(OUT, ensure_ascii=False, indent=1, default=str))
