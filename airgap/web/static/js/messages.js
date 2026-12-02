/* Airgap Chat UI: Long-press a message: copy, save, select, info, delete. (Split from app.js; see main.js for the load order.) */
import { $, $$, ICON_COPY, ICON_INFO, ICON_SAVE, ICON_SELECT, ICON_TRASH, TERMINAL_TRANSFER_STATES, ask, closeModal, escapeHtml, mediaMsgType, mergeTransferMeta, openModal, setupAsk, setupModalClose, state } from "./core.js";
import { apiPost, formatBytes, isOutgoing, toast, transferProgressLine } from "./api.js";
import { memberName } from "./groups.js";
import { setupPasteToSend } from "./transfers.js";
import { albumSaveable, copyMessageText, ensureTransferDownloadLink } from "./render.js";
import { renderMessages, saveAllTransfers, saveTransferFile, setupChatSearch } from "./chat.js";
import { blurComposer } from "./ui.js";

/* ── Long-press a message (like Signal): Copy, Save, Select, Info, Delete ── */
export const LONG_PRESS_MS = 450;

export function messageById(id) {
  return state.messageCache.find((m) => m.id === id);
}

export function isFileMessage(m) {
  return ["file", "image", "video"].includes(mediaMsgType(m));
}

export function closeMessageSheet() {
  const sheet = $("#msg-sheet");
  if (!sheet || sheet.classList.contains("hidden")) return;
  sheet.classList.add("hidden");
  sheet.setAttribute("aria-hidden", "true");
  sheet.querySelector(".msg-sheet-lift")?.remove();
}

export function openMessageSheet(id, anchor, { fromMedia = false } = {}) {
  const m = messageById(id);
  if (!m) return;
  blurComposer();
  window.getSelection?.()?.removeAllRanges();  // (no phone highlight: the menu's Copy instead)
  const file = isFileMessage(m);
  const live = file ? mergeTransferMeta(m.metadata?.transfer_id || "", m.metadata || {}) : null;
  const items = [
    !file && { action: "copy", label: "Copy", icon: ICON_COPY },
    file && live?.state === "complete" && mediaMsgType(m) === "image"
      && { action: "copy-image", label: "Copy", icon: ICON_COPY },
    file && live?.state === "complete" && { action: "save", label: "Save", icon: ICON_SAVE },
    file && albumSaveable(id).length > 1
      && { action: "save-all", label: `Save all (${albumSaveable(id).length})`, icon: ICON_SAVE },
    !fromMedia && { action: "select", label: "Select", icon: ICON_SELECT },
    { action: "info", label: "Info", icon: ICON_INFO },
    { action: "delete", label: "Delete", icon: ICON_TRASH, danger: true },
  ].filter(Boolean);
  const menu = $("#msg-sheet-menu");
  const sheet = $("#msg-sheet");
  if (!menu || !sheet) return;
  menu.innerHTML = items.map((it) => `<button type="button" class="msg-sheet-item${it.danger ? " danger" : ""}" role="menuitem" data-sheet-action="${it.action}">${it.icon}<span>${it.label}</span></button>`).join("");
  menu.dataset.msgId = id;
  // The message stays bright above the dimmed chat (a copy where it is).
  const rect = anchor.getBoundingClientRect();
  sheet.querySelector(".msg-sheet-lift")?.remove();
  const lift = anchor.cloneNode(true);
  lift.classList.add("msg-sheet-lift");
  lift.removeAttribute("data-msg-id");
  lift.querySelectorAll("[id]").forEach((n) => n.removeAttribute("id"));
  Object.assign(lift.style, {
    top: `${rect.top}px`, left: `${rect.left}px`, width: `${rect.width}px`, height: `${rect.height}px`,
  });
  sheet.insertBefore(lift, menu);
  sheet.classList.toggle("over-media", fromMedia);
  sheet.classList.remove("hidden");
  sheet.setAttribute("aria-hidden", "false");
  // Next to the message, like Signal: below it if there's room, else above.
  const box = menu.getBoundingClientRect();
  const margin = 12;
  let top = rect.bottom + 8;
  if (top + box.height > window.innerHeight - margin) top = rect.top - box.height - 8;
  top = Math.max(margin, Math.min(top, window.innerHeight - box.height - margin));
  const out = anchor.closest(".bubble-row")?.classList.contains("out");
  let left = out ? rect.right - box.width : rect.left;
  left = Math.max(margin, Math.min(left, window.innerWidth - box.width - margin));
  menu.style.top = `${top}px`;
  menu.style.left = `${left}px`;
  menu.querySelector("button")?.focus({ preventScroll: true });
}

export async function runMessageAction(action, id) {
  closeMessageSheet();
  const m = messageById(id);
  if (!m) return;
  if (action === "copy") {
    copyMessageText(m.text || "");
  } else if (action === "copy-image") {
    copyImage(m.metadata?.transfer_id || "");
  } else if (action === "save") {
    const tid = m.metadata?.transfer_id || "";
    const url = `/api/transfers/${encodeURIComponent(tid)}/file?download=1`;
    saveTransferFile(tid, url, m.metadata?.filename || m.text || "file");
  } else if (action === "save-all") {
    saveAllTransfers(albumSaveable(id));
  } else if (action === "select") {
    startSelecting(id);
  } else if (action === "info") {
    showMessageInfo(m);
  } else if (action === "delete") {
    await deleteMessages([id]);
  }
}

/** Copy a received or sent picture to the clipboard (to paste into another
 *  app). Android: the app shares a private copy through the clipboard. */
export async function copyImage(tid) {
  if (!tid) return;
  const bridge = window.AirgapAndroid;
  if (typeof bridge?.copyTransferImage === "function") {
    const ok = bridge.copyTransferImage(tid);
    toast(ok ? "Picture copied" : "Could not copy the picture", ok ? undefined : "error");
    return;
  }
  try {
    const res = await fetch(`/api/transfers/${encodeURIComponent(tid)}/file?v=complete`);
    if (!res.ok) throw new Error(String(res.status));
    let blob = await res.blob();
    if (blob.type !== "image/png") {
      // The clipboard takes PNG everywhere: redraw other formats.
      const bitmap = await createImageBitmap(blob);
      const canvas = document.createElement("canvas");
      canvas.width = bitmap.width;
      canvas.height = bitmap.height;
      canvas.getContext("2d").drawImage(bitmap, 0, 0);
      bitmap.close?.();
      blob = await new Promise((resolve, reject) => canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("png"))), "image/png"));
    }
    await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
    toast("Picture copied");
  } catch (_) {
    toast("Could not copy the picture", "error");
  }
}

export async function deleteMessages(ids) {
  if (!ids.length) return;
  const files = ids.some((id) => { const m = messageById(id); return m && isFileMessage(m); });
  const what = ids.length === 1 ? "this message" : `${ids.length} messages`;
  if (!(await ask(`Delete ${what} from this device?${files ? " Files received with them are deleted too." : ""}\n\nYour contact keeps their copy.`, { ok: "Delete", danger: true }))) return;
  const chat = state.selectedGroup ? { group: state.selectedGroup } : { peer: state.selectedPeer };
  const { ok, data } = await apiPost("/api/messages/delete", { ids, ...chat });
  if (!ok) {
    toast(data?.error || "Could not delete", "error");
    return;
  }
  const gone = new Set(ids);
  stopSelecting(false);
  state.messageCache = state.messageCache.filter((m) => !gone.has(m.id));
  renderMessages(state.messageCache, { preserveScroll: true });
  document.dispatchEvent(new CustomEvent("airgap:messages-deleted"));
  toast(ids.length === 1 ? "Message deleted" : `${data?.deleted ?? ids.length} messages deleted`);
}

export function showMessageInfo(m) {
  const out = isOutgoing(m.sender_hash);
  const meta = m.metadata || {};
  const live = isFileMessage(m) ? mergeTransferMeta(meta.transfer_id || "", meta) : null;
  const who = out ? "You" : (meta.group_id ? memberName(meta.group_id, m.sender_hash) : (state.selectedName || m.sender_hash.slice(0, 8)));
  const rows = [
    [out ? "Sent" : "Received", new Date(m.timestamp * 1000).toLocaleString()],
    ["From", who],
    out && ["Status", { delivered: "Delivered", sent: "Sent, not confirmed yet", pending: "Waiting to send", failed: "Not sent", not_trusted: "They haven't accepted you yet" }[m.status] || m.status],
    ["Connection", ({ tcp: "Wi-Fi / internet", serial: "Serial radio", udp: "Direct" }[m.transport] || m.transport || "—")],
    live && ["File", `${live.filename || m.text} · ${formatBytes(live.size || 0)}`],
    live && ["Transfer", transferProgressLine(live)],
    ["Encryption", "End-to-end (quantum-safe)"],
  ].filter(Boolean);
  const body = $("#msg-info-body");
  if (body) body.innerHTML = rows.map(([k, v]) => `<dt>${escapeHtml(k)}</dt><dd>${escapeHtml(String(v))}</dd>`).join("");
  openModal($("#msg-info-modal"));
}

/* Select several messages: tap to add or remove, then Copy or Delete. */
export function startSelecting(id) {
  state.selected = new Set(id ? [id] : []);
  $("#chat-active")?.classList.add("selecting");
  refreshSelection();
}

export function stopSelecting(render = true) {
  if (!state.selected) return;
  state.selected = null;
  $("#chat-active")?.classList.remove("selecting");
  if (render) refreshSelection();
}

export function toggleSelected(id) {
  if (!state.selected) return;
  if (state.selected.has(id)) state.selected.delete(id);
  else state.selected.add(id);
  refreshSelection();
}

export function refreshSelection() {
  const picked = state.selected || new Set();
  $$("#messages [data-msg-id]").forEach((el) => {
    el.classList.toggle("selected", picked.has(el.dataset.msgId));
  });
  const count = $("#select-count");
  if (count) count.textContent = `${picked.size} selected`;
  const copy = $("#select-copy");
  if (copy) copy.disabled = ![...picked].some((id) => { const m = messageById(id); return m && !isFileMessage(m); });
  const del = $("#select-delete");
  if (del) del.disabled = !picked.size;
}

export function copySelected() {
  const texts = state.messageCache
    .filter((m) => state.selected?.has(m.id) && !isFileMessage(m))
    .map((m) => m.text);
  if (texts.length) copyMessageText(texts.join("\n"));
  stopSelecting();
}

export function isNearBottom(el, threshold = 80) {
  return el.scrollHeight - el.scrollTop - el.clientHeight < threshold;
}

export function scrollMessagesToBottom() {
  const el = $("#messages");
  state.stickBottom = true;
  if (el) el.scrollTop = el.scrollHeight;
}

// Keep the chat pinned to the newest message unless the user scrolled up.
// Being back at the bottom pins it again, however you got there; only the
// user's own scrolling (finger and the fling after it, wheel, keys) unpins
// it. A scroll the layout causes (keyboard opening, a bubble growing, an
// image loading, the app resuming) is put right instead.
export let repinMessages = () => {};
export const messageRowSizes = window.ResizeObserver ? new ResizeObserver(() => repinMessages()) : null;

export function messageForTransfer(transferId) {
  return state.messageCache.find((m) => m.metadata?.transfer_id === transferId);
}

export function syncTransferMessage(data) {
  if (!data?.id) return;
  state.transfers[data.id] = { ...state.transfers[data.id], ...data };
  const idx = state.messageCache.findIndex((m) => m.metadata?.transfer_id === data.id);
  if (idx < 0) return;
  const meta = state.messageCache[idx].metadata || {};
  const metaState = meta.state;
  const dataState = data.state;
  const mergedState = dataState ?? metaState;
  const bestState = (TERMINAL_TRANSFER_STATES.has(metaState) && !TERMINAL_TRANSFER_STATES.has(dataState))
    ? metaState
    : mergedState;
  state.messageCache[idx].metadata = {
    ...meta,
    transfer_id: data.id,
    state: bestState,
    offset: data.offset ?? meta.offset,
    size: data.size ?? meta.size,
    speed_bps: data.speed_bps ?? meta.speed_bps,
    speed_mbps: data.speed_mbps ?? meta.speed_mbps,
    eta_s: data.eta_s !== undefined ? data.eta_s : meta.eta_s,
    filename: data.filename ?? meta.filename,
    is_folder_zip: data.metadata?.is_folder_zip ?? meta.is_folder_zip,
    folder_name: data.metadata?.folder_name ?? meta.folder_name,
    is_folder_lode: data.metadata?.is_folder_lode ?? meta.is_folder_lode,
    unpacked_to: data.metadata?.unpacked_to ?? meta.unpacked_to,
    ask: data.metadata ? !!data.metadata.ask : meta.ask,
    waiting: data.metadata ? !!data.metadata.waiting : meta.waiting,
    reason: data.metadata?.reason ?? meta.reason,
  };
}

export function bubbleNeedsMediaRender(msg, bubble, data) {
  if (!msg) return false;
  const mediaType = mediaMsgType(msg);
  if (mediaType !== "image" && mediaType !== "video") return false;
  const tid = msg.metadata?.transfer_id || data?.id || "";
  const merged = mergeTransferMeta(tid, msg.metadata || {});
  const stateLabel = data?.state || merged.state || "";
  if (stateLabel !== "complete") return false;
  if (!bubble) return true;
  return !bubble.classList.contains("image-bubble") && !bubble.classList.contains("video-bubble");
}

export function bubbleAskChanged(msg, bubble, data) {
  if (!msg || !bubble) return false;
  const merged = mergeTransferMeta(msg.metadata?.transfer_id || data?.id || "", msg.metadata || {});
  return !!bubble.querySelector("[data-download-transfer]") !== !!merged.ask;
}

export function refreshTransferBubble(transferId, data, { scroll = false } = {}) {
  const bubble = document.querySelector(`[data-transfer="${CSS.escape(transferId)}"]`);
  const msg = messageForTransfer(transferId);
  if (bubbleNeedsMediaRender(msg, bubble, data) || bubbleAskChanged(msg, bubble, data)) {
    renderMessages(state.messageCache, { preserveScroll: !scroll, scrollToBottom: scroll });
    return;
  }
  if (!patchTransferBubble(transferId, data)) {
    renderMessages(state.messageCache, { preserveScroll: !scroll, scrollToBottom: scroll });
    return;
  }
  if (scroll && msg && (mediaMsgType(msg) === "image" || mediaMsgType(msg) === "video") && data.state === "complete") {
    scrollMessagesToBottom();
  }
}

export function patchTransferBubble(transferId, data) {
  const bubble = document.querySelector(`[data-transfer="${CSS.escape(transferId)}"]`);
  if (!bubble) return false;
  const msg = messageForTransfer(transferId);
  if (bubbleNeedsMediaRender(msg, bubble, data)) return false;
  const size = data.size || 0;
  const offset = data.offset || 0;
  const pct = size ? Math.min(100, Math.round((offset / size) * 100)) : 0;
  const stateLabel = data.state || "transferring";
  const cancelled = stateLabel === "cancelled";
  const failed = stateLabel === "failed";
  const meta = bubble.querySelector(".file-progress-meta");
  if (meta) meta.textContent = transferProgressLine(data);
  if (stateLabel === "complete" || cancelled || failed) {
    bubble.querySelectorAll(".progress-track, .chat-progress, .file-cancel").forEach((el) => el.remove());
    bubble.classList.remove("cancelled", "failed");
    if (cancelled) bubble.classList.add("cancelled");
    if (failed) bubble.classList.add("failed");
    if (stateLabel === "complete") {
      const filename = bubble.querySelector(".file-name")?.textContent || data.filename || "file";
      ensureTransferDownloadLink(bubble, transferId, filename);
    }
  } else {
    bubble.querySelectorAll(".progress-fill").forEach((fill) => {
      fill.style.width = `${pct}%`;
    });
  }
  return true;
}

export function scheduleTransferPatch(transferId, data) {
  state.pendingTransferPatches.set(transferId, data);
  if (state.transferPatchTimer) return;
  state.transferPatchTimer = setTimeout(() => {
    state.transferPatchTimer = null;
    state.pendingTransferPatches.forEach((patchData, tid) => {
      // Use the newest state, not the one captured 200 ms ago: a small file
      // finishes in between, and the stale "0 %" must not overwrite "complete".
      const msg = messageForTransfer(tid);
      const current = msg ? mergeTransferMeta(tid, msg.metadata || {}) : patchData;
      refreshTransferBubble(tid, current, { scroll: false });
    });
    state.pendingTransferPatches.clear();
  }, 200);
}

export const STATUS_HINTS = {
  pending: "Waiting to send — goes out automatically when they are reachable (same Wi-Fi, VPN or a direct internet connection)",
  sent: "Sent — not confirmed yet; resent automatically until they receive it",
  delivered: "Delivered",
  not_trusted: "They have not accepted you yet",
  failed: "Not sent",
};

export function isTorAddress(address) {
  return (address || "").includes(".onion") || address === "tor";
}

/* Selecting part of a message with a mouse (on a PC); on a phone,
   long-press → Copy copies the whole message. */
export function textSelectedIn(el) {
  const sel = window.getSelection?.();
  if (!sel || sel.isCollapsed || !sel.rangeCount || !el.contains(sel.anchorNode)) return false;
  const node = sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement;
  return !!node?.closest?.(".bubble-text");  // (message text, not anything else)
}

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  (function wireMessagePresses() {
    const el = $("#messages");
    if (!el) return;
    let timer = null;
    let start = null;
    let fired = false;
    const target = (ev) => ev.target.closest?.("[data-msg-id]");
    const cancel = () => { clearTimeout(timer); timer = null; };
    el.addEventListener("pointerdown", (ev) => {
      if (ev.button > 0) return;
      const row = target(ev);
      fired = false;
      if (!row || state.selected) return;
      start = { x: ev.clientX, y: ev.clientY };
      cancel();
      timer = setTimeout(() => {
        timer = null;
        fired = true;
        navigator.vibrate?.(12);
        openMessageSheet(row.dataset.msgId, row.classList.contains("album-tile") ? row : (row.querySelector(".bubble") || row));
      }, LONG_PRESS_MS);
    });
    el.addEventListener("pointermove", (ev) => {
      if (timer && start && Math.hypot(ev.clientX - start.x, ev.clientY - start.y) > 10) cancel();
    });
    ["pointerup", "pointercancel", "pointerleave"].forEach((type) => el.addEventListener(type, cancel));
    el.addEventListener("scroll", cancel, { passive: true });
    el.addEventListener("contextmenu", (ev) => {  // (right-click on a PC; Android's own long-press)
      const row = target(ev);
      if (!row) return;
      if (textSelectedIn(el)) return;  // (right-click on text you selected with the mouse)
      ev.preventDefault();
      if (state.selected || fired) return;
      cancel();
      openMessageSheet(row.dataset.msgId, row.classList.contains("album-tile") ? row : (row.querySelector(".bubble") || row));
    });
    // The tap that ends a long-press opens nothing; while selecting, a tap toggles.
    el.addEventListener("click", (ev) => {
      if (fired) {
        fired = false;
        ev.preventDefault();
        ev.stopPropagation();
        return;
      }
      if (!state.selected) return;
      const row = target(ev);
      if (!row) return;
      ev.preventDefault();
      ev.stopPropagation();
      toggleSelected(row.dataset.msgId);
    }, true);
  })();

  // (The finger still down on the raised message: no phone menu or highlight.)
  $("#msg-sheet")?.addEventListener("contextmenu", (ev) => ev.preventDefault());
  $("#msg-sheet")?.addEventListener("click", (ev) => {
    const item = ev.target.closest("[data-sheet-action]");
    if (item) {
      runMessageAction(item.dataset.sheetAction, $("#msg-sheet-menu")?.dataset.msgId || "");
    } else if (!ev.target.closest("#msg-sheet-menu")) {
      closeMessageSheet();
    }
  });
  $("#select-cancel")?.addEventListener("click", () => stopSelecting());
  $("#select-copy")?.addEventListener("click", copySelected);
  $("#select-delete")?.addEventListener("click", () => deleteMessages([...(state.selected || [])]));
  $("#msg-info-close")?.addEventListener("click", () => closeModal($("#msg-info-modal")));
  setupModalClose($("#msg-info-modal"));
  setupAsk();
  setupPasteToSend();
  setupChatSearch();
  // A chat photo or video whose file is gone from this device (deleted from
  // Downloads, or removed by a cleaner app): say so instead of showing a
  // broken image and a Download link that can only fail.
  document.addEventListener("error", (e) => {
    const media = e.target;
    if (!(media instanceof HTMLElement) || !media.matches("img.chat-image, video.chat-video")) return;
    const bubble = media.closest(".file-bubble");
    if (!bubble || bubble.classList.contains("file-missing")) return;
    bubble.classList.add("file-missing");
    const btn = media.closest(".media-preview-btn");
    const note = document.createElement("div");
    note.className = "file-missing-note";
    note.textContent = "No longer on this device";
    (btn || media).replaceWith(note);
    bubble.querySelector(".file-download")?.remove();
  }, true);
  (function pinMessagesToBottom() {
    const el = $("#messages");
    if (!el) return;
    state.stickBottom = true;
    let userScrollUntil = 0;
    const userIsScrolling = () => {
      userScrollUntil = performance.now() + 1500;  // (a fling goes on after the finger lifts)
    };
    const repin = () => {
      if (state.stickBottom && el.scrollHeight - el.scrollTop - el.clientHeight > 1) {
        el.scrollTop = el.scrollHeight;
      }
    };
    repinMessages = repin;
    ["touchstart", "touchmove", "touchend", "wheel", "pointerdown"].forEach((type) => {
      el.addEventListener(type, userIsScrolling, { passive: true });
    });
    el.addEventListener("keydown", userIsScrolling);
    el.addEventListener("scroll", () => {
      if (el.clientHeight <= 0) return;
      if (performance.now() < userScrollUntil) {
        // The user's own scroll is never moved: it follows new messages
        // again only once they bring it right to the bottom themselves.
        state.stickBottom = isNearBottom(el, 8);
      } else if (isNearBottom(el)) {
        state.stickBottom = true;  // at the newest messages: follow new ones again
        repin();
      } else {
        repin();
      }
    }, { passive: true });
    el.addEventListener("load", repin, true);
    el.addEventListener("loadedmetadata", repin, true);
    if (window.ResizeObserver) new ResizeObserver(repin).observe(el);
    // New or changed bubbles (a file's progress line, a status tick, a
    // bubble switching to its finished look).
    new MutationObserver(repin).observe(el, {
      childList: true, subtree: true, characterData: true,
      attributes: true, attributeFilter: ["class", "style"],
    });
    window.addEventListener("resize", repin);
    window.visualViewport?.addEventListener("resize", repin);
  })();

  document.addEventListener("selectionchange", () => {
    // A long-press held on, while the menu is open: the phone would start
    // highlighting the raised message. Never: Copy is in the menu.
    if (!$("#msg-sheet")?.classList.contains("hidden")) {
      const sel = window.getSelection?.();
      if (sel && !sel.isCollapsed) sel.removeAllRanges();
      return;
    }
    const el = $("#messages");
    if (!el || textSelectedIn(el)) return;
    if (state.renderDeferred) renderMessages(state.messageCache, state.renderDeferred);
  });
}
