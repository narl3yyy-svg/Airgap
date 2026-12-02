/* Airgap Chat UI: Shared state, DOM and formatting helpers, dialogs. (Split from app.js; see main.js for the load order.) */

export const $ = (sel) => document.querySelector(sel);
export const $$ = (sel) => document.querySelectorAll(sel);

/** Long-press (touch or mouse) and right-click call ``fn``; the tap that ends
 *  a long-press does nothing else (it doesn't also open the chat). */
export function onLongPress(el, fn) {
  let timer = null;
  let start = null;
  let fired = false;
  const cancel = () => { clearTimeout(timer); timer = null; };
  el.addEventListener("pointerdown", (ev) => {
    if (ev.button > 0) return;
    fired = false;
    start = { x: ev.clientX, y: ev.clientY };
    cancel();
    timer = setTimeout(() => {
      timer = null;
      fired = true;
      navigator.vibrate?.(12);
      fn(ev);
    }, 450);
  });
  el.addEventListener("pointermove", (ev) => {
    if (timer && start && Math.hypot(ev.clientX - start.x, ev.clientY - start.y) > 10) cancel();
  });
  ["pointerup", "pointercancel", "pointerleave"].forEach((type) => el.addEventListener(type, cancel));
  el.addEventListener("contextmenu", (ev) => {
    ev.preventDefault();
    if (fired) return;
    cancel();
    fn(ev);
  });
  el.addEventListener("click", (ev) => {
    if (!fired) return;
    fired = false;
    ev.preventDefault();
    ev.stopImmediatePropagation();
  }, true);
}
export const state = {
  selectedPeer: null,
  selectedName: null,
  myHashes: {},
  myName: "You",
  peers: [],
  trusted: [],
  groups: [],
  selectedGroup: null,
  peerTab: "discovered",
  links: {},
  linkMetrics: {},
  folderTarget: null,
  ws: null,
  search: "",
  settings: {},
  interfaces: [],
  transfers: {},
  messageCache: [],
  settingsFormDirty: false,
  interfacesLoaded: false,
  timezones: [],
  contactMenuTarget: null,
  connectPending: new Map(),
  unread: {},
  transferCooldownUntil: {},
  mediaZoom: 1,
  mediaPan: { x: 0, y: 0 },
  mediaDragging: false,
  mediaDragStart: null,
  transferPatchTimer: null,
  pendingTransferPatches: new Map(),
  transferReloads: new Set(),
  dropTargetHash: null,
  folderSendTarget: null,
  wsConnected: false,
  wsReconnectTimer: null,
  timers: [],
  pageUnloading: false,
  loadingPeers: false,
  androidView: "sidebar",

};

export const UNREAD_STORAGE_KEY = "airgap-unread-v1";
export const TRANSFER_COOLDOWN_MS = 45000;

export const COLORS = [
  "#5b8def", "#3ecf8e", "#f5a623", "#f07178",
  "#c678dd", "#56b6c2", "#e5c07b", "#61afef",
];

export const ICON_COPY = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`;
export const ICON_SAVE = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 3v12M7 10l5 5 5-5M5 21h14"/></svg>`;
/* Copy text: the Android app's own clipboard (the WebView often refuses
   the web one), else the web clipboard, else the old copy command. */
export async function writeClipboard(text) {
  const b = window.AirgapAndroid;
  if (typeof b?.copyText === "function") {
    try { if (b.copyText(String(text))) return; } catch (_) { /* below */ }
  }
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch (_) { /* below */ }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  Object.assign(area.style, { position: "fixed", top: "-1000px", opacity: "0" });
  document.body.appendChild(area);
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  if (!ok) throw new Error("copy refused");
}

export const ICON_SELECT = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></svg>`;
export const ICON_INFO = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/></svg>`;
export const ICON_TRASH = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/></svg>`;
export const ACTIVE_TRANSFER_STATES = new Set(["transferring", "accepted", "offered", "paused"]);
export const TERMINAL_TRANSFER_STATES = new Set(["complete", "failed", "cancelled", "rejected"]);

export function mediaMsgType(msg) {
  const t = msg?.msg_type;
  if (t === "image" || t === "video") return t;
  if (t === "text" || t === "group_text") return "text";  // "see photo.png" is still text
  const name = String(msg?.metadata?.filename || msg?.text || "").toLowerCase();
  if (/\.(png|jpe?g|gif|webp|bmp|svg)$/.test(name)) return "image";
  if (/\.(mp4|webm|mov|mkv|avi|m4v|ogv)$/.test(name)) return "video";
  return t || "file";
}

/** Merge live WS transfer state with persisted message metadata (prefer terminal). */
export function mergeTransferMeta(tid, meta = {}) {
  const live = tid ? state.transfers[tid] : null;
  const metaState = meta.state;
  const liveState = live?.state;
  let mergedState = liveState || metaState || "transferring";
  if (TERMINAL_TRANSFER_STATES.has(metaState)) mergedState = metaState;
  else if (TERMINAL_TRANSFER_STATES.has(liveState)) mergedState = liveState;
  return {
    ...meta,
    ...(live || {}),
    transfer_id: tid || meta.transfer_id,
    state: mergedState,
    offset: live?.offset ?? meta.offset ?? 0,
    size: live?.size ?? meta.size ?? 0,
    speed_bps: live?.speed_bps ?? meta.speed_bps,
    speed_mbps: live?.speed_mbps ?? meta.speed_mbps,
    eta_s: live ? live.eta_s : meta.eta_s,
    filename: live?.filename || meta.filename,
    ask: live?.metadata ? !!live.metadata.ask : !!meta.ask,
    waiting: live?.metadata ? !!live.metadata.waiting : !!meta.waiting,
    unpacked_to: live?.metadata?.unpacked_to || meta.unpacked_to || "",
    is_folder_lode: !!(live?.metadata?.is_folder_lode || meta.is_folder_lode),
  };
}

export function syncTransferStateFromMessage(m) {
  const tid = m?.metadata?.transfer_id;
  if (!tid) return;
  const meta = m.metadata || {};
  const prev = state.transfers[tid] || {};
  const metaState = meta.state;
  const prevState = prev.state;
  const mergedState = prevState || metaState;
  let bestState = mergedState;
  if (TERMINAL_TRANSFER_STATES.has(metaState)) bestState = metaState;
  else if (TERMINAL_TRANSFER_STATES.has(prevState)) bestState = prevState;
  state.transfers[tid] = {
    ...prev,
    ...meta,
    id: tid,
    state: bestState || "transferring",
  };
}

export function hashColor(str) {
  let h = 0;
  for (let i = 0; i < str.length; i++) h = str.charCodeAt(i) + ((h << 5) - h);
  return COLORS[Math.abs(h) % COLORS.length];
}

export function initials(name) {
  return (name || "?")
    .split(/[\s._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join("") || "?";
}

export function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function debounce(fn, ms = 250) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

/* ── Modal helpers (reduces ~80 lines of repetitive open/close code) ── */
export function openModal(modalEl) {
  if (!modalEl) return;
  modalEl.classList.add("open");
  modalEl.setAttribute("aria-hidden", "false");
}

export function closeModal(modalEl) {
  if (!modalEl) return;
  modalEl.classList.remove("open");
  modalEl.setAttribute("aria-hidden", "true");
}

// ── In-app dialogs (themed; instead of the browser's confirm / prompt) ──
export let askResolve = null;
export let askInputMode = false;

export function finishAsk(value) {
  const modal = $("#ask-modal");
  closeModal(modal);
  const resolve = askResolve;
  askResolve = null;
  if (resolve) resolve(value);
}

// ask("Question?\n\nDetails.") -> Promise<boolean>
// ask("Rename contact:", { input: "old" }) -> Promise<string | null>
export function ask(message, { ok = "OK", cancel = "Cancel", danger = false, input = null } = {}) {
  const modal = $("#ask-modal");
  if (!modal) {
    return Promise.resolve(input === null ? window.confirm(message) : window.prompt(message, input));
  }
  if (askResolve) finishAsk(askInputMode ? null : false);  // (one dialog at a time)
  askInputMode = input !== null;
  const text = $("#ask-text");
  text.textContent = "";
  String(message).split(/\n\n+/).forEach((part, i) => {
    const el = document.createElement(i === 0 ? "p" : "small");
    el.className = i === 0 ? "ask-title" : "ask-detail";
    el.textContent = part;
    text.appendChild(el);
  });
  const field = $("#ask-input");
  field.classList.toggle("hidden", !askInputMode);
  field.value = askInputMode ? String(input) : "";
  const okBtn = $("#ask-ok");
  okBtn.textContent = ok;
  okBtn.classList.toggle("danger-btn", danger);
  $("#ask-cancel").textContent = cancel;
  openModal(modal);
  setTimeout(() => (askInputMode ? field : okBtn).focus(), 0);
  if (askInputMode) field.select();
  return new Promise((resolve) => { askResolve = resolve; });
}

export function setupAsk() {
  const modal = $("#ask-modal");
  if (!modal) return;
  const answer = () => finishAsk(askInputMode ? $("#ask-input").value : true);
  const decline = () => finishAsk(askInputMode ? null : false);
  $("#ask-ok")?.addEventListener("click", answer);
  $("#ask-cancel")?.addEventListener("click", decline);
  modal.addEventListener("click", (e) => { if (e.target === modal) decline(); });
  modal.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); decline(); }
    else if (e.key === "Enter" && (askInputMode || e.target === $("#ask-ok"))) { e.preventDefault(); answer(); }
  });
}

export function setupModalClose(modalEl, extraCleanup) {
  if (!modalEl) return;
  modalEl.addEventListener("click", (e) => {
    if (e.target === modalEl) {
      closeModal(modalEl);
      extraCleanup?.();
    }
  });
}
