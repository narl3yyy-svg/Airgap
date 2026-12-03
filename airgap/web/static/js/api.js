/* Airgap Chat UI: API helpers, notifications, unread counts, transfer progress lines. (Split from app.js; see main.js for the load order.) */
import { $, TRANSFER_COOLDOWN_MS, UNREAD_STORAGE_KEY, escapeHtml, hashColor, initials, state } from "./core.js";
import { connectWs } from "./ws.js";
import { androidBridge } from "./groups.js";
import { renderContacts, renderStatus } from "./render.js";

/* ── API helpers (reduces repetitive error toast + return blocks) ── */
export async function postOrToast(url, body, errorFallback = "Operation failed") {
  const { ok, data } = await apiPost(url, body);
  if (!ok) {
    toast(data?.error || errorFallback, "error");
    return null;
  }
  return data;
}

export async function patchOrToast(url, body, errorFallback = "Operation failed") {
  const { ok, data } = await apiPatch(url, body);
  if (!ok) {
    toast(data?.error || errorFallback, "error");
    return null;
  }
  return data;
}

export const JSON_HEADERS = { "Content-Type": "application/json" };

export async function safeFetch(url, options = {}, { silent = false, fallback = null } = {}) {
  try {
    const res = await fetch(url, options);
    let data = fallback;
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) {
      data = await res.json().catch(() => fallback);
    } else if (res.ok) {
      data = await res.text().catch(() => fallback);
    }
    return { ok: res.ok, status: res.status, data, response: res };
  } catch (err) {
    if (!silent) {
      console.warn("safeFetch failed:", url, err);
    }
    return { ok: false, status: 0, data: fallback, error: err };
  }
}

export async function apiGet(url, { silent = true, fallback = null } = {}) {
  return safeFetch(url, {}, { silent, fallback });
}

export async function apiPost(url, body, { silent = false, fallback = {} } = {}) {
  return safeFetch(
    url,
    { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(body) },
    { silent, fallback }
  );
}

export async function apiPatch(url, body, { silent = false, fallback = {} } = {}) {
  return safeFetch(
    url,
    { method: "PATCH", headers: JSON_HEADERS, body: JSON.stringify(body) },
    { silent, fallback }
  );
}

export async function apiDelete(url, { silent = false, fallback = {} } = {}) {
  return safeFetch(url, { method: "DELETE" }, { silent, fallback });
}

export async function fetchStatus() {
  const { ok, data } = await apiGet("/api/status", { fallback: {} });
  if (ok && data) renderStatus(data);
  return data;
}

export function setInputValue(id, value) {
  const el = document.getElementById(id);
  if (el) el.value = value ?? "";
}

export function setCheckbox(id, checked) {
  const el = document.getElementById(id);
  if (el) el.checked = !!checked;
}

export function setSelectValue(id, value) {
  const el = document.getElementById(id);
  if (el) el.value = value ?? "";
}

export function statusDotEl() {
  return document.querySelector("#chat-peer-status .status-dot");
}

export function setStatusDot(className) {
  const dot = statusDotEl();
  if (dot) dot.className = className;
}

export function formatTime(ts) {
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function formatDate(ts) {
  const d = new Date(ts * 1000);
  const today = new Date();
  if (d.toDateString() === today.toDateString()) return "Today";
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (d.toDateString() === yesterday.toDateString()) return "Yesterday";
  return d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
}

export function loadUnreadState() {
  try {
    const raw = localStorage.getItem(UNREAD_STORAGE_KEY);
    if (raw) state.unread = JSON.parse(raw) || {};
  } catch (_) {
    state.unread = {};
  }
  showUnreadInTitle();
}

export function saveUnreadState() {
  try {
    localStorage.setItem(UNREAD_STORAGE_KEY, JSON.stringify(state.unread));
  } catch (_) { /* ignore */ }
  showUnreadInTitle();
}

/** "(3) Airgap Chat": the tab, and the desktop app's dock / taskbar badge. */
export function showUnreadInTitle() {
  const total = Object.values(state.unread || {}).reduce((n, c) => n + (Number(c) || 0), 0);
  document.title = total ? `(${total > 99 ? "99+" : total}) Airgap Chat` : "Airgap Chat";
}

export function unreadCount(hashId) {
  return state.unread[hashId] || 0;
}

export function bumpUnread(hashId) {
  if (!hashId) return;
  state.unread[hashId] = (state.unread[hashId] || 0) + 1;
  saveUnreadState();
  renderContacts();
}

export function clearUnread(hashId) {
  if (!hashId || !state.unread[hashId]) return;
  delete state.unread[hashId];
  saveUnreadState();
  renderContacts();
}

export function pruneTransferCooldowns() {
  const now = Date.now();
  Object.keys(state.transferCooldownUntil).forEach((id) => {
    if (state.transferCooldownUntil[id] <= now) {
      delete state.transferCooldownUntil[id];
    }
  });
}

export function inTransferCooldown(hashId) {
  pruneTransferCooldowns();
  const until = state.transferCooldownUntil[hashId];
  return until && Date.now() < until;
}

export function markTransferCooldown(...hashIds) {
  const until = Date.now() + TRANSFER_COOLDOWN_MS;
  hashIds.filter(Boolean).forEach((id) => {
    state.transferCooldownUntil[id] = until;
  });
}

export function toast(msg, type = "info") {
  const container = $("#toasts");
  if (!container) return;
  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  el.textContent = msg;
  el.setAttribute("role", type === "error" ? "alert" : "status");
  container.appendChild(el);
  setTimeout(() => el.remove(), type === "error" ? 5200 : 3600);
}

/** The desktop app (Electron): native notifications through its preload. */
function desktopNotifier() {
  const d = window.airgapDesktop;
  return typeof d?.notify === "function" ? d : null;
}

/** Airgap isn't in front of you: its page is hidden, or (desktop app) its
 * window is behind other windows, minimized or in the tray. */
export function outOfSight() {
  if (document.hidden) return true;
  const desktop = desktopNotifier();
  if (!desktop) return false;
  try {
    return typeof desktop.windowInFront === "function" ? !desktop.windowInFront() : !document.hasFocus();
  } catch (_) {
    return !document.hasFocus();
  }
}

// inApp: false for messages (no pop-up over the app: the unread count on
// the contact shows them; the phone/system notification still comes when
// the app isn't on screen).
export function notifyUser(title, body, { tag, silent = false, inApp = true } = {}) {
  if (!silent && inApp) toast(body, "info");
  const hidden = document.hidden;
  const androidBridge = window.AirgapAndroid;
  const androidBg = typeof androidBridge?.isInBackground === "function"
    && androidBridge.isInBackground();
  if (androidBridge?.showNotification && (hidden || androidBg)) {
    try {
      androidBridge.showNotification(title || "Airgap", body || "", tag || "");
    } catch (_) { /* ignore */ }
  }
  if (silent) return;
  // Desktop app (Windows, macOS, Linux): the system's own notification,
  // also while the window is open behind others; clicking it opens Airgap.
  const desktop = desktopNotifier();
  if (desktop) {
    if (outOfSight()) {
      try {
        desktop.notify(String(title || "Airgap"), String(body || ""), String(tag || ""));
      } catch (_) { /* ignore */ }
    }
    return;
  }
  if (!hidden) return;
  if (!("Notification" in window)) return;
  const show = () => {
    try {
      new Notification(title || "Airgap", { body, tag });
    } catch (_) { /* ignore */ }
  };
  if (Notification.permission === "granted") {
    show();
  } else if (Notification.permission !== "denied") {
    Notification.requestPermission().then((p) => {
      if (p === "granted") show();
    });
  }
}

export function logActivity(msg) {
  const log = $("#activity-log");
  if (!log) return;
  const entry = document.createElement("div");
  entry.className = "entry";
  entry.textContent = `${new Date().toLocaleTimeString()} ${msg}`;
  log.prepend(entry);
  while (log.children.length > 40) log.lastChild.remove();
}

/** A contact's (or your own: "me") profile picture fingerprint, "" if none. */
export function avatarSha(hashId) {
  if (hashId === "me" || (hashId && Object.values(state.myHashes || {}).includes(hashId))) {
    return state.myAvatar || "";
  }
  return (state.trusted || []).find((p) => p.hash_id === hashId)?.avatar || "";
}

export function avatarUrl(hashId) {
  const mine = hashId === "me" || Object.values(state.myHashes || {}).includes(hashId);
  const sha = avatarSha(hashId);
  return sha ? `/api/avatars/${mine ? "me" : encodeURIComponent(hashId)}?v=${sha.slice(0, 16)}` : "";
}

/** The inside of an avatar circle: their picture, or their initials. */
export function avatarInner(name, hashId) {
  const url = avatarUrl(hashId);
  return url ? `<img class="avatar-img" src="${url}" alt="" loading="lazy" />` : escapeHtml(initials(name));
}

export function setAvatar(el, name, hashId) {
  if (!el) return;
  el.innerHTML = avatarInner(name, hashId);
  el.classList.toggle("has-pic", !!avatarUrl(hashId));
  const color = hashColor(hashId || name);
  el.style.background = `${color}22`;
  el.style.color = color;
  el.style.borderColor = `${color}44`;
}

export function normalizeHash(hashId) {
  return (hashId || "").toLowerCase();
}

export function isOutgoing(senderHash) {
  const sender = normalizeHash(senderHash);
  return Object.values(state.myHashes).some((h) => normalizeHash(h) === sender);
}

/** True when message belongs to the currently open peer conversation. */
export function messageForSelectedPeer(m) {
  if (!state.selectedPeer || !m) return false;
  const gid = m.metadata?.group_id;
  if (m.metadata?.group_copy) return false;  // (a group file shows once)
  if (state.selectedGroup) return gid === state.selectedGroup;
  if (gid) return false;  // group messages never show in a one-to-one chat
  const peer = normalizeHash(state.selectedPeer);
  const sender = normalizeHash(m.sender_hash);
  const recipient = normalizeHash(m.recipient_hash);
  const mine = Object.values(state.myHashes).map(normalizeHash);
  const peerInvolved = sender === peer || recipient === peer;
  const meInvolved = mine.some((h) => h === sender || h === recipient);
  return peerInvolved && meInvolved;
}

export function peerByHash(hashId) {
  return state.trusted.find((p) => p.hash_id === hashId)
    || state.peers.find((p) => p.hash_id === hashId);
}

export function peerTransport(hashId) {
  return peerByHash(hashId)?.transport || "tcp";
}

export function transportBadge(transport) {
  const t = (transport || "tcp").toLowerCase();
  const label = t === "serial" ? "SERIAL" : "TCP";
  return `<span class="transport-badge ${t}">${label}</span>`;
}

export function isPeerLinked(hashId) {
  if (state.links[hashId]) return true;
  const link = (state._lastLinks || []).find((l) => l.hash_id === hashId);
  return !!(link && link.handshake_complete);
}

export function activeLinkForPeer(hashId) {
  return (state._lastLinks || []).find(
    (l) => l.hash_id === hashId && l.handshake_complete
  );
}

export function activeLinkTransport(hashId) {
  const link = activeLinkForPeer(hashId);
  if (link?.transport) return link.transport;
  return peerTransport(hashId);
}

export function syncLinksFromStatus(links) {
  state._lastLinks = links || [];
  (links || []).forEach((l) => {
    state.links[l.hash_id] = l.handshake_complete;
    if (l.rtt_ms != null) {
      state.linkMetrics[l.hash_id] = {
        rtt_ms: l.rtt_ms,
        link_quality_pct: l.link_quality_pct,
      };
    }
  });
}

export function formatBytes(n) {
  if (!n) return "0 B";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

/** A transfer's speed: "820 B/s", "4.6 KB/s", "38 KB/s", "2.4 MB/s". */
export function formatSpeed(bps) {
  if (!(bps > 0)) return "";
  if (bps < 1024) return `${Math.round(bps)} B/s`;
  if (bps < 1024 * 1024) return `${(bps / 1024).toFixed(bps < 10 * 1024 ? 1 : 0)} KB/s`;
  return `${(bps / (1024 * 1024)).toFixed(1)} MB/s`;
}

/** Time left: "40 s left", "12 min left", "3 h 5 min left", "4 days left". */
export function formatEta(seconds) {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) {
    return "";
  }
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} s left`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min left`;
  const hours = Math.floor(seconds / 3600);
  if (hours >= 48) return `${Math.round(hours / 24)} days left`;
  const minutes = Math.round((seconds % 3600) / 60);
  return minutes ? `${hours} h ${minutes} min left` : `${hours} h left`;
}

/** The line under a file bubble: how much, how fast, how long. */
export function transferProgressLine(data) {
  const size = data.size || 0;
  const offset = data.offset || 0;
  const stateLabel = data.state || "transferring";
  if (stateLabel === "cancelled") return "Transfer cancelled";
  if (stateLabel === "failed" && data.reason === "not_verified") {
    return "Not accepted: they haven't verified you yet. Verify each other to send files";
  }
  if (stateLabel === "failed" && data.reason === "no_space") {
    return "Not accepted: their device is out of space";
  }
  if (stateLabel === "failed") return "Transfer failed";
  if (stateLabel === "complete" && data.unpacked_to) {
    return `${formatBytes(size)} · unpacked to ${data.unpacked_to}`;
  }
  if (stateLabel === "complete") return `${formatBytes(size)} · complete`;
  if (data.ask) return `${formatBytes(size)} · tap Download to receive`;
  if (data.waiting) return `${formatBytes(size)} · waiting for them to tap Download`;
  const amounts = `${formatBytes(offset)} / ${formatBytes(size)}`;
  if (stateLabel === "paused") return `${amounts} · waiting for connection`;
  const pct = size ? Math.min(100, (offset / size) * 100) : 0;
  const parts = [amounts, `${pct > 0 && pct < 1 ? pct.toFixed(1) : Math.round(pct)}%`];
  const bps = data.speed_bps ?? (data.speed_mbps ? data.speed_mbps * 1024 * 1024 : 0);
  if (bps > 0) {
    parts.push(formatSpeed(bps));
    const eta = formatEta(data.eta_s ?? (size > offset ? (size - offset) / bps : null));
    if (eta) parts.push(eta);
  } else if (stateLabel === "transferring") {
    parts.push(offset ? "waiting…" : "starting…");
  }
  return parts.join(" · ");
}

/* ── WebSocket ── */
export function scheduleWsReconnect() {
  if (state.pageUnloading || state.wsReconnectTimer) return;
  state.wsReconnectTimer = setTimeout(() => {
    state.wsReconnectTimer = null;
    if (!state.pageUnloading) connectWs();
  }, 3000);
}
