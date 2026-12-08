// comfyui-lfme 프런트엔드: 노드 미리보기·다운로드, 대량 업로드 위젯, 왼쪽 사이드바 '암호화 보관함' 탭.
// 키는 웹에서 보이지도 받지도 않는다. 미리보기·다운로드는 /lfme/view 가 메모리에서 복호화해 보냄(no-store).
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const H = { "X-LFME": "1" };
const viewURL = (type, file, extra = "") =>
  api.apiURL(`/lfme/view?type=${encodeURIComponent(type)}&file=${encodeURIComponent(file)}${extra}`);
const isVideo = (f) => /\.(mp4|mov|m4v|mkv|webm|avi)\.lfme$/i.test(f) || /^video\//.test(f);
const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "style") Object.assign(e.style, v);
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const k of kids) e.append(k);
  return e;
};
const BTN = { background: "var(--comfy-input-bg)", color: "var(--input-text, var(--fg-color))",
  border: "1px solid var(--border-color)", borderRadius: "4px", padding: "3px 8px", cursor: "pointer", fontSize: "12px" };
const button = (label, on) => el("button", { style: BTN, onclick: on }, label);
const fmtSize = (n) => n > 1 << 30 ? (n / (1 << 30)).toFixed(1) + " GB" : n > 1 << 20 ? (n / (1 << 20)).toFixed(1) + " MB" : Math.ceil(n / 1024) + " KB";

async function listAll() {
  const r = await api.fetchApi("/lfme/list", { cache: "no-store" });
  if (r.status === 401 || r.status === 403) throw new Error("잠김");
  if (!r.ok) throw new Error((await r.json()).error || r.status);
  return r.json();
}

async function upload(files, mode, statusEl, keyId) {
  const fd = new FormData();
  for (const f of files) fd.append("file", f, f.name);
  if (statusEl) statusEl.textContent = `올리는 중… ${files.length}개`;
  const q = new URLSearchParams({ mode });
  if (keyId) q.set("key_id", keyId);
  const r = await api.fetchApi(`/lfme/upload?${q}`, { method: "POST", body: fd, headers: H });
  const j = await r.json();
  if (r.status === 401 || r.status === 403) throw new Error("잠김");
  if (!r.ok) throw new Error(j.error || r.status);
  if (statusEl) statusEl.textContent = `완료 ${j.ok.length}개` + (j.errors.length ? `, 실패 ${j.errors.length}개: ${j.errors.map((e) => e.name + " " + e.error).join("; ")}` : "");
  return j;
}

function saveBlob(blob, name) {
  const a = el("a", { href: URL.createObjectURL(blob), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}

async function downloadZip(files, statusEl) {
  if (statusEl) statusEl.textContent = `zip 만드는 중… ${files.length}개`;
  const r = await api.fetchApi("/lfme/zip", { method: "POST", headers: { ...H, "Content-Type": "application/json" },
    body: JSON.stringify({ files }) });
  if (!r.ok) throw new Error((await r.json()).error || r.status);
  saveBlob(await r.blob(), (r.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/)?.[1] || "lfme.zip");
  if (statusEl) statusEl.textContent = "zip 받음";
}

function manifestOf(files) {
  return JSON.stringify({ lfme_manifest: 1, files }, null, 1);
}

// ---------- 노드 미리보기 ----------
function previewBox(node, minH = 40) {
  const box = el("div", { style: { width: "100%", display: "flex", flexDirection: "column", gap: "4px", alignItems: "stretch" } });
  node.addDOMWidget("lfme_preview", "lfme_preview", box, { serialize: false, hideOnZoom: false, getMinHeight: () => minH });
  return box;
}

function lockedLabel(msg) {
  return el("div", { style: { padding: "8px", textAlign: "center", fontSize: "13px", opacity: 0.85 } }, msg || "잠김");
}

function showMedia(box, items) {
  box.replaceChildren();
  for (const it of items) {
    const src = viewURL(it.type, it.file, `&_=${Date.now()}`);       // 잠금 뒤에 브라우저 메모리 캐시의 옛 그림이 남지 않게
    const m = isVideo(it.file)
      ? el("video", { src, controls: "", muted: "", preload: "metadata", style: { width: "100%", maxHeight: "260px" } })
      : el("img", { src, style: { width: "100%", maxHeight: "260px", objectFit: "contain" } });
    m.addEventListener("error", () => { m.replaceWith(lockedLabel("잠김")); });
    const dl = el("a", { href: viewURL(it.type, it.file, "&dl=1"), style: { fontSize: "12px", color: "var(--fg-color)" } }, "⬇ 평문으로 받기");
    box.append(m, dl);
  }
}

const THUMB_N = 2;
const _thumbQ = [];
let _thumbN = 0;
function pumpThumbs() {
  while (_thumbN < THUMB_N && _thumbQ.length) {
    const job = _thumbQ.shift();
    _thumbN++;
    Promise.resolve(job()).finally(() => { _thumbN--; pumpThumbs(); });
  }
}
function fillThumb(img, type, file, badge) {
  const run = async () => {
    try {
      const r = await fetch(viewURL(type, file, "&thumb=1"), { cache: "no-store", credentials: "same-origin" });
      if (r.status === 401 || r.status === 403) {
        img.replaceWith(lockedLabel("잠김"));
        return;
      }
      if (!r.ok) throw new Error("thumb");
      const dur = r.headers.get("X-LFME-Duration");
      const blob = await r.blob();
      const u = URL.createObjectURL(blob);
      img.src = u;
      img.addEventListener("load", () => URL.revokeObjectURL(u), { once: true });
      if (badge && dur && Number(dur) > 0) {
        const s = Number(dur);
        const t = s >= 60 ? `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}` : `${s.toFixed(1)}s`;
        badge.textContent = t;
      }
    } catch (e) {
      img.replaceWith(el("div", { style: { width: "100%", aspectRatio: "1", display: "flex", alignItems: "center", justifyContent: "center", background: "var(--comfy-input-bg)", fontSize: "18px" } }, isVideo(file) ? "🎞" : "🖼"));
    }
  };
  _thumbQ.push(run);
  pumpThumbs();
}

function hookLoad(nodeType, kind, opts = {}) {
  const orig = nodeType.prototype.onNodeCreated;
  nodeType.prototype.onNodeCreated = function () {
    const r = orig?.apply(this, arguments);
    const node = this, box = previewBox(this, opts.gallery ? 320 : 40);
    const fileW = widget(node, "file"), srcW = widget(node, "source"), keyW = widget(node, "key_id");
    const status = el("div", { style: { fontSize: "11px", opacity: 0.8, minHeight: "14px" } });
    const accept = kind === "video" ? "video/*,image/gif,image/webp,.gif,.webp" : "image/*,.heic,.heif";
    const input = el("input", { type: "file", accept, style: { display: "none" } });
    const grid = opts.gallery ? el("div", { style: { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(72px, 1fr))", gap: "4px", maxHeight: "240px", overflow: "auto", flex: "0 0 auto" } }) : null;
    const preview = el("div", { style: { width: "100%", display: "flex", flexDirection: "column", gap: "4px" } });

    let locked = false;
    const update = () => {
      const f = fileW?.value;
      if (locked) { preview.replaceChildren(lockedLabel("잠김")); return; }
      if (!f || f.startsWith("(")) { preview.replaceChildren(); return; }
      showMedia(preview, [{ type: srcW?.value || "input", file: f }]);
      if (grid) {
        for (const cell of grid.children) {
          cell.style.outline = (cell.dataset.file === f) ? "2px solid var(--fg-color)" : "";
        }
      }
    };

    const applyFile = (rel) => {
      if (!fileW || !rel) return;
      const vals = fileW.options?.values ? [...fileW.options.values] : [];
      if (!vals.includes(rel)) {
        fileW.options = fileW.options || {};
        fileW.options.values = [rel, ...vals.filter((x) => !String(x).startsWith("("))];
      }
      fileW.value = rel;
      if (srcW) srcW.value = "input";
      fileW.callback?.();
      update();
    };

    const refilter = async () => {
      try {
        const j = await listAll();
        const src = srcW?.value || "input";
        let vals = (j[src] || []).filter((e) => e.kind === kind || e.kind === null || (kind === "video" && /\.(gif|webp)\.lfme$/i.test(e.file))).map((e) => e.file);
        if (src === "input") vals = vals.filter((f) => !/^(image|video)\//.test(f) || f.startsWith(kind + "/") || (kind === "video" && f.startsWith("image/") && /\.(gif|webp)\.lfme$/i.test(f)));
        if (fileW) {
          fileW.options = fileW.options || {};
          fileW.options.values = vals.length ? vals : ["(비어 있음)"];
          if (!vals.includes(fileW.value)) fileW.value = fileW.options.values[0];
        }
        if (grid) {
          grid.replaceChildren();
          const entries = (j[src] || []).filter((e) => vals.includes(e.file));
          for (const e of entries) {
            const badge = el("span", { style: { position: "absolute", right: "2px", bottom: "2px", fontSize: "10px", background: "rgba(0,0,0,0.6)", color: "#fff", padding: "0 3px", borderRadius: "2px" } });
            const img = el("img", { alt: "", title: e.file, style: { width: "100%", aspectRatio: "1", objectFit: "cover", background: "var(--comfy-input-bg)", borderRadius: "3px", display: "block" } });
            const cell = el("button", { type: "button", "data-file": e.file, style: { position: "relative", padding: "0", border: "none", background: "transparent", cursor: "pointer" },
              onclick: () => applyFile(e.file) }, img, isVideo(e.file) ? badge : "");
            cell.dataset.file = e.file;
            grid.append(cell);
            fillThumb(img, e.type || src, e.file, isVideo(e.file) ? badge : null);
          }
        }
        locked = false;
      } catch (err) {
        if (err.message === "잠김") { locked = true; status.textContent = "잠김 — 보관함 탭에서 비밀번호로 여세요"; }
      }
      update();
    };

    input.addEventListener("change", async () => {
      if (!input.files.length) return;
      try {
        const j = await upload([...input.files], "store", status, keyW?.value || "default");
        const ok = (j.ok || []).filter((x) => x.kind === kind || (kind === "video" && x.kind === "image" && /\.(gif|webp)\.lfme$/i.test(x.file || "")));
        if (!ok.length) {
          status.textContent = (j.errors && j.errors.length) ? j.errors.map((e) => e.name + " " + e.error).join("; ") : "이 노드가 받는 형식이 아니에요";
        } else {
          // 코어 /upload/image 를 쓰지 않음. /lfme/upload mode=store → input/encrypted/{image,video}/
          if (srcW) srcW.value = "input";
          app.refreshComboInNodes?.();
          await refilter();
          applyFile(ok[0].file);
          status.textContent = `암호화해 저장: ${ok[0].file}`;
        }
      } catch (err) {
        status.textContent = "업로드 실패: " + err.message;
      }
      input.value = "";
    });

    const upBtn = button("암호화해 올리기", () => input.click());
    const kids = [upBtn, status, input];
    if (grid) kids.push(grid);
    kids.push(preview);
    box.replaceChildren(...kids);

    for (const [w, fn] of [[fileW, update], [srcW, refilter]]) {
      if (!w) continue;
      const cb = w.callback;
      w.callback = function () { const x = cb?.apply(this, arguments); fn(); return x; };
    }
    setTimeout(refilter, 50);
    return r;
  };
}

function widget(node, name) { return node.widgets?.find((w) => w.name === name); }

function hookSave(nodeType) {
  const orig = nodeType.prototype.onNodeCreated;
  nodeType.prototype.onNodeCreated = function () { const r = orig?.apply(this, arguments); this._lfmeBox = previewBox(this); return r; };
  const oe = nodeType.prototype.onExecuted;
  nodeType.prototype.onExecuted = function (msg) {
    oe?.apply(this, arguments);
    if (msg?.lfme && this._lfmeBox) showMedia(this._lfmeBox, msg.lfme);
  };
}

function hookBatch(nodeType) {
  const orig = nodeType.prototype.onNodeCreated;
  nodeType.prototype.onNodeCreated = function () { const r = orig?.apply(this, arguments); this._lfmeBox = previewBox(this); return r; };
  const oe = nodeType.prototype.onExecuted;
  nodeType.prototype.onExecuted = function (msg) {
    oe?.apply(this, arguments);
    const man = msg?.lfme_manifest?.[0];
    if (!man || !this._lfmeBox) return;
    const n = JSON.parse(man).files.length;
    this._lfmeBox.replaceChildren(el("div", { style: { fontSize: "12px" } }, `${n}개 불러옴`),
      button("비상 복호화용 목록 받기(.json)", () => saveBlob(new Blob([man], { type: "application/json" }), "lfme-manifest.json")));
  };
}

function hookUpload(nodeType) {
  const orig = nodeType.prototype.onNodeCreated;
  nodeType.prototype.onNodeCreated = function () {
    const r = orig?.apply(this, arguments);
    const node = this, stW = widget(node, "staged");
    const status = el("div", { style: { fontSize: "12px", opacity: 0.8 } });
    const input = el("input", { type: "file", multiple: "", accept: "image/*,video/*,.heic,.heif", style: { display: "none" } });
    const refresh = () => { let n = 0; try { n = JSON.parse(stW.value || "[]").length; } catch (e) {} status.textContent = `메모리에 대기 중: ${n}개 (Encrypt 노드에 연결해 실행)`; };
    input.addEventListener("change", async () => {
      if (!input.files.length) return;
      try {
        const j = await upload([...input.files], "stage", status);
        const cur = JSON.parse(stW.value || "[]");
        stW.value = JSON.stringify(cur.concat(j.ok.map((x) => x.token)));
        refresh();
        if (j.errors.length) status.textContent += ` / 실패 ${j.errors.length}개`;
      } catch (e) { status.textContent = "업로드 실패: " + e.message; }
      input.value = "";
    });
    const box = el("div", { style: { display: "flex", flexDirection: "column", gap: "4px" } },
      button("파일 여러 개 올리기", () => input.click()), button("대기 목록 비우기", () => { stW.value = "[]"; refresh(); }), status, input);
    node.addDOMWidget("lfme_upload", "lfme_upload", box, { serialize: false, hideOnZoom: false });
    setTimeout(refresh, 50);
    return r;
  };
}

function hookEncrypt(nodeType) {
  const oe = nodeType.prototype.onExecuted;
  nodeType.prototype.onExecuted = function (msg) {
    oe?.apply(this, arguments);
    const used = new Set(msg?.lfme_consumed || []);
    for (const n of app.graph?._nodes || []) {
      if (n.comfyClass !== "LFMEUploadBatch") continue;
      const w = widget(n, "staged");
      try { const t = JSON.parse(w.value || "[]"); if (t.length && t.every((x) => used.has(x))) w.value = "[]"; } catch (e) {}
    }
    app.refreshComboInNodes?.();
  };
}

// ---------- 사이드바: 암호화 보관함 ----------
function renderVault(root) {
  root.replaceChildren();
  root.classList.add("lfme-vault");
  const sel = new Map();               // key "type|file" -> {type,file}
  const status = el("div", { style: { fontSize: "12px", opacity: 0.8, minHeight: "16px", wordBreak: "break-all" } });
  const lists = el("div", { style: { display: "flex", flexDirection: "column", gap: "10px" } });
  const input = el("input", { type: "file", multiple: "", accept: "image/*,video/*,.heic,.heif", style: { display: "none" } });
  const chosen = () => [...sel.values()];
  input.addEventListener("change", async () => {
    if (!input.files.length) return;
    try { await upload([...input.files], "store", status); await load(); app.refreshComboInNodes?.(); }
    catch (e) { if (e.message === "잠김") showLogin("잠김"); else status.textContent = "업로드 실패: " + e.message; }
    input.value = "";
  });
  const bar = el("div", { style: { display: "flex", flexWrap: "wrap", gap: "4px" } },
    button("↻", () => load()),
    button("암호화 업로드", () => input.click()),
    button("zip 받기", async () => { const c = chosen(); if (!c.length) return (status.textContent = "먼저 파일을 고르세요");
      try { await downloadZip(c, status); } catch (e) { status.textContent = "zip 실패: " + e.message; } }),
    button("목록 내보내기", () => { const c = chosen(); if (!c.length) return (status.textContent = "먼저 파일을 고르세요");
      saveBlob(new Blob([manifestOf(c)], { type: "application/json" }), "lfme-manifest.json"); status.textContent = `목록 ${c.length}개 받음(비상 복호화 CLI --manifest 용)`; }),
    button("삭제", async () => { const c = chosen(); if (!c.length) return (status.textContent = "먼저 파일을 고르세요");
      if (!confirm(`암호 파일 ${c.length}개를 지울까요? 되돌릴 수 없어요.`)) return;
      const r = await api.fetchApi("/lfme/delete", { method: "POST", headers: { ...H, "Content-Type": "application/json" }, body: JSON.stringify({ files: c }) });
      const j = await r.json(); status.textContent = r.ok ? `삭제 ${j.ok.length}개` + (j.errors.length ? `, 실패 ${j.errors.length}개` : "") : "삭제 실패: " + j.error;
      await load(); app.refreshComboInNodes?.(); }),
    input);
  const lockBtn = button("🔒 잠그기", async () => {
    try { await api.fetchApi("/lfme/logout", { method: "POST", headers: H }); } catch (e) { /* 무시 */ }
    data = null; lists.replaceChildren(); sel.clear(); showLogin("잠겼어요");
  });
  const pw = el("input", { type: "password", autocomplete: "current-password", placeholder: "보관함 비밀번호",
    style: { width: "100%", boxSizing: "border-box", padding: "4px 6px", background: "var(--comfy-input-bg)", color: "var(--input-text, var(--fg-color))", border: "1px solid var(--border-color)", borderRadius: "4px" } });
  const loginMsg = el("div", { style: { fontSize: "12px", opacity: 0.85, minHeight: "16px" } });
  const doLogin = async () => {
    const v = pw.value; pw.value = "";
    if (!v) return;
    loginMsg.textContent = "확인 중…";
    try {
      const r = await api.fetchApi("/lfme/login", { method: "POST", headers: { ...H, "Content-Type": "application/json" }, body: JSON.stringify({ password: v }) });
      const j = await r.json().catch(() => ({}));
      if (r.ok) { loginMsg.textContent = ""; showVault(); return; }
      loginMsg.textContent = r.status === 429 ? `잠시 뒤 다시 시도하세요(${j.retry_after ?? "?"}초)` : (j.error || "로그인 실패");
    } catch (e) { loginMsg.textContent = "로그인 실패: " + e.message; }
  };
  pw.addEventListener("keydown", (ev) => { if (ev.key === "Enter") doLogin(); });
  const loginBox = el("div", { style: { padding: "8px", display: "flex", flexDirection: "column", gap: "8px", color: "var(--fg-color)" } },
    el("div", { style: { fontWeight: "600" } }, "암호화 보관함 (LFMEv2) — 잠김"),
    el("div", { style: { fontSize: "12px", opacity: 0.8 } }, "보관함 비밀번호를 입력하세요(키·복구 문구와 별개). 노드 실행은 비밀번호 없이 됩니다."),
    pw, button("열기", doLogin), loginMsg);
  const vaultBox = el("div", { style: { padding: "8px", display: "flex", flexDirection: "column", gap: "8px", color: "var(--fg-color)" } },
    el("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center" } },
      el("div", { style: { fontWeight: "600" } }, "암호화 보관함 (LFMEv2)"), lockBtn), bar, status, lists);
  const holder = el("div", {});
  root.append(holder);
  function showLogin(msg) { loginMsg.textContent = msg || ""; holder.replaceChildren(loginBox); setTimeout(() => pw.focus(), 30); }
  function showVault() { holder.replaceChildren(vaultBox); load(); }

  function section(title, entries) {
    const grid = el("div", { style: { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(96px, 1fr))", gap: "6px" } });
    for (const e of entries) {
      const k = e.type + "|" + e.file;
      const cb = el("input", { type: "checkbox", style: { margin: 0 } });
      cb.checked = sel.has(k);
      cb.addEventListener("change", () => { cb.checked ? sel.set(k, { type: e.type, file: e.file }) : sel.delete(k); status.textContent = `${sel.size}개 고름`; });
      const img = el("img", { loading: "lazy", src: viewURL(e.type, e.file, "&thumb=1"), alt: "", title: e.file,
        style: { width: "100%", aspectRatio: "1", objectFit: "cover", background: "var(--comfy-input-bg)", borderRadius: "3px", cursor: "pointer" },
        onclick: () => window.open(viewURL(e.type, e.file), "_blank", "noopener") });
      img.addEventListener("error", () => { img.replaceWith(el("div", { style: { width: "100%", aspectRatio: "1", display: "flex", alignItems: "center", justifyContent: "center", background: "var(--comfy-input-bg)", fontSize: "20px" } }, isVideo(e.file) ? "🎞" : "🖼")); });
      grid.append(el("label", { style: { display: "flex", flexDirection: "column", gap: "2px", fontSize: "11px", overflow: "hidden" } },
        img, el("span", { style: { display: "flex", gap: "3px", alignItems: "center", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" } }, cb, e.file.split("/").pop().replace(/\.lfme$/, "")),
        el("span", { style: { opacity: 0.6 } }, fmtSize(e.size))));
    }
    const all = button("전체", () => { const on = entries.some((e) => !sel.has(e.type + "|" + e.file));
      for (const e of entries) on ? sel.set(e.type + "|" + e.file, { type: e.type, file: e.file }) : sel.delete(e.type + "|" + e.file); draw(); });
    return el("div", {}, el("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", margin: "4px 0", fontSize: "12px", opacity: 0.9 } },
      `${title} (${entries.length})`, entries.length ? all : ""), entries.length ? grid : el("div", { style: { fontSize: "11px", opacity: 0.6 } }, "비어 있음"));
  }
  let data = null;
  function draw() {
    if (!data) return;
    const inp = data.input;
    lists.replaceChildren(
      section("입력 · 사진 (input/encrypted/image)", inp.filter((e) => e.file.startsWith("image/"))),
      section("입력 · 영상 (input/encrypted/video)", inp.filter((e) => e.file.startsWith("video/"))),
      ...(inp.some((e) => !/^(image|video)\//.test(e.file)) ? [section("입력 · 기타 (input/encrypted)", inp.filter((e) => !/^(image|video)\//.test(e.file)))] : []),
      section("출력 (output/encrypted)", data.output));
  }
  async function load() {
    try { data = await listAll(); draw(); }
    catch (e) { if (e.message === "잠김") showLogin("잠김 — 비밀번호를 입력하세요"); else status.textContent = "목록 실패: " + e.message; }
  }
  (async () => {
    try {
      const r = await api.fetchApi("/lfme/auth", { cache: "no-store" });
      const j = await r.json();
      if (r.ok && j.locked === false) showVault();
      else showLogin(j.configured === false ? "비밀번호가 아직 설정되지 않았어요(keytool set-password)" : "");
    } catch (e) { showLogin("서버에 연결할 수 없어요"); }
  })();
}

app.registerExtension({
  name: "lfme.vault",
  async setup() {
    const em = app.extensionManager;
    if (em?.registerSidebarTab) {
      em.registerSidebarTab({ id: "lfme-vault", icon: "pi pi-lock", title: "암호화 보관함", tooltip: "암호화 보관함 (LFMEv2)",
        type: "custom", render: (e) => renderVault(e) });
    }
  },
  async beforeRegisterNodeDef(nodeType, nodeData) {
    switch (nodeData.name) {
      case "LFMELoadEncryptedVideo": return hookLoad(nodeType, "video");
      case "LFMELoadEncryptedPhoto": return hookLoad(nodeType, "image");
      case "LFMELoadVideoGallery": return hookLoad(nodeType, "video", { gallery: true });
      case "LFMELoadImageGallery": return hookLoad(nodeType, "image", { gallery: true });
      case "LFMELoadEncryptedBatch": return hookBatch(nodeType);
      case "LFMESaveVideoEncrypted": case "LFMESavePhotoEncrypted":
      case "LFMECreateVideo": case "LFMEPreviewImage": case "LFMEPreviewVideo":
        return hookSave(nodeType);
      case "LFMEUploadBatch": return hookUpload(nodeType);
      case "LFMEEncryptUploads": return hookEncrypt(nodeType);
    }
  },
});
