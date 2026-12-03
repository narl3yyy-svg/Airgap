/* Airgap Chat UI: Chat search and the message list. (Split from app.js; see main.js for the load order.) */
import { $, escapeHtml, hashColor, mediaMsgType, state } from "./core.js";
import { formatDate, formatTime, isOutgoing, toast } from "./api.js";
import { memberName } from "./groups.js";
import { preparingHtml } from "./transfers.js";
import { albumable, renderAlbumTile, renderFileBubble, sameAlbum } from "./render.js";
import { STATUS_HINTS, isNearBottom, messageRowSizes, repinMessages, textSelectedIn } from "./messages.js";
import { openMediaLightbox } from "./media.js";
import { blurComposer } from "./ui.js";

// ── Search in this chat (on this device only: nothing is sent) ──
export const chatSearch = { open: false, chat: null, hits: [], index: -1, timer: null };

export function chatKey() {
  return state.selectedGroup || state.selectedPeer || null;
}

export function openChatSearch() {
  const bar = $("#chat-search");
  if (!bar || !chatKey()) return;
  chatSearch.open = true;
  chatSearch.chat = chatKey();
  bar.classList.remove("hidden");
  $("#btn-chat-search")?.setAttribute("aria-expanded", "true");
  const input = $("#chat-search-input");
  input?.focus();
  input?.select();
  runChatSearch(true);
}

export function closeChatSearch() {
  if (!chatSearch.open) return;
  chatSearch.open = false;
  chatSearch.chat = null;
  clearTimeout(chatSearch.timer);
  $("#chat-search")?.classList.add("hidden");
  $("#btn-chat-search")?.setAttribute("aria-expanded", "false");
  const input = $("#chat-search-input");
  if (input) input.value = "";
  clearSearchMarks();
  chatSearch.hits = [];
  chatSearch.index = -1;
  updateSearchCount("");
}

export function clearSearchMarks() {
  document.querySelectorAll("#messages mark.search-hit").forEach((mark) => {
    const parent = mark.parentNode;
    mark.replaceWith(document.createTextNode(mark.textContent));
    parent?.normalize();
  });
  document.querySelectorAll("#messages .bubble-row.search-current")
    .forEach((r) => r.classList.remove("search-current"));
}

/** Wrap each case-insensitive occurrence of q inside el's text in <mark>. */
export function markMatches(el, q) {
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  let found = false;
  for (const node of nodes) {
    const text = node.nodeValue || "";
    const lower = text.toLowerCase();
    let at = lower.indexOf(q);
    if (at < 0) continue;
    found = true;
    if (lower.length !== text.length) continue;  // (case mapping changed lengths: no marks)
    const frag = document.createDocumentFragment();
    let last = 0;
    while (at >= 0) {
      frag.append(text.slice(last, at));
      const mark = document.createElement("mark");
      mark.className = "search-hit";
      mark.textContent = text.slice(at, at + q.length);
      frag.append(mark);
      last = at + q.length;
      at = lower.indexOf(q, last);
    }
    frag.append(text.slice(last));
    node.replaceWith(frag);
  }
  return found;
}

export function updateSearchCount(text) {
  const el = $("#chat-search-count");
  if (el) el.textContent = text;
  const none = !chatSearch.hits.length;
  $("#chat-search-prev")?.toggleAttribute("disabled", none);
  $("#chat-search-next")?.toggleAttribute("disabled", none);
}

/** Find the query in the chat on screen. ``jump``: go to the newest match
 *  (typing); otherwise stay on the current one (new messages arrived). */
export function runChatSearch(jump) {
  if (!chatSearch.open) return;
  const currentId = chatSearch.hits[chatSearch.index];
  clearSearchMarks();
  const q = ($("#chat-search-input")?.value || "").trim().toLowerCase();
  chatSearch.hits = [];
  if (q) {
    document.querySelectorAll("#messages .bubble-row[data-msg-id]").forEach((row) => {
      let hit = false;
      row.querySelectorAll(".bubble-text, .file-name").forEach((el) => {
        if (markMatches(el, q)) hit = true;
      });
      if (!hit) {
        hit = [...row.querySelectorAll(".album-tile[title]")]
          .some((tile) => tile.title.toLowerCase().includes(q));
      }
      if (hit) chatSearch.hits.push(row.dataset.msgId);
    });
  }
  const keep = jump ? -1 : chatSearch.hits.indexOf(currentId);
  chatSearch.index = chatSearch.hits.length
    ? (keep >= 0 ? keep : chatSearch.hits.length - 1) : -1;
  showSearchHit(jump);
}

export function showSearchHit(scroll) {
  document.querySelectorAll("#messages .bubble-row.search-current")
    .forEach((r) => r.classList.remove("search-current"));
  document.querySelectorAll("#messages mark.search-hit.current")
    .forEach((m) => m.classList.remove("current"));
  const q = ($("#chat-search-input")?.value || "").trim();
  const total = chatSearch.hits.length;
  if (!q) { updateSearchCount(""); return; }
  if (!total) { updateSearchCount("No matches"); return; }
  updateSearchCount(`${chatSearch.index + 1} of ${total}`);
  const id = chatSearch.hits[chatSearch.index];
  const row = document.querySelector(`#messages .bubble-row[data-msg-id="${CSS.escape(id)}"]`);
  if (!row) return;
  row.classList.add("search-current");
  row.querySelectorAll("mark.search-hit").forEach((m) => m.classList.add("current"));
  if (scroll) scrollToHit(row, scroll === "smooth");
}

/** Bring a match to the middle of the chat. While typing it jumps at once
 *  (a smooth scroll was cut short by the chat redrawing, so the view stayed
 *  where it was); the arrows scroll smoothly. */
export function scrollToHit(row, smooth) {
  state.stickBottom = false;  // (new messages don't pull the view away)
  const box = $("#messages");
  if (!box) return;
  const go = () => {
    const top = row.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop;
    box.scrollTo({ top: Math.max(0, top - box.clientHeight / 2 + row.offsetHeight / 2),
      behavior: smooth ? "smooth" : "auto" });
  };
  go();
  requestAnimationFrame(go);  // (again once images above it have their size)
}

export function stepChatSearch(delta) {
  const total = chatSearch.hits.length;
  if (!total) return;
  chatSearch.index = (chatSearch.index + delta + total) % total;
  showSearchHit("smooth");
}

export function setupChatSearch() {
  $("#btn-chat-search")?.addEventListener("click", () => {
    if (chatSearch.open) closeChatSearch();
    else openChatSearch();
  });
  const input = $("#chat-search-input");
  input?.addEventListener("input", () => {
    clearTimeout(chatSearch.timer);
    chatSearch.timer = setTimeout(() => { chatSearch.timer = null; runChatSearch(true); }, 120);
  });
  input?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      if (chatSearch.timer) {  // (typed and pressed Enter at once: search first)
        clearTimeout(chatSearch.timer);
        chatSearch.timer = null;
        runChatSearch(true);
        return;
      }
      stepChatSearch(e.shiftKey ? 1 : -1);  // Enter: older; Shift+Enter: newer
    } else if (e.key === "Escape") {
      e.preventDefault();
      closeChatSearch();
    }
  });
  $("#chat-search-prev")?.addEventListener("click", () => stepChatSearch(-1));
  $("#chat-search-next")?.addEventListener("click", () => stepChatSearch(1));
  $("#chat-search-close")?.addEventListener("click", closeChatSearch);
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "f"
        && chatKey() && !$("#chat-active")?.classList.contains("hidden")) {
      e.preventDefault();
      openChatSearch();
    }
  });
}

export function renderMessages(msgs, { preserveScroll = false, scrollToBottom = false } = {}) {
  const el = $("#messages");
  if (!el) return;
  if (scrollToBottom || !preserveScroll) state.stickBottom = true;
  const wasAtBottom = state.stickBottom || (el.clientHeight > 0 && isNearBottom(el));
  state.messageCache = msgs;
  if (msgs.length && textSelectedIn(el)) {
    // (Rebuilding now would drop the text you're selecting: once you're done.)
    state.renderDeferred = { preserveScroll, scrollToBottom };
    return;
  }
  state.renderDeferred = null;
  let lastDate = "";
  let html = "";
  // (Connection state shows in the header only, never in the chat.)
  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i];
    try {
    const date = formatDate(m.timestamp);
    if (date !== lastDate) {
      html += `<div class="date-sep">${date}</div>`;
      lastDate = date;
    }
    const out = isOutgoing(m.sender_hash);
    let end = i;
    if (albumable(m)) {
      while (end + 1 < msgs.length && sameAlbum(msgs[end], msgs[end + 1])) end++;
    }
    if (end > i) {
      const album = msgs.slice(i, end + 1);
      const last = album[album.length - 1];
      const label = !out && m.metadata?.group_id
        ? `<div class="bubble-sender" style="color:${hashColor(m.sender_hash)}">${escapeHtml(memberName(m.metadata.group_id, m.sender_hash))}</div>`
        : "";
      html += `<div class="bubble-row ${out ? "out" : "in"}" data-msg-id="${escapeHtml(m.id)}">
          <div class="bubble ${out ? "out" : "in"} album-bubble">
            ${label}
            <div class="album-grid${album.length % 2 ? " odd" : ""}">${album.map(renderAlbumTile).join("")}</div>
            <div class="bubble-meta">
              <span>${formatTime(last.timestamp)}</span>
              <span class="bubble-status ${last.status}"${out ? ` title="${STATUS_HINTS[last.status] || ""}"` : ""}></span>
            </div>
          </div>
        </div>`;
      i = end;
      continue;
    }
    const mediaType = mediaMsgType(m);
    const isFile = mediaType === "file" || mediaType === "image" || mediaType === "video";
    const senderLabel = !out && m.metadata?.group_id
      ? `<div class="bubble-sender" style="color:${hashColor(m.sender_hash)}">${escapeHtml(memberName(m.metadata.group_id, m.sender_hash))}</div>`
      : "";
    const body = senderLabel + (isFile ? renderFileBubble(m, out) : `<span class="bubble-text">${escapeHtml(m.text)}</span>`);
    const picked = state.selected?.has(m.id) ? " selected" : "";
    html += `<div class="bubble-row ${out ? "out" : "in"}${picked}" data-msg-id="${escapeHtml(m.id)}">
        <div class="bubble ${out ? "out" : "in"} ${mediaType === "image" ? "image media" : mediaType === "video" ? "media" : ""}">
          ${body}
          <div class="bubble-meta">
            <span>${formatTime(m.timestamp)}</span>
            <span class="bubble-status ${m.status}"${out ? ` title="${STATUS_HINTS[m.status] || ""}"` : ""}></span>
          </div>
        </div>
      </div>`;
    } catch (_) { /* skip malformed message */ }
  }

  html += preparingHtml(state.selectedPeer);
  el.innerHTML = html || '<div class="empty-hint" style="text-align:center;padding:2rem">No messages yet — say hello!</div>';
  el.querySelectorAll("[data-media-open]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      if (state.selected) return;  // (selecting: the row's tap toggles it)
      blurComposer();
      openMediaLightbox(
        btn.dataset.mediaOpen,
        btn.dataset.mediaKind,
        btn.dataset.mediaName
      );
    });
  });
  // Any bubble that changes height later (an emoji font or a picture
  // loading, a progress line wrapping) keeps the newest message in view.
  if (messageRowSizes) {
    messageRowSizes.disconnect();
    el.querySelectorAll(".bubble-row").forEach((row) => messageRowSizes.observe(row));
  }
  if (wasAtBottom) {
    el.scrollTop = el.scrollHeight;
    requestAnimationFrame(() => repinMessages());
  }
  if (chatSearch.open) {
    if (chatSearch.chat !== chatKey()) closeChatSearch();
    else runChatSearch(false);  // (keep the marks on a re-render)
  }
}

export function applyMediaZoom() {
  const body = $("#media-lightbox-body");
  const level = $("#media-zoom-level");
  const media = body?.querySelector(".lightbox-media");
  if (!media) return;
  const z = state.mediaZoom;
  const { x, y } = state.mediaPan;
  media.style.transform = `translate(${x}px, ${y}px) scale(${z})`;
  if (level) level.textContent = `${Math.round(z * 100)}%`;
}

export function setMediaZoom(delta) {
  state.mediaZoom = Math.min(4, Math.max(0.25, state.mediaZoom + delta));
  applyMediaZoom();
}

export function resetMediaZoom() {
  state.mediaZoom = 1;
  state.mediaPan = { x: 0, y: 0 };
  applyMediaZoom();
}

export function setupMediaPan() {
  const body = $("#media-lightbox-body");
  if (!body) return;
  body.style.cursor = "grab";

  const startDrag = (clientX, clientY) => {
    if (!$("#media-lightbox")?.classList.contains("open")) return;
    if (state.mediaZoom <= 1) return;
    state.mediaDragging = true;
    state.mediaDragStart = {
      x: clientX - state.mediaPan.x,
      y: clientY - state.mediaPan.y,
    };
    body.style.cursor = "grabbing";
  };

  const moveDrag = (clientX, clientY) => {
    if (!state.mediaDragging || !state.mediaDragStart) return;
    state.mediaPan = {
      x: clientX - state.mediaDragStart.x,
      y: clientY - state.mediaDragStart.y,
    };
    applyMediaZoom();
  };

  const endDrag = () => {
    state.mediaDragging = false;
    state.mediaDragStart = null;
    body.style.cursor = "grab";
  };

  body.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    startDrag(e.clientX, e.clientY);
  });
  window.addEventListener("mousemove", (e) => moveDrag(e.clientX, e.clientY));
  window.addEventListener("mouseup", endDrag);

  // Two-finger pinch zooms the image (the rest of the app does not zoom);
  // one finger pans once zoomed; double-tap toggles 1x / 2.5x.
  const dist = (t) => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);
  let pinch = null;
  let lastTap = 0;
  body.addEventListener("touchstart", (e) => {
    if (e.touches.length === 2) {
      endDrag();
      pinch = { d: dist(e.touches), z: state.mediaZoom };
      return;
    }
    if (e.touches.length !== 1) return;
    const now = Date.now();
    if (now - lastTap < 300) {
      state.mediaZoom = state.mediaZoom > 1 ? 1 : 2.5;
      if (state.mediaZoom === 1) state.mediaPan = { x: 0, y: 0 };
      applyMediaZoom();
      lastTap = 0;
      return;
    }
    lastTap = now;
    startDrag(e.touches[0].clientX, e.touches[0].clientY);
  }, { passive: true });
  body.addEventListener("touchmove", (e) => {
    if (pinch && e.touches.length === 2) {
      e.preventDefault();
      state.mediaZoom = Math.min(5, Math.max(1, pinch.z * (dist(e.touches) / pinch.d)));
      if (state.mediaZoom === 1) state.mediaPan = { x: 0, y: 0 };
      applyMediaZoom();
      return;
    }
    if (!state.mediaDragging || e.touches.length !== 1) return;
    e.preventDefault();
    moveDrag(e.touches[0].clientX, e.touches[0].clientY);
  }, { passive: false });
  const endTouch = (e) => {
    if (e.touches.length < 2) pinch = null;
    if (e.touches.length === 0) endDrag();
  };
  body.addEventListener("touchend", endTouch);
  body.addEventListener("touchcancel", endTouch);
  body.addEventListener("wheel", (e) => {
    if (!$("#media-lightbox")?.classList.contains("open")) return;
    e.preventDefault();
    setMediaZoom(e.deltaY < 0 ? 0.2 : -0.2);
  }, { passive: false });
}

/* Save a transfer's file: system "Save as" picker on Android, file picker on desktop. */
export async function saveTransferFile(transferId, url, filename) {
  const bridge = window.AirgapAndroid;
  if (bridge && typeof bridge.saveTransferFile === "function") {
    const err = bridge.saveTransferFile(transferId);
    if (err) toast(err, "error");
    return;
  }
  await saveDownload(url, filename);
}

/** Every photo/video of an album, the original files (never shrunk):
 * Android asks for a folder once; Chrome/Edge too; other browsers download
 * each one to the downloads folder. */
export async function saveAllTransfers(items) {
  if (!items.length) return;
  const bridge = window.AirgapAndroid;
  if (bridge && typeof bridge.saveTransferFiles === "function") {
    const err = bridge.saveTransferFiles(JSON.stringify(items.map((it) => it.tid)));
    if (err) toast(err, "error");
    return;
  }
  const url = (tid) => `/api/transfers/${encodeURIComponent(tid)}/file?download=1`;
  if (typeof window.showDirectoryPicker === "function") {
    let dir = null;
    try {
      dir = await window.showDirectoryPicker({ mode: "readwrite" });
    } catch (e) {
      if (e?.name === "AbortError") return;
    }
    if (dir) {
      let saved = 0;
      for (const it of items) {
        try {
          const name = await freeName(dir, it.filename);
          const res = await fetch(url(it.tid), { credentials: "same-origin" });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const handle = await dir.getFileHandle(name, { create: true });
          await res.body.pipeTo(await handle.createWritable());
          saved++;
        } catch (_) { /* counted below */ }
      }
      toast(saved === items.length ? `Saved ${saved} files to “${dir.name}”`
        : `Saved ${saved} of ${items.length} files to “${dir.name}”`, saved ? "info" : "error");
      return;
    }
  }
  for (const it of items) {
    const a = document.createElement("a");
    a.href = url(it.tid);
    a.download = it.filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    await new Promise((r) => setTimeout(r, 400));  // (browsers drop downloads started all at once)
  }
  toast(`Downloading ${items.length} files`);
}

/** "photo.jpg", or "photo (2).jpg" when the folder already has one. */
export async function freeName(dir, filename) {
  const dot = filename.lastIndexOf(".");
  const stem = dot > 0 ? filename.slice(0, dot) : filename;
  const ext = dot > 0 ? filename.slice(dot) : "";
  for (let n = 1; n < 1000; n++) {
    const name = n === 1 ? filename : `${stem} (${n})${ext}`;
    try {
      await dir.getFileHandle(name);
    } catch (_) {
      return name;  // (not there yet)
    }
  }
  return `${stem} (${Date.now()})${ext}`;
}

/** Desktop: save a download through the file picker when there is one. */
export async function saveDownload(url, filename) {
  if (typeof window.showSaveFilePicker === "function") {
    let handle;
    try {
      handle = await window.showSaveFilePicker({ suggestedName: filename || "file" });
    } catch (e) {
      if (e?.name === "AbortError") return;
      handle = null;
    }
    if (handle) {
      try {
        const res = await fetch(url, { credentials: "same-origin" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const writable = await handle.createWritable();
        await res.body.pipeTo(writable);
        toast(`Saved ${filename || "file"}`);
      } catch (_) {
        toast("Could not save the file", "error");
      }
      return;
    }
  }
  const a = document.createElement("a");
  a.href = url;
  a.download = filename || "file";
  document.body.appendChild(a);
  a.click();
  a.remove();
}
