#!/usr/bin/env python3
"""보관함 사이드바 탭·노드 미리보기 화면 캡처(데모 ComfyUI, 별도 포트, 127.0.0.1). 합성 미디어만."""
from __future__ import annotations
import json, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8197/"
SHOTS = Path(sys.argv[2] if len(sys.argv) > 2 else "/workspace/comfy-lfme-demo/shots")
EX = Path(__file__).resolve().parent.parent / "examples"
SHOTS.mkdir(parents=True, exist_ok=True)

with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    logs = []
    pg.on("console", lambda m: logs.append(f"{m.type}: {m.text}"))
    pg.goto(URL, wait_until="networkidle")
    pg.wait_for_function("() => window.app && window.app.graph && window.app.extensionManager", timeout=60000)
    time.sleep(2)
    for _ in range(3):                      # 첫 실행 안내·템플릿 창 닫기
        if pg.locator("[data-testid=dialog-overlay]").count() == 0:
            break
        pg.keyboard.press("Escape"); time.sleep(1)
    # 사이드바 탭 열기
    btn = pg.locator(".lfme-vault-tab-button, button[aria-label*='암호화'], [data-testid*='lfme-vault']").first
    if btn.count() == 0:
        btn = pg.locator("button:has(i.pi-lock), button:has(.pi-lock)").first
    btn.click()
    try:
        pg.wait_for_selector(".lfme-vault img", timeout=30000)
    except Exception:
        pg.screenshot(path=str(SHOTS / "debug-vault.png")); raise
    time.sleep(3)
    pg.screenshot(path=str(SHOTS / "10-vault-tab.png"))
    # 두 개 골라 선택 상태
    cbs = pg.locator(".lfme-vault input[type=checkbox]")
    for i in range(min(2, cbs.count())):
        cbs.nth(i).check()
    time.sleep(0.5)
    pg.screenshot(path=str(SHOTS / "11-vault-selected.png"))
    btn.click()
    time.sleep(1)
    # 예시 워크플로(로더만 바꾼 것) 띄우기
    for name, shot in (("video-lfme.api.json", "12-video-swap-workflow.png"), ("photo-lfme.api.json", "13-photo-swap-workflow.png")):
        wf = json.loads((EX / name).read_text())
        pg.evaluate("async (wf) => { await window.app.loadApiJson(wf, 'lfme-example'); }", wf)
        time.sleep(3)
        pg.evaluate("""() => { const a = window.app; const c = a.canvas; if (c.ds) { c.ds.scale = 0.8; c.ds.offset = [120, 60]; } a.graph.setDirtyCanvas(true, true); }""")
        time.sleep(2)
        pg.screenshot(path=str(SHOTS / shot))
    (SHOTS / "capture-console.log").write_text("\n".join(logs[-200:]))
    b.close()
print("ok", sorted(x.name for x in SHOTS.iterdir()))
