/* Airgap Chat UI: All media in a chat, the media viewer. (Split from app.js; see main.js for the load order.) */
import { $, ACTIVE_TRANSFER_STATES, TERMINAL_TRANSFER_STATES, escapeHtml, mediaMsgType, mergeTransferMeta, openModal, state, syncTransferStateFromMessage } from "./core.js";
import { bumpUnread, clearUnread, formatBytes, formatDate, formatTime, isOutgoing, messageForSelectedPeer, normalizeHash, notifyUser, outOfSight, peerByHash, safeFetch, toast } from "./api.js";
import { groupById, memberName } from "./groups.js";
import { loadMessages } from "./contacts.js";
import { isAndroidApp } from "./render.js";
import { STATUS_HINTS, isFileMessage, patchTransferBubble, refreshTransferBubble, scheduleTransferPatch, syncTransferMessage } from "./messages.js";
import { applyMediaZoom, renderMessages } from "./chat.js";
import { blurComposer } from "./ui.js";

/* ── All media in the open chat: photos and videos in a grid, files in a
 * list, newest first. Only what has fully arrived (or was sent). */
export function chatMediaItems() {
  return (state.messageCache || []).filter((m) => isFileMessage(m) && m.metadata?.transfer_id)
    .map((m) => {
      const tid = m.metadata.transfer_id;
      const live = mergeTransferMeta(tid, m.metadata || {});
      return {
        id: m.id, tid, kind: mediaMsgType(m), at: m.timestamp, out: !!state.myHashes
          && Object.values(state.myHashes).includes(m.sender_hash),
        name: live.filename || m.metadata.filename || m.text || "file",
        size: live.size || 0, done: live.state === "complete" && !live.unpacked_to,
        folder: !!(m.metadata.is_folder_zip || live.is_folder_lode),
      };
    })
    .filter((x) => x.done)
    .sort((a, b) => b.at - a.at);
}

/** What the media window's search looks through: the name (and its
 * extension), the kind, sent/received and the date, e.g. "pdf nov 30". */
function mediaSearchText(x) {
  const kind = x.kind === "image" ? "photo image picture" : x.kind === "video" ? "video" : x.folder ? "folder" : "file";
  return `${x.name} ${kind} ${x.out ? "sent" : "received"} ${formatDate(x.at)} ${formatTime(x.at)}`.toLowerCase();
}

/** Every word of the query must appear (in any order). */
export function matchesMediaSearch(x, query) {
  const words = String(query || "").toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const text = mediaSearchText(x);
  return words.every((w) => text.includes(w));
}

export function renderMediaGallery() {
  const body = $("#media-body");
  if (!body) return;
  const tab = document.querySelector('input[name="media-tab"]:checked')?.value || "media";
  const query = ($("#media-search")?.value || "").trim();
  $("#media-search-clear")?.classList.toggle("hidden", !query);
  const all = chatMediaItems();
  const items = query ? all.filter((x) => matchesMediaSearch(x, query)) : all;
  const media = items.filter((x) => x.kind === "image" || x.kind === "video");
  const files = items.filter((x) => x.kind !== "image" && x.kind !== "video");
  $("#media-tab-media").textContent = `Photos & videos (${media.length})`;
  $("#media-tab-files").textContent = `Files (${files.length})`;
  if (query && !(tab === "media" ? media : files).length) {
    const other = tab === "media" ? files.length : media.length;
    body.innerHTML = `<p class="media-empty">Nothing matches “${escapeHtml(query)}” here${other
      ? ` — ${other} in ${tab === "media" ? "Files" : "Photos &amp; videos"}` : ""}.</p>`;
    return;
  }
  const url = (tid) => `/api/transfers/${encodeURIComponent(tid)}/file`;
  if (tab === "media") {
    body.innerHTML = media.length
      ? `<div class="media-grid">${media.map((x) => `<button type="button" class="media-cell" data-msg-id="${escapeHtml(x.id)}" data-media-open="${escapeHtml(`${url(x.tid)}?v=complete`)}" data-media-kind="${x.kind}" data-media-name="${escapeHtml(x.name)}" title="${escapeHtml(`${x.name} · ${formatDate(x.at)} ${formatTime(x.at)}`)}">
            ${x.kind === "image"
            ? `<img src="${url(x.tid)}?v=complete" alt="${escapeHtml(x.name)}" loading="lazy" />`
            : `<video src="${url(x.tid)}?v=complete#t=0.1" preload="metadata" muted playsinline></video><span class="media-play" aria-hidden="true">▶</span>`}
          </button>`).join("")}</div>`
      : '<p class="media-empty">No photos or videos in this chat yet.</p>';
  } else {
    body.innerHTML = files.length
      ? `<ul class="media-files">${files.map((x) => `<li data-msg-id="${escapeHtml(x.id)}">
            <span class="media-file-icon" aria-hidden="true">${x.folder ? "🗂" : "📄"}</span>
            <span class="media-file-info"><span class="media-file-name">${escapeHtml(x.name)}</span>
              <small>${escapeHtml(`${formatBytes(x.size)} · ${x.out ? "sent" : "received"} ${formatDate(x.at)} ${formatTime(x.at)}`)}</small></span>
            <a class="action-btn small" href="${url(x.tid)}?download=1" download="${escapeHtml(x.name)}" data-save-transfer="${escapeHtml(x.tid)}">Save</a>
          </li>`).join("")}</ul>`
      : '<p class="media-empty">No files in this chat yet.</p>';
  }
}

export function openMediaGallery() {
  if (!state.selectedPeer) return;
  const title = $("#media-title");
  if (title) title.textContent = `Media with ${state.selectedName || "this chat"}`;
  const search = $("#media-search");
  if (search) search.value = ""; // (a new chat: a new search)
  renderMediaGallery();
  openModal($("#media-modal"));
}

export function openMediaLightbox(url, kind, filename) {
  blurComposer();
  const modal = $("#media-lightbox");
  const body = $("#media-lightbox-body");
  const dl = $("#media-lightbox-download");
  if (!modal || !body) {
    window.open(url, "_blank", "noopener");
    return;
  }
  const downloadUrl = `${url}${url.includes("?") ? "&" : "?"}download=1`;
  state.mediaZoom = 1;
  state.mediaPan = { x: 0, y: 0 };
  if (kind === "video") {
    body.innerHTML = `<video src="${url}" controls autoplay class="lightbox-video lightbox-media"></video>`;
  } else {
    body.innerHTML = `<img src="${url}" alt="${escapeHtml(filename || "")}" class="lightbox-image lightbox-media" />`;
  }
  if (dl) {
    dl.href = downloadUrl;
    dl.setAttribute("download", filename || "");
  }
  applyMediaZoom();
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
}

export function closeMediaLightbox() {
  const modal = $("#media-lightbox");
  const body = $("#media-lightbox-body");
  if (!modal) return;
  const video = body?.querySelector("video");
  if (video) {
    video.pause();
    video.removeAttribute("src");
    video.load();
  }
  modal.classList.remove("open");
  modal.setAttribute("aria-hidden", "true");
  if (body) body.innerHTML = "";
  state.mediaZoom = 1;
  state.mediaPan = { x: 0, y: 0 };
  state.mediaDragging = false;
}

export function updateChatTransfer(data) {
  if (!data.id) return;
  state.transfers[data.id] = { ...state.transfers[data.id], ...data };
  const peer = state.selectedPeer;
  if (!peer) return;
  const peerNorm = normalizeHash(peer);
  const relevant = normalizeHash(data.sender_hash) === peerNorm
    || normalizeHash(data.recipient_hash) === peerNorm;
  if (!relevant) return;
  const idx = state.messageCache.findIndex((m) => m.metadata?.transfer_id === data.id);
  if (idx >= 0) {
    const meta = state.messageCache[idx].metadata || {};
    const merged = mergeTransferMeta(data.id, meta);
    state.messageCache[idx].metadata = {
      ...meta,
      transfer_id: data.id || meta.transfer_id,
      state: merged.state,
      offset: merged.offset,
      size: merged.size,
      speed_bps: merged.speed_bps,
      speed_mbps: merged.speed_mbps,
      eta_s: merged.eta_s,
      filename: merged.filename,
    };
    if (TERMINAL_TRANSFER_STATES.has(merged.state)) {
      state.pendingTransferPatches.delete(data.id);
      refreshTransferBubble(data.id, mergeTransferMeta(data.id, state.messageCache[idx].metadata), {
        scroll: merged.state === "complete",
      });
      return;
    }
    scheduleTransferPatch(data.id, data);
  } else if (!state.transferReloads.has(data.id)) {
    // Its bubble isn't loaded yet (it just started): fetch the chat once.
    state.transferReloads.add(data.id);
    loadMessages();
  }
}

export function upsertChatMessage(m) {
  const idx = state.messageCache.findIndex((x) => x.id === m.id);
  if (idx >= 0) {
    state.messageCache[idx] = m;
  } else {
    state.messageCache.push(m);
    state.messageCache.sort((a, b) => (a.timestamp || 0) - (b.timestamp || 0));
  }
  syncTransferStateFromMessage(m);
}

// Alert once per message: file messages are re-sent as their transfer
// progresses, and receipts re-send the same message with a new status.
export function firstSighting(m) {
  state.seenMsgIds = state.seenMsgIds || new Set();
  if (state.seenMsgIds.has(m.id)) return false;
  state.seenMsgIds.add(m.id);
  if (state.seenMsgIds.size > 5000) state.seenMsgIds = new Set([...state.seenMsgIds].slice(-2500));
  return true;
}

export function chatHiddenFromUser() {
  const bridge = window.AirgapAndroid;
  const androidBg = typeof bridge?.isInBackground === "function" && bridge.isInBackground();
  return outOfSight() || androidBg || (isAndroidApp() && state.androidView !== "chat");
}

/** You're looking at the open chat again (the window came back, the app
 * resumed): what came in meanwhile is read. */
export function markOpenChatSeen() {
  const id = state.selectedGroup || state.selectedPeer;
  if (id && !chatHiddenFromUser()) clearUnread(id);
}

export function onNewMessage(m) {
  const fresh = m.metadata?.group_id ? !!m._new : firstSighting(m);
  if (messageForSelectedPeer(m) && fresh && !isOutgoing(m.sender_hash) && chatHiddenFromUser()) {
    // The open chat is not on screen (app in background / on the list).
    const gid = m.metadata?.group_id;
    const title = gid ? groupById(gid)?.name || "Group" : peerByHash(m.sender_hash)?.name || "New message";
    const text = m.msg_type === "text" || m.msg_type === "group_text"
      ? (m.text || "").slice(0, 120) : `Sent a ${m.msg_type}`;
    notifyUser(title, gid ? `${memberName(gid, m.sender_hash)}: ${text}` : text,
      { tag: gid ? `group-${gid}` : `msg-${m.sender_hash}`, silent: !outOfSight() && !isAndroidApp(), inApp: false });
    // Counted as unread too (the badge on the tray icon / Dock / contact),
    // until you're back in the chat: markOpenChatSeen.
    bumpUnread(gid || m.sender_hash);
  }
  if (!messageForSelectedPeer(m)) {
    const gid = m.metadata?.group_id;
    if (gid) {
      if (m._new && !isOutgoing(m.sender_hash)) {
        bumpUnread(gid);
        const g = groupById(gid);
        notifyUser(g?.name || "Group", `${memberName(gid, m.sender_hash)}: ${(m.text || "").slice(0, 120)}`,
          { tag: `group-${gid}`, inApp: false });
      }
      return;
    }
    if (!isOutgoing(m.sender_hash) && fresh) {
      bumpUnread(m.sender_hash);
      const sender = peerByHash(m.sender_hash);
      notifyUser(
        sender?.name || "New message",
        m.msg_type === "text" ? (m.text || "").slice(0, 120) : `Sent a ${m.msg_type}`,
        { tag: `msg-${m.sender_hash}`, inApp: false }
      );
    }
    return;
  }

  const msgMedia = mediaMsgType(m);
  const tid = m.metadata?.transfer_id;
  const prev = state.messageCache.find((x) => x.id === m.id);
  const prevStatus = prev?.status;
  state.wsArrivals = state.wsArrivals || new Map();
  state.wsArrivals.set(m.id, Date.now());
  if (state.wsArrivals.size > 500) state.wsArrivals = new Map([...state.wsArrivals].slice(-200));
  upsertChatMessage(m);
  if (prev && msgMedia === "text" && prev.text === m.text) {
    // Only the tick changed: patch it instead of redrawing the whole chat
    // (a redraw stops playing videos and loses text selection).
    if (prevStatus !== m.status) {
      const tick = document.querySelector(`[data-msg-id="${CSS.escape(m.id)}"] .bubble-status`);
      if (tick) {
        tick.className = `bubble-status ${m.status}`;
        if (isOutgoing(m.sender_hash)) tick.title = STATUS_HINTS[m.status] || "";
        return;
      }
    } else {
      return;
    }
  }

  if (msgMedia === "file" || msgMedia === "image" || msgMedia === "video") {
    if (prev && prevStatus !== m.status) {
      // A file the contact now has: ✓ becomes ✓✓.
      const tick = document.querySelector(`[data-msg-id="${CSS.escape(m.id)}"] .bubble-status`);
      if (tick) {
        tick.className = `bubble-status ${m.status}`;
        if (isOutgoing(m.sender_hash)) tick.title = STATUS_HINTS[m.status] || "";
      }
    }
    const merged = tid ? mergeTransferMeta(tid, m.metadata || {}) : m.metadata || {};
    const live = tid ? state.transfers[tid] : null;
    const transferData = live || merged;
    if (tid && TERMINAL_TRANSFER_STATES.has(merged.state)
        && (msgMedia === "image" || msgMedia === "video")) {
      refreshTransferBubble(tid, transferData, { scroll: merged.state === "complete" });
      return;
    }
    if (tid && patchTransferBubble(tid, transferData)) {
      if (ACTIVE_TRANSFER_STATES.has(merged.state)) scheduleTransferPatch(tid, transferData);
      return;
    }
    if (prev
        && prev.metadata?.state === m.metadata?.state
        && prev.metadata?.offset === m.metadata?.offset
        && prev.text === m.text) {
      return;
    }
  }

  // Your own message always jumps to the bottom; incoming ones only if you
  // are already reading the latest messages.
  renderMessages(state.messageCache, {
    preserveScroll: !isOutgoing(m.sender_hash),
    scrollToBottom: isOutgoing(m.sender_hash),
  });
}

export async function cancelTransfer(transferId) {
  if (!transferId) return;
  const { ok, data } = await safeFetch(
    `/api/transfers/${encodeURIComponent(transferId)}/cancel`,
    { method: "POST" },
    { fallback: {} }
  );
  if (!ok) {
    toast(data?.error || "Could not cancel transfer", "error");
    return;
  }
  const cancelled = { ...(state.transfers[transferId] || {}), id: transferId, state: "cancelled" };
  syncTransferMessage(cancelled);
  patchTransferBubble(transferId, cancelled);
}

/** Finished transfers the open chat doesn't show: their state lives in
 *  their messages. (Every transfer the page ever saw stayed in memory: a
 *  synced folder alone adds one per file.) Runs every minute. */
export function pruneTerminalTransfers() {
  const shown = new Set((state.messageCache || []).map((m) => m.metadata?.transfer_id).filter(Boolean));
  Object.keys(state.transfers).forEach((id) => {
    const st = state.transfers[id]?.state;
    if (st && TERMINAL_TRANSFER_STATES.has(st) && !shown.has(id)) {
      delete state.transfers[id];
    }
  });
  if (state.transferReloads.size > 500) state.transferReloads.clear();
}
