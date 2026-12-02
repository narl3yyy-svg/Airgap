/* Airgap Chat UI: Group chats. (Split from app.js; see main.js for the load order.) */
import { $, ask, closeModal, escapeHtml, hashColor, onLongPress, openModal, state } from "./core.js";
import { apiPost, clearUnread, isOutgoing, notifyUser, safeFetch, setAvatar, setInputValue, setSelectValue, toast, unreadCount } from "./api.js";
import { loadPeers, setPeerTab } from "./ws.js";
import { GROUP_ICON } from "./peers.js";
import { closeContactMenu, loadMessages, openDeleteChat, positionContactMenu } from "./contacts.js";
import { isAndroidApp, renderContacts, selectPeer, updatePeerStatus } from "./render.js";
import { stopSelecting } from "./messages.js";
import { closeChatSearch } from "./chat.js";
import { closeSidebarMobile, saveMobileSession, setAndroidView } from "./ui.js";

export function groupById(gid) {
  return (state.groups || []).find((g) => g.id === gid) || null;
}

export function memberName(gid, hashId) {
  if (isOutgoing(hashId)) return "You";
  const contact = state.trusted.find((p) => p.hash_id === hashId);
  if (contact) return contact.name;
  const m = groupById(gid)?.members?.find((x) => x.hash_id === hashId);
  return m?.name || hashId.slice(0, 8);
}

export function renderGroups() {
  const el = $("#contacts");
  const label = $("#contacts-label");
  if (!el) return;
  if (label) label.textContent = "Groups";
  const q = state.search.toLowerCase();
  const groups = (state.groups || []).filter((g) => !q || g.name.toLowerCase().includes(q));
  const newBtn = `<button type="button" class="action-btn group-new-btn" id="group-new">${GROUP_ICON} New group</button>`;
  if (!groups.length) {
    el.innerHTML = newBtn + `<div class="contacts-empty">No groups yet.<br>Create one with your trusted contacts.</div>`;
  } else {
    el.innerHTML = newBtn + groups.map((g) => {
      const active = state.selectedGroup === g.id ? " active" : "";
      const names = g.members.filter((m) => m.name !== "You").map((m) => m.name).join(", ");
      const unread = unreadCount(g.id);
      return `<div class="contact${active}" role="button" tabindex="0" data-group="${escapeHtml(g.id)}">
          <div class="avatar group-avatar" style="background:${hashColor(g.id)}22;color:${hashColor(g.id)};border-color:${hashColor(g.id)}44">${GROUP_ICON}</div>
          <div class="contact-info">
            <div class="contact-name">${escapeHtml(g.name)}${g.left ? '<span class="contact-request-tag">left</span>' : ""}</div>
            <div class="contact-preview"><span class="contact-endpoint">${g.members.length} members · ${escapeHtml(names)}</span></div>
          </div>
          <div class="contact-meta">${unread ? `<span class="unread-badge">${unread > 99 ? "99+" : unread}</span>` : ""}</div>
        </div>`;
    }).join("");
  }
  $("#group-new")?.addEventListener("click", () => openGroupModal(null));
  el.querySelectorAll("[data-group]").forEach((row) => {
    const open = () => { selectGroup(row.dataset.group); closeSidebarMobile(); };
    row.addEventListener("click", open);
    row.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(); }
    });
    onLongPress(row, () => openGroupMenu(row.dataset.group, row));
  });
}

export function openGroupMenu(gid, anchor) {
  const menu = $("#group-menu");
  if (!menu) return;
  closeContactMenu();
  menu.dataset.group = gid;
  positionContactMenu(menu, anchor);
}

export function closeGroupMenu() {
  const menu = $("#group-menu");
  if (!menu) return;
  menu.classList.add("hidden");
  menu.setAttribute("aria-hidden", "true");
}

export function updateGroupHeader() {
  const g = groupById(state.selectedGroup);
  if (!g) return;
  const nameEl = $("#chat-peer-name");
  if (nameEl) nameEl.textContent = g.name;
  const online = g.members.filter((m) => m.online).length;
  updatePeerStatus(g.left
    ? "You are no longer in this group"
    : `${g.members.length} members${online ? ` · ${online} online` : ""} · end-to-end encrypted`);
  const badge = $("#chat-peer-transport");
  badge?.classList.add("hidden");
  $("#chat-peer-verified")?.classList.add("hidden");
  const input = $("#msg-input");
  const sendBtn = $("#send-btn");
  if (input) {
    input.disabled = !!g.left;
    input.placeholder = g.left ? "You left this group" : "Message the group…";
  }
  if (sendBtn) sendBtn.disabled = !!g.left;
}

export function selectGroup(gid) {
  const g = groupById(gid);
  if (!g) return;
  stopSelecting(false);
  closeChatSearch();
  state.selectedPeer = gid;
  state.selectedGroup = gid;
  state.selectedName = g.name;
  state.stickBottom = true;
  state.selectedPeerShown = gid;
  clearUnread(gid);
  $("#chat-empty")?.classList.add("hidden");
  $("#chat-active")?.classList.remove("hidden");
  $("#chat-active")?.classList.add("group-chat");
  setAvatar($("#peer-avatar"), g.name, gid);
  updateGroupHeader();
  if (isAndroidApp()) setAndroidView("chat");
  else $("#msg-input")?.focus();
  renderContacts();
  state.messageCache = [];
  loadMessages();
  saveMobileSession();
}

export function onGroupUpdate(group) {
  if (!group?.id) return;
  const known = groupById(group.id);
  state.groups = [...(state.groups || []).filter((g) => g.id !== group.id), group]
    .sort((a, b) => a.name.localeCompare(b.name));
  if (!known && !group.is_owner) {
    notifyUser(group.name, `You were added to the group “${group.name}”`, { tag: `group-${group.id}` });
  } else if (known && !known.left && group.left && !group.is_owner) {
    toast(`You are no longer in “${group.name}”`);
  }
  if (state.selectedGroup === group.id) updateGroupHeader();
  renderContacts();
}

export function openGroupModal(gid) {
  const modal = $("#group-modal");
  if (!modal) return;
  const g = gid ? groupById(gid) : null;
  state.groupEditing = gid || null;
  const owner = !g || g.is_owner;
  $("#group-modal-title").textContent = !g ? "New group" : owner && !g.left ? "Edit group" : g.name;
  const nameInput = $("#group-name");
  nameInput.value = g ? g.name : "";
  nameInput.disabled = !owner || !!g?.left;
  const inGroup = new Set((g?.members || []).map((m) => m.hash_id));
  const list = $("#group-member-list");
  let rows;
  if (owner && !g?.left) {
    const contacts = state.trusted.filter((p) => !p.blocked);
    rows = contacts.map((p) => `<label class="group-member">
          <input type="checkbox" value="${escapeHtml(p.hash_id)}" ${inGroup.has(p.hash_id) ? "checked" : ""} />
          <span>${escapeHtml(p.name)}</span>
        </label>`).join("") || '<div class="contacts-empty">Trust someone first, then add them here.</div>';
  } else {
    rows = (g?.members || []).map((m) => `<div class="group-member">
          <span>${escapeHtml(m.name)}</span>
          <span class="member-note">${m.hash_id === g.owner ? "creator" : m.is_contact ? "contact" : ""}</span>
        </div>`).join("");
  }
  list.innerHTML = rows;
  $("#group-members-label").textContent = owner && !g?.left ? "Members" : `${g?.members?.length || 0} members`;
  $("#group-hint")?.classList.toggle("hidden", !(owner && !g?.left));
  const save = $("#group-save");
  save.textContent = !g ? "Create" : "Save";
  save.classList.toggle("hidden", !(owner && !g?.left));
  const leave = $("#group-leave");
  leave.classList.toggle("hidden", !g);
  leave.textContent = !g ? "" : g.left ? "Delete chat" : owner ? "Close group" : "Leave group";
  openModal(modal);
  if (!g) nameInput.focus();
}

export async function saveGroupModal() {
  const gid = state.groupEditing;
  const name = $("#group-name").value.trim();
  const picked = [...$("#group-member-list").querySelectorAll("input[type=checkbox]:checked")].map((i) => i.value);
  if (!name) {
    toast("Give the group a name", "error");
    return;
  }
  let res;
  if (!gid) {
    if (!picked.length) {
      toast("Pick at least one contact", "error");
      return;
    }
    res = await apiPost("/api/groups", { name, members: picked });
  } else {
    const g = groupById(gid);
    const current = new Set(g.members.map((m) => m.hash_id));
    const add = picked.filter((h) => !current.has(h));
    const remove = g.members.map((m) => m.hash_id)
      .filter((h) => !picked.includes(h) && h !== g.owner);
    res = await apiPost(`/api/groups/${encodeURIComponent(gid)}`, { name, add, remove });
  }
  if (!res.ok) {
    toast(res.data?.error || "Could not save the group", "error");
    return;
  }
  closeModal($("#group-modal"));
  onGroupUpdate(res.data);
  setPeerTab("groups");
  renderContacts();
  selectGroup(res.data.id);
}

export async function leaveGroupFromModal() {
  const g = groupById(state.groupEditing);
  if (!g) return;
  if (g.left) {
    if (!(await ask(`Delete the chat “${g.name}” from this device?`, { ok: "Delete", danger: true }))) return;
    const res = await safeFetch(`/api/groups/${encodeURIComponent(g.id)}`, { method: "DELETE" });
    if (!res.ok) return;
    state.groups = state.groups.filter((x) => x.id !== g.id);
    if (state.selectedGroup === g.id) {
      state.selectedGroup = null;
      state.selectedPeer = null;
      $("#chat-active")?.classList.add("hidden");
      $("#chat-active")?.classList.remove("group-chat");
      $("#chat-empty")?.classList.remove("hidden");
      if (isAndroidApp()) setAndroidView("sidebar");
    }
  } else {
    const what = g.is_owner ? "Close this group for everyone" : "Leave this group";
    if (!(await ask(`${what}?`, { ok: g.is_owner ? "Close group" : "Leave", danger: true }))) return;
    const res = await apiPost(`/api/groups/${encodeURIComponent(g.id)}/leave`, {});
    if (!res.ok) {
      toast(res.data?.error || "Could not leave", "error");
      return;
    }
    onGroupUpdate(res.data);
  }
  closeModal($("#group-modal"));
  renderContacts();
}

/* Incoming contact request: ask once, so pairing ends up mutual. */
export function showContactRequest(data) {
  const hashId = data?.hash_id;
  if (!hashId || state.trusted.some((t) => t.hash_id === hashId)) return;
  state.requestQueue = state.requestQueue || [];
  if (state.requestCurrent === hashId || state.requestQueue.some((r) => r.hash_id === hashId)) return;
  // Dismissed with Back: re-ask on the next real request event, not every poll.
  if (state.requestDismissed?.has(hashId) && !data._event) return;
  state.requestDismissed?.delete(hashId);
  state.requestQueue.push(data);
  if (!state.requestCurrent) nextContactRequest();
}

// A contact trusted another way (pairing, QR) while its prompt was open or
// queued: the question is answered, so don't leave it covering the app.
export function dropAnsweredRequests() {
  const trusted = (h) => state.trusted.some((t) => t.hash_id === h);
  state.requestQueue = (state.requestQueue || []).filter((r) => !trusted(r.hash_id));
  if (state.requestCurrent && trusted(state.requestCurrent)) nextContactRequest();
}

export function nextContactRequest() {
  const modal = $("#request-modal");
  const next = (state.requestQueue || []).shift();
  state.requestCurrent = next?.hash_id || null;
  if (!next || !modal) {
    closeModal(modal);
    return;
  }
  const name = next.name || next.hash_id.slice(0, 8);
  $("#request-text").textContent = `${name} added you as a contact. Add them back?`;
  $("#request-hash").textContent = `ID ${next.hash_id}`;
  openModal(modal);
}

// Back gesture: close the prompt without declining; it comes back later.
export function dismissContactRequest() {
  const hashId = state.requestCurrent;
  closeModal($("#request-modal"));
  state.requestCurrent = null;
  state.requestQueue = [];
  if (hashId) (state.requestDismissed = state.requestDismissed || new Set()).add(hashId);
}

export async function answerContactRequest(accept) {
  const hashId = state.requestCurrent;
  if (!hashId) return closeModal($("#request-modal"));
  if (accept) {
    await trustPeer(hashId);
  } else {
    await apiPost(`/api/contact-requests/${encodeURIComponent(hashId)}/decline`, {}, { silent: true });
    state.peers = state.peers.filter((p) => p.hash_id !== hashId);
    renderContacts();
  }
  nextContactRequest();
}

export async function trustPeer(hashId) {
  const discovered = state.peers.find((p) => p.hash_id === hashId);
  const { ok, data } = await apiPost("/api/trusted", {
    hash_id: hashId,
    transport: discovered?.transport || "tcp",
    tcp_host: discovered?.tcp_host || "",
    tcp_port: discovered?.tcp_port || 7825,
    public_key: discovered?.public_key || "",
  });
  if (!ok) {
    toast(data?.error || "Failed to trust peer", "error");
    return;
  }
  toast("Peer trusted");
  state.peers = state.peers.filter((p) => p.hash_id !== hashId);
  loadPeers();
}

export function resetAddContactForm() {
  setInputValue("add-contact-hash", "");
  setInputValue("add-contact-name", "");
  setSelectValue("add-contact-transport", "tcp");
  setInputValue("add-contact-host", "");
  setInputValue("add-contact-port", "7825");
  setInputValue("add-contact-onion", "");
}

export function openAddContactModal() {
  resetAddContactForm();
  const modal = $("#add-contact-modal");
  openModal(modal);
  $("#add-contact-hash")?.focus();
}

export function closeAddContactModal() {
  const modal = $("#add-contact-modal");
  closeModal(modal);
  resetAddContactForm();
}

export async function findByIp() {
  const input = $("#find-ip-input");
  const target = (input?.value || "").trim();
  if (!target) {
    toast("Enter the other device's IP address", "error");
    return;
  }
  const btn = $("#find-ip-btn");
  if (btn) btn.disabled = true;
  try {
    const { ok, data } = await apiPost(
      `/api/announce?target=${encodeURIComponent(target)}`, {}, { silent: true }
    );
    if (!ok) {
      toast(data?.error || "Could not reach that address", "error");
      return;
    }
    toast(`Sent a hello to ${target} — looking for a reply…`);
    const found = await waitForDiscoveredAt(target, 6000);
    if (found) {
      closeAddContactModal();
      state.peerTab = "discovered";
      document.querySelectorAll(".peer-tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === "discovered"));
      renderContacts();
      toast(`Found ${found.name} — tap Trust to add them`);
    } else {
      toast(`No reply from ${target}. Is Airgap open there, on the same VPN, with UDP 7826 allowed?`, "error");
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function waitForDiscoveredAt(ip, maxMs) {
  const deadline = Date.now() + maxMs;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 700));
    await loadPeers();
    const all = [...state.peers, ...state.trusted];
    const hit = all.find((p) => (p.tcp_host === ip) || (p.address || "").startsWith(`${ip}:`));
    if (hit) return hit;
  }
  return null;
}

export async function saveManualContact() {
  const hashId = ($("#add-contact-hash")?.value || "").trim().toLowerCase();
  const name = ($("#add-contact-name")?.value || "").trim() || "Peer";
  const transport = $("#add-contact-transport")?.value || "tcp";
  const tcpHost = ($("#add-contact-host")?.value || "").trim();
  const tcpPort = parseInt($("#add-contact-port")?.value || "7825", 10);
  const onion = ($("#add-contact-onion")?.value || "").trim();
  if (!/^[0-9a-f]{32}$/.test(hashId)) {
    toast("Hash ID must be exactly 32 hex characters");
    return;
  }
  const saveBtn = $("#add-contact-save");
  const saveBtnLabel = saveBtn?.textContent || "Add & trust";
  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.textContent = "Adding…";
  }
  try {
    const { ok, data } = await apiPost("/api/trusted", {
      hash_id: hashId,
      name,
      transport,
      tcp_host: tcpHost,
      tcp_port: tcpPort,
      onion,
    });
    if (!ok) {
      toast(data?.error || "Failed to add contact", "error");
      return;
    }
    closeAddContactModal();
    state.peerTab = "trusted";
    document.querySelectorAll(".peer-tab").forEach((t) => {
      t.classList.toggle("active", t.dataset.tab === "trusted");
    });
    toast(`Added ${name}`);
    await loadPeers();
    selectPeer(hashId, name);
  } finally {
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.textContent = saveBtnLabel;
    }
  }
}

/* ── Pairing (QR code / link / NFC) ── */
export function androidBridge() {
  return window.AirgapAndroid || null;
}

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  $("#group-menu")?.addEventListener("click", (ev) => {
    const item = ev.target.closest("[data-action]");
    const gid = $("#group-menu")?.dataset.group || "";
    if (!item || !gid) return;
    closeGroupMenu();
    if (item.dataset.action === "group-info") openGroupModal(gid);
    else if (item.dataset.action === "delete-chat") openDeleteChat(gid, groupById(gid)?.name || "");
  });
  document.addEventListener("click", (ev) => {
    if (!ev.target.closest?.("#group-menu")) closeGroupMenu();
  });
}
