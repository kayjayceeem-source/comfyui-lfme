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
  const dup = j.duplicates || [];
  if (statusEl) statusEl.textContent = `완료 ${j.ok.length}개`
    + (dup.length ? `, 이미 있음 ${dup.length}개(새로 저장 안 함): ${dup.map((d) => d.existing.file).join(", ")}` : "")
    + (j.errors.length ? `, 실패 ${j.errors.length}개: ${j.errors.map((e) => e.name + " " + e.error).join("; ")}` : "");
  return j;
}

function saveBlob(blob, name) {
  const a = el("a", { href: URL.createObjectURL(blob), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}

// zip: 서버가 검사하고 1회용 표(60초)를 주면, 브라우저 다운로드가 GET 으로 바로 받아 디스크에 흘려 씀.
// (예전: fetch 가 zip 전체를 탭 메모리에 받은 뒤에야 저장이 시작됨)
async function downloadZip(files, statusEl) {
  if (statusEl) statusEl.textContent = `zip 준비 중… ${files.length}개`;
  const r = await api.fetchApi("/lfme/zip", { method: "POST", headers: { ...H, "Content-Type": "application/json" },
    body: JSON.stringify({ files, ticket: true }) });
  const j = await r.json().catch(() => ({}));
  if (r.status === 401 || r.status === 403) throw new Error("잠김");
  if (!r.ok) throw new Error(j.error || r.status);
  const a = el("a", { href: api.apiURL(j.url), download: "" });
  document.body.append(a); a.click(); a.remove();
  if (statusEl) statusEl.textContent = `zip 받는 중(브라우저 다운로드): ${j.files}개, ${fmtSize(j.bytes)}`;
}

// ---------- 목록 갱신 알림(폴링 없음) ----------
// 서버 웹소켓 'lfme.changed'(업로드·저장·삭제), 보관함 열기/잠그기, 다른 탭(BroadcastChannel) 때만 다시 부른다.
const LISTENERS = new Set();          // 열린 Load 노드·보관함 탭의 다시 부르기 함수
let _refreshTimer = null;
function refreshAll() {               // 한꺼번에 여러 번 와도(사진 20장 저장 등) 한 번만
  if (_refreshTimer) return;
  _refreshTimer = setTimeout(() => { _refreshTimer = null; for (const fn of LISTENERS) fn(); }, 150);
}
const BC = typeof BroadcastChannel === "function" ? new BroadcastChannel("lfme") : null;
function authChanged() { refreshAll(); BC?.postMessage("auth"); }
if (BC) BC.onmessage = () => refreshAll();
api.addEventListener("lfme.changed", () => refreshAll());

function manifestOf(files) {
  return JSON.stringify({ lfme_manifest: 1, files }, null, 1);
}

// ---------- 같은 내용 찾기(요청할 때만) ----------
async function scanDuplicates(lists, status) {
  status.textContent = "같은 파일 찾는 중…";
  try {
    const r = await api.fetchApi("/lfme/duplicates", { method: "POST", headers: { ...H, "Content-Type": "application/json" }, body: "{}" });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401 || r.status === 403) throw new Error("잠김");
    if (!r.ok) throw new Error(j.error || r.status);
    const box = el("div", { class: "lfme-dups", style: { border: "1px solid var(--border-color)", borderRadius: "4px", padding: "6px", fontSize: "12px" } });
    if (!j.groups.length) { status.textContent = `같은 내용 없음(파일 ${j.scanned}개 확인)`; lists.querySelector(".lfme-dups")?.remove(); return; }
    box.append(el("div", { style: { fontWeight: "600", marginBottom: "4px" } }, `같은 내용 묶음 ${j.groups.length}개 (파일 ${j.scanned}개 확인). 남길 것 하나를 빼고 지우세요.`));
    for (const g of j.groups) {
      const row = el("div", { style: { margin: "4px 0" } }, el("div", { style: { opacity: 0.7 } }, `${fmtSize(g.size)} × ${g.files.length}개`));
      g.files.forEach((f, i) => {
        const line = el("div", { style: { display: "flex", gap: "6px", alignItems: "center" } },
          el("span", { style: { flex: "1", overflow: "hidden", textOverflow: "ellipsis" } }, `${f.type}/${f.file}` + (i === 0 ? " (가장 먼저)" : "")));
        if (i > 0) {
          const b = confirmDeleteButton(f, () => line.remove(), (e) => { status.textContent = "삭제 실패: " + e.message; });
          b.style.position = "static"; b.textContent = "🗑";
          line.append(b);
        }
        row.append(line);
      });
      box.append(row);
    }
    lists.querySelector(".lfme-dups")?.remove();
    lists.prepend(box);
    status.textContent = `같은 내용 묶음 ${j.groups.length}개`;
  } catch (e) { status.textContent = "찾기 실패: " + e.message; }
}

// ---------- 삭제(한 번 더 눌러 확인) ----------
async function deleteFiles(files) {
  const r = await api.fetchApi("/lfme/delete", { method: "POST", headers: { ...H, "Content-Type": "application/json" },
    body: JSON.stringify({ files }) });
  const j = await r.json().catch(() => ({}));
  if (r.status === 401) throw new Error("잠김");
  if (!r.ok) throw new Error(j.error || r.status);
  refreshAll();                      // 서버 알림도 오지만 이 탭은 바로
  return j;
}
const XBTN = { position: "absolute", top: "2px", right: "2px", border: "none", borderRadius: "3px", padding: "0 5px",
  fontSize: "11px", lineHeight: "16px", cursor: "pointer", background: "rgba(0,0,0,0.6)", color: "#fff" };
function confirmDeleteButton(item, onDone, onError) {
  let armed = false, timer = null;
  const b = el("button", { type: "button", title: "삭제", style: XBTN }, "✕");
  const reset = () => { armed = false; b.textContent = "✕"; b.style.background = "rgba(0,0,0,0.6)"; };
  b.addEventListener("click", async (ev) => {
    ev.preventDefault(); ev.stopPropagation();
    if (!armed) {
      armed = true; b.textContent = "삭제?"; b.style.background = "#b3261e";
      clearTimeout(timer); timer = setTimeout(reset, 3000);        // 3초 안에 다시 안 누르면 취소
      return;
    }
    clearTimeout(timer); reset();
    try { const j = await deleteFiles([{ type: item.type, file: item.file }]);
      if (j.errors?.length) throw new Error(j.errors[0].error);
      onDone?.(); } catch (e) { onError?.(e); }
  });
  return b;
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

const CODEC_MSG = "미리보기 코덱 미지원 — 다운로드/노드 실행은 가능";

// <video> 가 못 여는 경우(코덱·컨테이너)와 잠김(401/403)을 가른다. 서버 썸네일(ffmpeg)을 대신 보여 주고,
// 그것도 안 되면 잠김이 아닐 때는 코덱 안내만 보인다. 받기 링크는 그대로 둔다.
async function videoFallback(m, it, bust) {
  if (!m.isConnected) return;
  let r = null;
  try {
    r = await fetch(viewURL(it.type, it.file, `&thumb=1&_=${bust}`), { cache: "no-store", credentials: "same-origin" });
  } catch (e) { /* 네트워크 오류: 아래에서 코덱 안내 */ }
  if (!m.isConnected) return;
  if (r && (r.status === 401 || r.status === 403)) { m.replaceWith(lockedLabel("잠김")); return; }
  const note = lockedLabel(CODEC_MSG);
  if (r && r.ok) {
    const u = URL.createObjectURL(await r.blob());
    const img = el("img", { src: u, alt: "", style: { width: "100%", maxHeight: "260px", objectFit: "contain" } });
    img.addEventListener("load", () => URL.revokeObjectURL(u), { once: true });
    img.addEventListener("error", () => { URL.revokeObjectURL(u); img.replaceWith(note); }, { once: true });
    m.replaceWith(img);
    img.after(note);
  } else {
    m.replaceWith(note);
  }
}

function showMedia(box, items) {
  box.replaceChildren();
  for (const it of items) {
    const bust = Date.now();                                          // 잠금 뒤에 브라우저 메모리 캐시의 옛 그림이 남지 않게
    const src = viewURL(it.type, it.file, `&_=${bust}`);
    const video = isVideo(it.file);
    // poster: 브라우저가 preload=metadata 로 첫 프레임을 못 그리는 영상(moov 가 뒤, HEVC·AV1·MKV)도 서버 썸네일을 바로 보여 줌
    const m = video
      ? el("video", { src, poster: viewURL(it.type, it.file, `&thumb=1&_=${bust}`), controls: "", muted: "", preload: "metadata",
        style: { width: "100%", maxHeight: "260px" } })
      : el("img", { src, style: { width: "100%", maxHeight: "260px", objectFit: "contain" } });
    if (video) {
      m.addEventListener("error", () => { videoFallback(m, it, bust); });
      // 미디어 오류는 <video> 가 아니라 <source> 없이 내부에서 날 수도 있어, 오류 코드가 있으면 같이 본다
      m.addEventListener("loadedmetadata", () => { if (m.error) videoFallback(m, it, bust); });
    } else {
      m.addEventListener("error", () => { m.replaceWith(lockedLabel("잠김")); });
    }
    const dl = el("a", { href: viewURL(it.type, it.file, "&dl=1"), style: { fontSize: "12px", color: "var(--fg-color)" } }, "⬇ 평문으로 받기");
    box.append(m, dl);
  }
}

const THUMB_N = 2;
const _thumbQ = [];          // 기다리는 작업 {img, ac, run}
const _thumbRun = new Set(); // 지금 받는 중인 작업
let _thumbN = 0;
function pumpThumbs() {
  while (_thumbN < THUMB_N && _thumbQ.length) {
    const job = _thumbQ.shift();
    if (!job.img.isConnected) continue;          // 갤러리가 다시 그려져 사라진 칸은 받지 않음
    _thumbN++;
    _thumbRun.add(job);
    Promise.resolve(job.run()).catch(() => {}).finally(() => { _thumbRun.delete(job); _thumbN--; pumpThumbs(); });
  }
}
// 갤러리를 다시 그린 직후: 화면에서 사라진 칸의 대기 작업은 버리고, 받는 중인 요청은 끊는다(동시 2개 자리가 옛 요청에 막히지 않게).
// 다른 갤러리 노드의 칸은 아직 화면에 붙어 있으므로 건드리지 않는다.
function dropStaleThumbs() {
  for (let i = _thumbQ.length - 1; i >= 0; i--) if (!_thumbQ[i].img.isConnected) _thumbQ.splice(i, 1);
  for (const job of _thumbRun) if (!job.img.isConnected) job.ac.abort();
}
function fillThumb(img, type, file, badge) {
  const job = { img, ac: new AbortController() };
  const run = async () => {
    try {
      const r = await fetch(viewURL(type, file, "&thumb=1"), { cache: "no-store", credentials: "same-origin", signal: job.ac.signal });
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
      if (job.ac.signal.aborted) return;
      img.replaceWith(el("div", { style: { width: "100%", aspectRatio: "1", display: "flex", alignItems: "center", justifyContent: "center", background: "var(--comfy-input-bg)", fontSize: "18px" } }, isVideo(file) ? "🎞" : "🖼"));
    }
  };
  job.run = run;
  _thumbQ.push(job);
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
          dropStaleThumbs();
          const entries = (j[src] || []).filter((e) => vals.includes(e.file));
          for (const e of entries) {
            const badge = el("span", { style: { position: "absolute", right: "2px", bottom: "2px", fontSize: "10px", background: "rgba(0,0,0,0.6)", color: "#fff", padding: "0 3px", borderRadius: "2px" } });
            const img = el("img", { alt: "", title: e.file, style: { width: "100%", aspectRatio: "1", objectFit: "cover", background: "var(--comfy-input-bg)", borderRadius: "3px", display: "block" } });
            const cell = el("button", { type: "button", "data-file": e.file, style: { position: "relative", padding: "0", border: "none", background: "transparent", cursor: "pointer" },
              onclick: () => applyFile(e.file) }, img, isVideo(e.file) ? badge : "");
            cell.dataset.file = e.file;
            if (j.allow_delete !== false) {
              const wrap = el("div", { style: { position: "relative" } }, cell,
                confirmDeleteButton({ type: e.type || src, file: e.file }, () => { status.textContent = `삭제: ${e.file}`; },
                  (err) => { status.textContent = "삭제 실패: " + err.message; }));
              wrap.style.position = "relative";
              cell.style.width = "100%";
              grid.append(wrap);
            } else grid.append(cell);
            fillThumb(img, e.type || src, e.file, isVideo(e.file) ? badge : null);
          }
        }
        if (locked) status.textContent = "";
        locked = false;
      } catch (err) {
        if (err.message === "잠김") { locked = true; status.textContent = "잠김 — 보관함 탭에서 비밀번호로 여세요"; }
      }
      update();
    };
    node._lfmeRefilter = refilter;
    LISTENERS.add(refilter);

    input.addEventListener("change", async () => {
      if (!input.files.length) return;
      try {
        const j = await upload([...input.files], "store", status, keyW?.value || "default");
        const ok = (j.ok || []).filter((x) => x.kind === kind || (kind === "video" && x.kind === "image" && /\.(gif|webp)\.lfme$/i.test(x.file || "")));
        const dup = (j.duplicates || []).filter((d) => d.existing.type === "input");
        if (!ok.length && dup.length) {
          if (srcW) srcW.value = "input";
          await refilter();
          applyFile(dup[0].existing.file);
          status.textContent = `이미 있는 파일이에요: ${dup[0].existing.file} (새로 저장 안 함)`;
        } else if (!ok.length) {
          status.textContent = (j.errors && j.errors.length) ? j.errors.map((e) => e.name + " " + e.error).join("; ") : "이 노드가 받는 형식이 아니에요";
        } else {
          // 코어 /upload/image 를 쓰지 않음. /lfme/upload mode=store → input/encrypted/{image,video}/
          if (srcW) srcW.value = "input";
          await refilter();               // 다른 노드·보관함은 서버 알림(lfme.changed)으로 갱신
          applyFile(ok[0].file);
          status.textContent = `암호화해 저장: ${ok[0].file}`;
        }
      } catch (err) {
        status.textContent = "업로드 실패: " + err.message;
      }
      input.value = "";
    });

    const upBtn = button("암호화해 올리기", () => input.click());
    // 콤보에서 고른 파일 삭제(갤러리가 아닌 Load 노드). 한 번 더 눌러 확인.
    const delSel = confirmDeleteButton({ get type() { return srcW?.value || "input"; }, get file() { return fileW?.value || ""; } },
      () => { status.textContent = "삭제했어요"; }, (err) => { status.textContent = "삭제 실패: " + err.message; });
    delSel.textContent = "🗑 고른 파일 삭제"; delSel.style.position = "static";
    const kids = [el("div", { style: { display: "flex", gap: "4px", flexWrap: "wrap" } }, upBtn, delSel), status, input];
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
  const rm = nodeType.prototype.onRemoved;
  nodeType.prototype.onRemoved = function () { if (this._lfmeRefilter) LISTENERS.delete(this._lfmeRefilter); return rm?.apply(this, arguments); };
  // R(노드 정의 새로고침): 코어가 콤보를 object_info 값으로 덮은 뒤 우리 목록(종류·source 별)과 갤러리를 다시 그림
  const rc = nodeType.prototype.refreshComboInNode;
  nodeType.prototype.refreshComboInNode = function () { const x = rc?.apply(this, arguments); this._lfmeRefilter?.(); return x; };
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
    // 목록 갱신은 서버 알림(lfme.changed)이 함. 예전처럼 전체 노드 정의(object_info)를 다시 받지 않음.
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
    try { await upload([...input.files], "store", status); await load(); }
    catch (e) { if (e.message === "잠김") showLogin("잠김"); else status.textContent = "업로드 실패: " + e.message; }
    input.value = "";
  });
  let delArmed = false, delTimer = null;
  const delBtn = button("삭제", async () => {
    const c = chosen();
    if (!c.length) return (status.textContent = "먼저 파일을 고르세요");
    if (!delArmed) {
      delArmed = true; delBtn.textContent = `${c.length}개 삭제 확인`;
      clearTimeout(delTimer); delTimer = setTimeout(() => { delArmed = false; delBtn.textContent = "삭제"; }, 3000);
      return;
    }
    clearTimeout(delTimer); delArmed = false; delBtn.textContent = "삭제";
    try { const j = await deleteFiles(c); sel.clear();
      status.textContent = `삭제 ${j.ok.length}개` + (j.errors.length ? `, 실패 ${j.errors.length}개` : ""); }
    catch (e) { status.textContent = "삭제 실패: " + e.message; }
    await load();
  });
  const dupBtn = button("같은 파일 찾기", async () => {          // W-L4: 도는 동안 버튼 끔(연타로 요청이 쌓이지 않게)
    dupBtn.disabled = true;
    try { await scanDuplicates(lists, status); } finally { dupBtn.disabled = false; }
  });
  const bar = el("div", { style: { display: "flex", flexWrap: "wrap", gap: "4px" } },
    button("↻", () => load()),
    button("암호화 업로드", () => input.click()),
    button("zip 받기", async () => { const c = chosen(); if (!c.length) return (status.textContent = "먼저 파일을 고르세요");
      try { await downloadZip(c, status); } catch (e) { status.textContent = "zip 실패: " + e.message; } }),
    button("목록 내보내기", () => { const c = chosen(); if (!c.length) return (status.textContent = "먼저 파일을 고르세요");
      saveBlob(new Blob([manifestOf(c)], { type: "application/json" }), "lfme-manifest.json"); status.textContent = `목록 ${c.length}개 받음(비상 복호화 CLI --manifest 용)`; }),
    delBtn,
    dupBtn,
    input);
  const lockBtn = button("🔒 잠그기", async () => {
    try { await api.fetchApi("/lfme/logout", { method: "POST", headers: H }); } catch (e) { /* 무시 */ }
    data = null; lists.replaceChildren(); sel.clear(); showLogin("잠겼어요"); authChanged();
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
      if (r.ok) { loginMsg.textContent = ""; showVault(); authChanged(); return; }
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
      const lab = el("label", { style: { position: "relative", display: "flex", flexDirection: "column", gap: "2px", fontSize: "11px", overflow: "hidden" } },
        img, el("span", { style: { display: "flex", gap: "3px", alignItems: "center", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" } }, cb, e.file.split("/").pop().replace(/\.lfme$/, "")),
        el("span", { style: { opacity: 0.6 } }, fmtSize(e.size)));
      if (data?.allow_delete !== false) lab.append(confirmDeleteButton(e, () => { sel.delete(k); status.textContent = `삭제: ${e.file}`; },
        (err) => { status.textContent = "삭제 실패: " + err.message; }));
      grid.append(lab);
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
  async function check() {
    try {
      const r = await api.fetchApi("/lfme/auth", { cache: "no-store" });
      const j = await r.json();
      if (r.ok && j.setup) holder.replaceChildren(setupPanel(j, () => { showVault(); authChanged(); }));
      else if (r.ok && j.locked === false) showVault();
      else showLogin(r.status === 403 ? "이 주소에서는 보관함을 열 수 없어요(LFME_ALLOW_CIDRS/HOSTS)" : "");
    } catch (e) { showLogin("서버에 연결할 수 없어요"); }
  }
  // 탭이 화면에 붙어 있을 때만 알림에 반응(닫힌 탭은 아무 일도 안 함)
  const onChange = () => { if (!root.isConnected) { LISTENERS.delete(onChange); return; } if (holder.firstChild === vaultBox) load(); else if (holder.firstChild === loginBox) check(); };
  if (root._lfmeOnChange) LISTENERS.delete(root._lfmeOnChange);     // 탭을 다시 열어 render 가 또 불려도 하나만
  root._lfmeOnChange = onChange;
  LISTENERS.add(onChange);
  check();
}

// ---------- 첫 실행 설정(install.sh 없이) ----------
// 키를 새로 만들거나 복구 문구로 되살리고, 보관함 비밀번호를 정한다. 복구 문구는 이 화면에 한 번만 보이고
// 확인이 끝나면 DOM·변수에서 지운다. 콘솔·서버 로그에 남기지 않는다.
function setupPanel(st, done) {
  const inputStyle = { width: "100%", boxSizing: "border-box", padding: "4px 6px", background: "var(--comfy-input-bg)",
    color: "var(--input-text, var(--fg-color))", border: "1px solid var(--border-color)", borderRadius: "4px" };
  const pw1 = el("input", { type: "password", autocomplete: "new-password", placeholder: st.configured ? "보관함 비밀번호(이미 있음)" : "새 보관함 비밀번호(12자 이상)", style: inputStyle });
  const pw2 = el("input", { type: "password", autocomplete: "new-password", placeholder: "한 번 더", style: inputStyle });
  const restore = el("textarea", { rows: "3", autocomplete: "off", spellcheck: "false", placeholder: "(선택) 예전 키의 복구 문구 24단어 — 비우면 새 키를 만듭니다", style: inputStyle });
  const code = el("input", { type: "text", autocomplete: "off", spellcheck: "false", placeholder: "설정 코드(ComfyUI 콘솔 또는 키 폴더의 setup-code 파일)", style: inputStyle });
  const msg = el("div", { style: { fontSize: "12px", minHeight: "16px", wordBreak: "break-all" } });
  const box = el("div", { style: { padding: "8px", display: "flex", flexDirection: "column", gap: "8px", color: "var(--fg-color)" } });
  const go = async () => {
    const a = pw1.value, b = pw2.value, ph = restore.value.trim();
    const body = ph && !st.key ? { password: a, phrase: ph } : { password: a };
    if (st.need_code) body.code = code.value.trim();
    if (!st.configured && a !== b) { msg.textContent = "두 비밀번호가 달라요"; return; }
    msg.textContent = "설정 중…";
    try {
      const r = await api.fetchApi("/lfme/setup", { method: "POST", headers: { ...H, "Content-Type": "application/json" },
        body: JSON.stringify(body) });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { msg.textContent = j.error || ("설정 실패 " + r.status); return; }
      pw1.value = pw2.value = restore.value = code.value = "";
      if (j.phrase) box.replaceChildren(phraseCard(j.phrase, j.fingerprint, done));
      else done();
    } catch (e) { msg.textContent = "설정 실패: " + e.message; }
  };
  const kids = [el("div", { style: { fontWeight: "600" } }, "암호화 보관함 — 처음 설정"),
    el("div", { style: { fontSize: "12px", opacity: 0.85 } }, st.key
      ? "키는 이미 있어요. 보관함 비밀번호만 정하면 됩니다."
      : "이 컴퓨터에 LFME 키가 아직 없어요. 키를 만들고(또는 복구 문구로 되살리고) 보관함 비밀번호를 정합니다. 키는 ~/.config/comfyui-lfme 에 이 계정만 읽을 수 있게 저장돼요.")];
  if (st.need_code) kids.push(code);
  kids.push(pw1);
  if (!st.configured) kids.push(pw2);
  if (!st.key) kids.push(restore);
  kids.push(button("설정하기", go), msg);
  box.append(...kids);
  return box;
}

function phraseCard(phrase, fp, done) {
  let words = phrase.split(" ");
  const grid = el("div", { style: { display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: "2px 8px", fontFamily: "monospace", fontSize: "13px", userSelect: "text" } });
  words.forEach((w, i) => grid.append(el("div", {}, `${i + 1}. ${w}`)));
  const box = el("div", { style: { display: "flex", flexDirection: "column", gap: "8px" } });
  const ask = [Math.floor(Math.random() * 12), 12 + Math.floor(Math.random() * 12)];
  const ins = ask.map((i) => el("input", { type: "text", autocomplete: "off", spellcheck: "false", placeholder: `${i + 1}번째 단어`,
    style: { width: "100%", boxSizing: "border-box", padding: "4px 6px", background: "var(--comfy-input-bg)", color: "var(--input-text, var(--fg-color))", border: "1px solid var(--border-color)", borderRadius: "4px" } }));
  const msg = el("div", { style: { fontSize: "12px", minHeight: "16px" } });
  const wipe = () => { grid.replaceChildren(); words = phrase = null; };
  const check = el("div", { style: { display: "none", flexDirection: "column", gap: "6px" } }, ...ins,
    button("확인", () => {
      if (ins.every((x, k) => x.value.trim().toLowerCase() === words[ask[k]])) { ins.forEach((x) => (x.value = "")); wipe(); done(); }
      else msg.textContent = "틀렸어요. 적어 둔 문구를 다시 확인하세요.";
    }), msg);
  const shown = button("적어 두었어요", () => { grid.style.filter = "blur(6px)"; shown.remove(); check.style.display = "flex"; ins[0].focus(); });
  box.append(el("div", { style: { fontWeight: "600" } }, "복구 문구(24단어) — 지금 한 번만 보여 줍니다"),
    el("div", { style: { fontSize: "12px", opacity: 0.85 } }, "종이에 적어 안전한 곳에 두세요. 사진·클라우드·메신저에 저장하지 마세요. 키를 잃으면 이 문구로만 암호 파일을 되살릴 수 있어요."),
    grid, el("div", { style: { fontSize: "11px", opacity: 0.7 } }, `키 지문: ${fp}`), shown, check);
  return box;
}

// D-M1(첫 단계, 경고만): LFME 노드의 복호화 출력(IMAGE/VIDEO)이 코어 PreviewImage/SaveImage/SaveVideo… 로 이어지면
// 평문이 temp/output 에 남고 로그인 없이도 /view 로 받을 수 있다. 실행은 막지 않고 한국어 경고만 보여 준다.
const LFME_DECODE_NODES = new Set(["LFMELoadEncryptedVideo", "LFMELoadEncryptedPhoto", "LFMELoadVideoGallery",
  "LFMELoadImageGallery", "LFMELoadEncryptedBatch"]);
const CORE_PLAIN_OUTPUTS = new Set(["PreviewImage", "SaveImage", "SaveAnimatedWEBP", "SaveAnimatedPNG", "SaveWEBP",
  "SaveVideo", "SaveAudio", "SaveAudioMP3", "SaveAudioOpus", "SaveAudioFLAC"]);

function lfmeCoreOutputLinks(output) {
  const hits = [];
  for (const [id, node] of Object.entries(output || {})) {
    if (!node || !CORE_PLAIN_OUTPUTS.has(node.class_type)) continue;
    for (const v of Object.values(node.inputs || {})) {
      if (!Array.isArray(v) || v.length !== 2) continue;
      const src = output[String(v[0])];
      if (src && typeof src.class_type === "string" && LFME_DECODE_NODES.has(src.class_type)) {
        hits.push({ from: src.class_type, to: node.class_type, id });
      }
    }
  }
  return hits;
}

function lfmeWarnCoreOutputs(hits) {
  const pairs = [...new Set(hits.map((h) => `${h.from} → ${h.to}`))].join(", ");
  const msg = `LFME 로 푼 이미지가 코어 출력 노드(${pairs})로 가고 있어요. 이 경우 평문이 temp/output 폴더에 남고, ` +
    "보관함에 로그인하지 않은 사람도 /view 로 받을 수 있어요. LFME Preview/Save 노드(LFMEPreviewImage·LFMESavePhotoEncrypted 등)를 쓰면 암호화된 채로만 저장돼요.";
  try {
    const t = app.extensionManager?.toast;
    if (t?.add) { t.add({ severity: "warn", summary: "LFME 보안 경고", detail: msg, life: 12000 }); return; }
  } catch (e) { /* 토스트가 없으면 아래로 */ }
  // 토스트가 없으면 화면 오른쪽 위에 직접 띠를 띄움(복구 문구 시험이 console 사용을 금지하므로 console 은 쓰지 않음)
  const bar = el("div", { style: { position: "fixed", top: "12px", right: "12px", zIndex: 10000, maxWidth: "420px",
    padding: "10px 12px", background: "#5a3d00", color: "#fff", borderRadius: "6px", fontSize: "12px", cursor: "pointer" } },
    "LFME 보안 경고 — " + msg);
  bar.addEventListener("click", () => bar.remove());
  document.body.append(bar);
  setTimeout(() => bar.remove(), 12000);
}

function hookQueueWarning() {
  const orig = app.queuePrompt;
  if (typeof orig !== "function" || orig.__lfmeWarn) return;
  const wrapped = async function (...args) {
    try {
      const g = await app.graphToPrompt();
      const hits = lfmeCoreOutputLinks(g && g.output);
      if (hits.length) lfmeWarnCoreOutputs(hits);
    } catch (e) { /* 경고 실패가 실행을 막지 않게 */ }
    return orig.apply(this, args);
  };
  wrapped.__lfmeWarn = true;
  app.queuePrompt = wrapped;
}

app.registerExtension({
  name: "lfme.vault",
  async setup() {
    const em = app.extensionManager;
    hookQueueWarning();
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

export { lfmeCoreOutputLinks };
