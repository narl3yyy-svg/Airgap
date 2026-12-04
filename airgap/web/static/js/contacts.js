/* Airgap Chat UI: Verification, contact editing, opening a chat, sending messages. (Split from app.js; see main.js for the load order.) */
import { $, ask, closeModal, escapeHtml, openModal, state, syncTransferStateFromMessage } from "./core.js";
import { activeLinkForPeer, activeLinkTransport, apiDelete, apiGet, apiPatch, apiPost, inTransferCooldown, isPeerLinked, logActivity, messageForSelectedPeer, peerTransport, safeFetch, setAvatar, setInputValue, setStatusDot, syncLinksFromStatus, toast } from "./api.js";
import { loadPeers } from "./ws.js";
import { groupById, updateGroupHeader } from "./groups.js";
import { androidHas, closePairModal, renderPairQr, setNfcStatus, stopPairCamera } from "./pairing.js";
import { isAndroidApp, renderContacts, selectPeer, updatePeerStatus } from "./render.js";
import { isTorAddress, scrollMessagesToBottom } from "./messages.js";
import { renderMessages } from "./chat.js";
import { autoResize, saveMobileSession, setAndroidView } from "./ui.js";

export function contactVerified(hashId) {
  return !!state.trusted.find((p) => p.hash_id === hashId)?.verified;
}

export function setVerifiedMark(el, verified, name) {
  if (!el) return;
  el.classList.toggle("verified", verified);
  const label = verified
    ? `Verified: you checked ${name || "this contact"}'s keys`
    : `Not verified yet: tap to compare safety numbers with ${name || "this contact"}`;
  el.title = label;
  el.setAttribute("aria-label", label);
}

export function updateVerifiedMark(hashId) {
  const mark = $("#chat-peer-verified");
  if (!mark) return;
  const peer = !state.selectedGroup && state.trusted.find((p) => p.hash_id === hashId);
  mark.classList.toggle("hidden", !peer);
  if (peer) setVerifiedMark(mark, !!peer.verified, peer.name);
}

export function setPeerVerified(hashId, verified) {
  const peer = state.trusted.find((p) => p.hash_id === hashId);
  if (peer) peer.verified = verified;
  if (state.selectedPeer === hashId) updateVerifiedMark(hashId);
  if (state.editContactTarget === hashId) renderEditContactVerify(hashId);
}

export function renderEditContactVerify(hashId) {
  const verified = contactVerified(hashId);
  setVerifiedMark($("#edit-contact-verified"), verified);
  const text = $("#edit-contact-verify-text");
  if (text) text.textContent = verified ? "Verified" : "Not verified yet";
}

export function renderVerifyInfo(info) {
  const verified = !!info.verified;
  const status = $("#verify-status");
  if (status) {
    const peer = (state.trusted || []).find((p) => p.hash_id === state.verifyTarget);
    const them = peer?.name || "They";
    const back = peer?.verified_me
      ? ` ${them} verified you too: files and calls work both ways.`
      : ` Now ${them} has to verify you too (they get a prompt): until then they can't receive your files.`;
    const before = peer?.verified_me ? ` ${them} already verified you.` : "";
    status.textContent = !info.available
      ? "Connect with this contact once to see your safety number."
      : verified ? `✓ Verified: these are their real keys.${back}` : `Not verified yet.${before}`;
    status.classList.toggle("ok", verified);
  }
  const number = $("#verify-number");
  if (number) {
    number.innerHTML = info.available
      ? info.number.split(" ").map((g) => `<span>${escapeHtml(g)}</span>`).join("")
      : "—";
  }
  const qr = $("#verify-qr");
  if (qr) {
    qr.classList.toggle("hidden", !info.available);
    if (info.available) renderPairQr(info.code, qr);
  }
  $("#verify-scan")?.classList.toggle(
    "hidden",
    !info.available || (!androidHas("scanQrCode") && !("BarcodeDetector" in window))
  );
  $("#verify-confirm")?.classList.toggle("hidden", !info.available || verified);
  $("#verify-remove")?.classList.toggle("hidden", !verified);
  setPeerVerified(state.verifyTarget, verified);
}

/** Ask the user to verify a contact (one prompt per contact per session
 *  unless ``force``: something of theirs was just refused). */
export async function promptVerify(hashId, message, { force = false } = {}) {
  if (!hashId) return;
  state.verifyPrompted ||= new Set();
  if (!force && state.verifyPrompted.has(hashId)) return;
  state.verifyPrompted.add(hashId);
  if (await ask(message, { ok: "Verify now", cancel: "Later" })) openVerify(hashId);
}

/** Before sending files (or a folder) to a contact: files are refused unless
 *  they have verified *you*. Says so once, and offers to verify now. True to
 *  go ahead with the send. */
export async function readyToSend(hashId) {
  const peer = (state.trusted || []).find((p) => p.hash_id === hashId);
  if (!peer || peer.verified_me) return true;
  state.sendWarned ||= new Set();
  if (state.sendWarned.has(hashId)) return true;
  state.sendWarned.add(hashId);
  const name = peer.name || "This contact";
  const verifyNow = await ask(
    `${name} hasn't verified you yet, so their Airgap will refuse files from you.\n\n`
    + (peer.verified
      ? `Ask ${name} to tap the shield next to your name and compare safety numbers.`
      : `Verify ${name} now (compare safety numbers): they then get a prompt to verify you back.`),
    { ok: peer.verified ? "Show numbers" : "Verify now", cancel: "Send anyway" },
  );
  if (verifyNow) {
    openVerify(hashId);
    return false;
  }
  return true;
}

export async function openVerify(hashId) {
  const peer = state.trusted.find((p) => p.hash_id === hashId);
  if (!peer) return;
  state.verifyTarget = hashId;
  const nameEl = $("#verify-name");
  if (nameEl) nameEl.textContent = peer.name || hashId.slice(0, 8);
  renderVerifyInfo({ available: false, verified: !!peer.verified });
  openModal($("#verify-modal"));
  const { ok, data } = await apiGet(
    `/api/trusted/${encodeURIComponent(hashId)}/safety`, { fallback: null }
  );
  if (ok && data && state.verifyTarget === hashId) renderVerifyInfo(data);
}

export function closeVerify() {
  stopPairCamera();
  state.verifyTarget = null;
  closeModal($("#verify-modal"));
}

export async function postVerify(body) {
  const hashId = state.verifyTarget;
  if (!hashId) return;
  const { ok, data } = await apiPost(
    `/api/trusted/${encodeURIComponent(hashId)}/verify`, body, { silent: true }
  );
  if (!ok) {
    toast(data?.error || "Could not verify", "error");
    return;
  }
  if (state.verifyTarget === hashId) renderVerifyInfo(data);
  else setPeerVerified(hashId, !!data.verified);
  if (data.verified) toast(`${state.trusted.find((p) => p.hash_id === hashId)?.name || "Contact"} is verified`);
}

export function submitVerifyCode(code) {
  if (!state.verifyTarget) {
    toast("Open the contact's Verify screen first, then scan their code", "error");
    return;
  }
  postVerify({ code });
}

export async function confirmVerify() {
  const name = $("#verify-name")?.textContent || "this contact";
  if (!(await ask(`Only confirm if every digit matches the number on ${name}'s phone.`, { ok: "They match" }))) return;
  postVerify({ confirm: true });
}

export async function deleteTrusted(hashId, name) {
  if (!(await ask(`Remove ${name} from trusted contacts?\n\nYour chat with them is kept for 24 hours: add them back before then and it carries on. After 24 hours it is deleted for good.`, { ok: "Remove", danger: true }))) return;
  closeContactMenu();
  state.trusted = state.trusted.filter((p) => p.hash_id !== hashId);
  delete state.links[hashId];
  delete state.linkMetrics[hashId];
  if (state.selectedPeer === hashId) {
    state.selectedPeer = null;
    state.selectedName = null;
    state.messageCache = [];
    $("#chat-active")?.classList.add("hidden");
    $("#chat-empty")?.classList.remove("hidden");
    if (isAndroidApp()) setAndroidView("sidebar", { skipHistory: true });
    saveMobileSession();
  }
  renderContacts();
  const { ok } = await apiDelete(`/api/trusted/${encodeURIComponent(hashId)}`);
  if (!ok) {
    toast("Failed to remove contact", "error");
    loadPeers();
    return;
  }
  toast("Contact removed");
  loadPeers();
}

// Delete one chat (a contact's or a group's) from this device.
export function openDeleteChat(chatId, name) {
  closeContactMenu();
  if (!chatId) return;
  const isGroup = !!groupById(chatId);
  state.deleteChatTarget = { chatId, isGroup };
  const text = $("#delete-chat-text");
  if (text) {
    text.textContent = `Delete every message in your chat with “${name || chatId.slice(0, 8)}” from this device? `
      + (isGroup ? "The other members keep theirs." : "They keep their copy.");
  }
  const files = $("#delete-chat-files");
  if (files) files.checked = false;
  openModal($("#delete-chat-modal"));
}

export async function submitDeleteChat() {
  const target = state.deleteChatTarget;
  closeModal($("#delete-chat-modal"));
  if (!target) return;
  const { ok, data } = await apiPost("/api/chats/delete", {
    [target.isGroup ? "group" : "peer"]: target.chatId,
    delete_files: !!$("#delete-chat-files")?.checked,
  });
  if (!ok) {
    toast(data?.error || "Could not delete the chat", "error");
    return;
  }
  toast(data?.deleted ? `Chat deleted (${data.deleted} message${data.deleted === 1 ? "" : "s"})` : "Chat was already empty");
  if (state.selectedPeer === target.chatId) {
    state.messageCache = [];
    renderMessages([], { scrollToBottom: true });
  }
}

export function openEditContact(hashId) {
  closeContactMenu();
  const peer = state.trusted.find((p) => p.hash_id === hashId);
  if (!peer) {
    toast("Only trusted contacts can be edited — trust or pair first", "error");
    return;
  }
  state.editContactTarget = hashId;
  setInputValue("edit-contact-name", peer.name || "");
  setInputValue("edit-contact-host", peer.tcp_host || "");
  setInputValue("edit-contact-port", String(peer.tcp_port || 7825));
  state.editContactOnion = peer.onion || "";
  setInputValue("edit-contact-onion", state.editContactOnion);
  const alts = (peer.alt_hosts || []).filter(Boolean);
  const altEl = $("#edit-contact-alts");
  if (altEl) {
    altEl.textContent = alts.length ? `Also tried: ${alts.join(", ")}` : "";
    altEl.classList.toggle("hidden", !alts.length);
  }
  renderEditContactVerify(hashId);
  const checkEl = $("#edit-contact-check-result");
  if (checkEl) { checkEl.innerHTML = ""; checkEl.classList.add("hidden"); }
  const adv = $("#edit-contact-modal details");
  if (adv) adv.open = !!(peer.wan_host || peer.connection_mode === "wan");
  openModal($("#edit-contact-modal"));
  setTimeout(() => $("#edit-contact-name")?.focus(), 50);
}

export function closeEditContact() {
  state.editContactTarget = null;
  closeModal($("#edit-contact-modal"));
}

export async function saveEditContact() {
  const hashId = state.editContactTarget;
  if (!hashId) return;
  const name = ($("#edit-contact-name")?.value || "").trim();
  const port = parseInt($("#edit-contact-port")?.value || "7825", 10);
  if (!name) {
    toast("Name cannot be empty", "error");
    return;
  }
  if (!(port >= 1 && port <= 65535)) {
    toast("Port must be between 1 and 65535", "error");
    return;
  }
  const body = {
    name,
    tcp_host: ($("#edit-contact-host")?.value || "").trim(),
    tcp_port: port,
  };
  const onion = ($("#edit-contact-onion")?.value || "").trim();
  // (Only when you changed it: the app may have learnt a newer one meanwhile.)
  if (onion !== (state.editContactOnion || "")) body.onion = onion;
  const { ok, data } = await apiPatch(`/api/trusted/${encodeURIComponent(hashId)}`, body, { silent: true });
  if (!ok) {
    toast(data?.error || "Could not save contact", "error");
    return;
  }
  toast("Contact saved");
  closeEditContact();
  if (state.selectedPeer === hashId) {
    state.selectedName = name;
    const nameEl = $("#chat-peer-name");
    if (nameEl) nameEl.textContent = name;
    setAvatar($("#peer-avatar"), name, hashId);
  }
  await loadPeers();
}

export async function renameContact(hashId, currentName) {
  closeContactMenu();
  const name = (await ask("Rename contact:", { input: currentName, ok: "Save" }));
  if (!name || name.trim() === currentName) return;
  const { ok } = await apiPatch(`/api/trusted/${encodeURIComponent(hashId)}`, {
    name: name.trim(),
  });
  if (!ok) {
    toast("Rename failed", "error");
    return;
  }
  toast("Contact renamed");
  if (state.selectedPeer === hashId) {
    state.selectedName = name.trim();
    $("#chat-peer-name").textContent = name.trim();
  }
  loadPeers();
}

export async function blockContact(hashId, name) {
  closeContactMenu();
  if (!(await ask(`Block ${name}? They cannot message you until unblocked.`, { ok: "Block", danger: true }))) return;
  const { ok } = await apiPatch(`/api/trusted/${encodeURIComponent(hashId)}`, {
    blocked: true,
  });
  if (!ok) {
    toast("Block failed", "error");
    return;
  }
  delete state.links[hashId];
  delete state.linkMetrics[hashId];
  toast(`${name} blocked`);
  loadPeers();
}

export function applyClockVisibility() {
  const show = state.settings.show_clock !== false;
  // (The row stays: the settings cog lives there, left of the clock.)
  $("#header-clock")?.classList.toggle("hidden", !show);
}

export function closeContactMenu() {
  const menu = $("#contact-menu");
  if (!menu) return;
  menu.classList.add("hidden");
  menu.setAttribute("aria-hidden", "true");
  state.contactMenuTarget = null;
}

export function positionContactMenu(menu, anchor) {
  const margin = 8;
  menu.classList.remove("hidden");
  menu.setAttribute("aria-hidden", "false");
  const rect = anchor.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  const viewH = window.innerHeight;
  const viewW = window.innerWidth;
  let top = rect.bottom + 4;
  let left = Math.max(margin, rect.right - menuRect.width);
  if (left + menuRect.width > viewW - margin) {
    left = Math.max(margin, viewW - menuRect.width - margin);
  }
  if (top + menuRect.height > viewH - margin) {
    const above = rect.top - menuRect.height - 4;
    top = above >= margin ? above : Math.max(margin, viewH - menuRect.height - margin);
  }
  menu.style.top = `${top}px`;
  menu.style.left = `${left}px`;
}

export function openContactMenu(hashId, name, anchor) {
  const menu = $("#contact-menu");
  if (!menu) return;
  state.contactMenuTarget = { hashId, name };
  const peer = state.trusted.find((p) => p.hash_id === hashId);
  const blockBtn = menu.querySelector('[data-action="block"]');
  if (blockBtn) {
    blockBtn.textContent = peer?.blocked ? "Unblock contact" : "Block contact";
  }
  positionContactMenu(menu, anchor);
}

export async function pingPeer(hashId) {
  const { ok, data } = await apiPost("/api/ping", { hash_id: hashId });
  if (!ok) {
    toast("Ping failed", "error");
    return;
  }
  const parts = [];
  if (data?.rtt_ms != null) parts.push(`${Math.round(data.rtt_ms)} ms`);
  if (data?.link_quality_pct != null) parts.push(`${data.link_quality_pct}% link`);
  toast(parts.length ? `Ping: ${parts.join(" · ")}` : "Ping sent");
  loadPeers();
}

export function messagesEqual(a, b) {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i].id !== b[i].id) return false;
    if (a[i].status !== b[i].status) return false;
    if (a[i].metadata?.state !== b[i].metadata?.state) return false;
    if (a[i].metadata?.offset !== b[i].metadata?.offset) return false;
  }
  return true;
}

export async function loadMessages() {
  if (!state.selectedPeer) return;
  // Only the newest request may render: an older, slower response must not
  // replace messages that arrived since (or another chat's messages).
  const seq = (state.loadSeq = (state.loadSeq || 0) + 1);
  const startedAt = Date.now();
  const filter = state.selectedGroup
    ? `group=${encodeURIComponent(state.selectedGroup)}`
    : `peer=${encodeURIComponent(state.selectedPeer)}`;
  const { ok, data } = await apiGet(`/api/messages?limit=1000&${filter}`, { fallback: [] });
  if (!ok || seq !== state.loadSeq) return;
  const msgs = data || [];
  const filtered = msgs.filter((m) => messageForSelectedPeer(m));
  const have = new Set(filtered.map((m) => m.id));
  // Keep messages pushed over the WebSocket while this request was in flight.
  for (const m of state.messageCache) {
    const arrived = state.wsArrivals?.get(m.id) || 0;
    if (!have.has(m.id) && arrived >= startedAt && messageForSelectedPeer(m)) filtered.push(m);
  }
  filtered.forEach((m) => syncTransferStateFromMessage(m));
  state.seenMsgIds = state.seenMsgIds || new Set();
  filtered.forEach((m) => state.seenMsgIds.add(m.id));
  if (!messagesEqual(filtered, state.messageCache)) {
    // (Opening a chat pins it to the bottom; a refresh keeps your place.)
    renderMessages(filtered, { preserveScroll: true });
  }
}

export async function announceTransport(transport) {
  const btn = transport === "tcp" ? $("#btn-announce-tcp") : $("#btn-announce-serial");
  const status = state.transportStatus?.[transport];
  if (btn?.disabled || status && !status.active) {
    const hint = transport === "serial"
      ? "Serial port not open — check Settings → Serial (serial on, the right port, the same baud rate on both)"
      : "TCP transport unavailable — restart the node";
    toast(hint);
    return;
  }
  const { ok, data } = await safeFetch(
    `/api/announce?transport=${encodeURIComponent(transport)}`,
    { method: "POST" },
    { fallback: {} }
  );
  if (!ok) {
    toast(data?.error || `Announce ${transport.toUpperCase()} failed`, "error");
    return;
  }
  const bursts = data.bursts || 3;
  if (transport === "serial") {
    // The radio never shows new devices (privacy): it only calls contacts.
    const contacts = (state.trusted || []).filter((p) => !p.blocked).length;
    toast(contacts
      ? "Radio beacon sent: your contacts in range answer and connect by themselves. "
        + "(The radio never shows new devices: only contacts connect over it.)"
      : "Radio beacon sent, but you have no contacts yet: the radio only connects contacts. "
        + "Pair first (Pair, or Add Contact with their hash ID), then the two connect over the radio by themselves.");
  } else {
    toast(`Announced on ${transport.toUpperCase()} (${bursts}× burst)`);
  }
  logActivity(`Announced on ${transport}`);
  setTimeout(loadPeers, 800);
  setTimeout(loadPeers, 2000);
  if (transport === "serial") setTimeout(loadPeers, 4000);
}

export function formatLatency(hashId) {
  const m = state.linkMetrics[hashId] || {};
  const link = (state._lastLinks || []).find((l) => l.hash_id === hashId);
  const rtt = m.rtt_ms ?? link?.rtt_ms;
  if (rtt != null) return `${Math.round(rtt)} ms`;
  return null;
}

export function updateChatTransportBadge(hashId, linked) {
  const badge = $("#chat-peer-transport");
  if (!badge) return;
  if (!linked || !hashId) {
    badge.classList.add("hidden");
    badge.setAttribute("aria-hidden", "true");
    return;
  }
  const transport = activeLinkTransport(hashId);
  const onTor = transport === "tcp" && isTorAddress(activeLinkForPeer(hashId)?.address);
  const label = transport === "serial" ? "SERIAL" : onTor ? "CONNECTING" : "DIRECT";
  badge.textContent = label;
  badge.title = onTor ? "Found over Tor, setting up a direct connection. Tor is only used to find each other: messages, files and calls wait for the direct connection."
    : transport === "serial" ? "Serial / radio link" : "Direct connection, no server in between";
  badge.className = `transport-badge header-badge ${onTor ? "connecting" : transport}`;
  badge.removeAttribute("aria-hidden");
}

export function refreshPeerStatus(hashId) {
  if (state.selectedGroup && hashId === state.selectedGroup) {
    updateGroupHeader();
    return;
  }
  updateVerifiedMark(hashId);
  const linked = isPeerLinked(hashId) || inTransferCooldown(hashId);
  const latency = formatLatency(hashId);
  updateChatTransportBadge(hashId, linked);
  if ((linked || inTransferCooldown(hashId)) && latency) {
    updatePeerStatus(latency);  // (the green dot says online; everything is encrypted)
    setStatusDot("status-dot online");
  } else if (linked || inTransferCooldown(hashId)) {
    updatePeerStatus("");
    setStatusDot("status-dot online");
  } else if (state.connectPending.has(hashId)) {
    updatePeerStatus("Connecting…");
    setStatusDot("status-dot pending");
  } else {
    updatePeerStatus("Offline — messages will be delivered when they're back");
    setStatusDot("status-dot");
  }
  const msgInput = $("#msg-input");
  const sendBtn = $("#send-btn");
  if (msgInput) msgInput.disabled = !hashId;
  if (sendBtn) sendBtn.disabled = !hashId;
}

export async function waitForHandshake(hashId, maxMs = 12000) {
  const deadline = Date.now() + maxMs;
  while (Date.now() < deadline) {
    if (isPeerLinked(hashId)) return true;
    const { ok, data } = await apiGet("/api/status", { fallback: {} });
    if (ok) {
      syncLinksFromStatus(data?.links || []);
      if (isPeerLinked(hashId)) return true;
    }
    await new Promise((r) => setTimeout(r, 400));
  }
  return isPeerLinked(hashId);
}

export async function connectPeer(hashId, force = false) {
  if (!hashId) return;
  if (isPeerLinked(hashId) && !force) {
    refreshPeerStatus(hashId);
    return;
  }
  if (state.connectPending.has(hashId)) {
    return state.connectPending.get(hashId);
  }
  const run = (async () => {
    if (state.selectedPeer === hashId) {
      updatePeerStatus("Handshaking…");
      setStatusDot("status-dot pending");
    }
    logActivity(`Connecting to ${hashId.slice(0, 12)}…`);
    const transport = peerTransport(hashId);
    const { ok, data } = await apiPost("/api/connect", {
      hash_id: hashId,
      transport,
      force,
    });
    if (!ok) {
      // Offline contacts are normal: messages queue and deliver later.
      if (state.selectedPeer === hashId) refreshPeerStatus(hashId);
      return data;
    }
    if (data?.handshake_complete) {
      state.links[hashId] = true;
      if (data.rtt_ms != null) {
        state.linkMetrics[hashId] = { rtt_ms: data.rtt_ms };
      }
      if (state.selectedPeer === hashId) refreshPeerStatus(hashId);
    } else if (data?.connected) {
      if (state.selectedPeer === hashId) {
        updatePeerStatus("Handshaking…");
        setStatusDot("status-dot pending");
      }
      const ready = await waitForHandshake(hashId);
      if (ready) {
        state.links[hashId] = true;
        data.handshake_complete = true;
        if (state.selectedPeer === hashId) refreshPeerStatus(hashId);
      } else if (state.selectedPeer === hashId) {
        refreshPeerStatus(hashId);
      }
    } else if (state.selectedPeer === hashId) {
      refreshPeerStatus(hashId);
    }
    return data;
  })();
  state.connectPending.set(hashId, run);
  try {
    return await run;
  } finally {
    state.connectPending.delete(hashId);
    if (state.selectedPeer === hashId) refreshPeerStatus(hashId);
  }
}

export async function disconnectPeer(hashId) {
  await apiPost("/api/disconnect", { hash_id: hashId }, { silent: true });
  delete state.links[hashId];
  delete state.linkMetrics[hashId];
  updatePeerStatus("Disconnected");
  toast("Disconnected");
  loadPeers();
}

export async function sendMessage() {
  const input = $("#msg-input");
  if (!input) return;
  const text = input.value.trim();
  if (!text || !state.selectedPeer) return;

  input.value = "";
  autoResize(input);
  scrollMessagesToBottom();  // what you send always shows at the bottom

  const sendBtn = $("#send-btn");
  if (sendBtn) sendBtn.disabled = true;
  if (state.selectedGroup) {
    const res = await apiPost(`/api/groups/${encodeURIComponent(state.selectedGroup)}/messages`, { text });
    if (sendBtn) sendBtn.disabled = false;
    if (!res.ok) {
      toast(res.data?.error || "Message not sent", "error");
      if (!input.value) input.value = text;
    }
    if (isAndroidApp()) requestAnimationFrame(() => input.focus());
    return;
  }
  const { ok } = await apiPost("/api/messages", {
    recipient_hash: state.selectedPeer,
    text,
    transport: activeLinkTransport(state.selectedPeer),
  });
  if (sendBtn) sendBtn.disabled = false;
  if (!ok) {
    toast("Message failed — reconnecting…", "error");
    if (!input.value) input.value = text;
    await connectPeer(state.selectedPeer, true);
  }
  if (isAndroidApp() && input) {
    requestAnimationFrame(() => input.focus());
  }
}

// Photos only (not screenshots or graphics, which JPEG would blur; not GIFs,
// which would lose their animation).
export const SHRINK_TYPES = /^image\/(jpeg|webp|heic|heif)$/i;
export const SHRINK_NAMES = /\.(jpe?g|webp|heic|heif)$/i;// Android often gives no type
export const PHOTO_MAX_SIDE = 2560;

/** A JPEG copy of a photo, at most PHOTO_MAX_SIDE on its longest side.
 *  Always re-encoded (even when not smaller): that leaves out all of the
 *  photo's metadata (GPS location, camera, time). A photo this device
 *  can't decode is sent as it is. */
export async function shrinkPhoto(file) {
  if (!SHRINK_TYPES.test(file.type || "") && !SHRINK_NAMES.test(file.name || "")) return file;
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, PHOTO_MAX_SIDE / Math.max(bitmap.width, bitmap.height));
    const w = Math.max(1, Math.round(bitmap.width * scale));
    const h = Math.max(1, Math.round(bitmap.height * scale));
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    canvas.getContext("2d").drawImage(bitmap, 0, 0, w, h);
    bitmap.close?.();
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
    if (!blob) return file;
    const name = `${file.name.replace(/\.[^.]+$/, "") || "photo"}.jpg`;
    return new File([blob], name, { type: "image/jpeg", lastModified: Date.now() });
  } catch {
    return file; // a format this device can't decode: send the original
  }
}

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {
  window.onAndroidNfcResult = (result) => {
    let r = {};
    try { r = typeof result === "string" ? JSON.parse(result) : result || {}; } catch (_) { r = {}; }
    if (r.error) {
      if (!state.nfcPaired) setNfcStatus(`NFC: ${r.error}`, "error");
      return;
    }
    state.nfcPaired = true;
    setNfcStatus(`Paired with ${r.name || "contact"} via NFC.`, "ok");
    toast(`Paired with ${r.name || "contact"} via NFC`);
    loadPeers();
    if (r.hash_id) {
      closePairModal();
      selectPeer(r.hash_id, r.name || r.hash_id.slice(0, 8));
    }
  };
}
