/* Airgap Chat UI: The folder picker and remaining wiring. (Split from app.js; see main.js for the load order.) */
import { $, ask, closeModal, escapeHtml, onLongPress, openModal, setupModalClose, state, writeClipboard } from "./core.js";
import { openMessageSheet } from "./messages.js";
import { apiDelete, apiGet, apiPatch, apiPost, fetchStatus, formatBytes, loadUnreadState, safeFetch, toast } from "./api.js";
import { loadPeers } from "./ws.js";
import { copyMyOnion, newTorAddress } from "./peers.js";
import { answerContactRequest, groupById, leaveGroupFromModal, saveGroupModal } from "./groups.js";
import { blockContact, closeContactMenu, deleteTrusted, openDeleteChat, openEditContact, openVerify } from "./contacts.js";
import { openFolderSendPicker, preparing, sendFolderToPeer } from "./transfers.js";
import { copyMessageText, deleteSettingsFolder, isAndroidApp, renderContacts, renderNetworkGraph, saveSettings, stopNetworkAnimation } from "./render.js";
import { resetMediaZoom, saveTransferFile, setMediaZoom } from "./chat.js";
import { openSyncModal, peerName } from "./sync.js";
import { cancelTransfer, closeMediaLightbox, openMediaGallery, openMediaLightbox, pruneTerminalTransfers, renderMediaGallery } from "./media.js";
import { settingsPayload } from "./events.js";
import { androidNetworkState } from "./init.js";

// ── Folder picker (our own: works the same on a PC and a phone) ──

export const FOLDER_ICON = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M10 4H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-8l-2-2z"/></svg>';
export const FILE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>';

/** What the picker is for: its title and its button. */
export function folderPickerLabels(target) {
  if (target === "folder-send") {
    const who = state.folderSendTarget?.peerName || "your contact";
    return [`Send a folder to ${who}`, "Send this folder"];
  }
  if (target === "sync-new-path") return ["Choose the folder to sync", "Use this folder"];
  if (String(target || "").startsWith("sync-accept-")) {
    return ["Where should the synced folder go?", "Put it here"];
  }
  return ["Choose a folder", "Use this folder"];
}

export function openFolderPicker(target, start = null) {
  state.folderTarget = target;
  const [title, button] = folderPickerLabels(target);
  $("#folder-title").textContent = title;
  $("#folder-select").textContent = button;
  hideNewFolderRow();
  const current = target && !String(target).startsWith("folder-") ? $(`#${target}`)?.value : "";
  browseFolder(start || current || null);
  openModal($("#folder-modal"));
}

/** Breadcrumbs from the picker's top folder (Home) down to ``path``. */
export function folderCrumbs(path, home) {
  const sep = path.includes("\\") && !path.includes("/") ? "\\" : "/";
  const trim = (p) => p.replace(/[\\/]+$/, "");
  const base = home && (trim(path) === trim(home) || path.startsWith(trim(home) + sep)) ? trim(home) : "";
  const crumbs = [];
  if (base) crumbs.push({ name: isAndroidApp() ? (base.split(/[\\/]/).pop() || "Storage") : "Home", path: base });
  const rest = (base ? path.slice(base.length) : path).split(/[\\/]+/).filter(Boolean);
  let acc = base || (path.startsWith("/") ? "" : "");
  for (const part of rest) {
    acc = acc ? `${acc}${sep}${part}` : (path.startsWith("/") ? `/${part}` : part);
    crumbs.push({ name: part, path: acc });
  }
  return crumbs;
}

export async function browseFolder(path) {
  const params = new URLSearchParams();
  if (path) params.set("path", path);
  const qs = params.toString();
  const url = qs ? `/api/browse?${qs}` : "/api/browse";
  const { ok, data } = await apiGet(url, { fallback: {} });
  if (!ok || !data?.path) {
    toast("Could not open that folder", "error");
    return;
  }
  state.folderPath = data.path;
  state.folderHome = data.home || "";
  const list = $("#folder-list");
  const chosen = $("#folder-crumb");
  const crumbsEl = $("#folder-crumbs");
  if (!list) return;
  if (chosen) chosen.textContent = data.path;
  const atTop = !data.parent || data.parent === data.path
    || (data.home && data.path.replace(/[\\/]+$/, "") === data.home.replace(/[\\/]+$/, ""));
  const up = $("#folder-up");
  if (up) {
    up.disabled = !!atTop;
    up.dataset.path = atTop ? "" : data.parent;
  }
  if (crumbsEl) {
    const crumbs = folderCrumbs(data.path, data.home);
    crumbsEl.innerHTML = crumbs.map((c, i) => (i === crumbs.length - 1
      ? `<span class="picker-crumb current">${escapeHtml(c.name)}</span>`
      : `<button type="button" class="picker-crumb" data-path="${escapeHtml(c.path)}">${escapeHtml(c.name)}</button><span class="picker-crumb-sep" aria-hidden="true">›</span>`
    )).join("");
    crumbsEl.scrollLeft = crumbsEl.scrollWidth;
  }
  const entries = data.entries || [];
  const dirs = entries.filter((e) => e.type === "dir");
  const files = entries.filter((e) => e.type !== "dir");
  let html = dirs.map((e) => `<button type="button" class="picker-row dir" role="listitem" data-path="${escapeHtml(e.path)}">
        <span class="picker-icon">${FOLDER_ICON}</span><span class="picker-name">${escapeHtml(e.name)}</span>
        <span class="picker-chevron" aria-hidden="true">›</span></button>`).join("");
  html += files.slice(0, 50).map((e) => `<div class="picker-row file" role="listitem">
        <span class="picker-icon">${FILE_ICON}</span><span class="picker-name">${escapeHtml(e.name)}</span></div>`).join("");
  if (!entries.length) html = '<div class="picker-empty">This folder is empty</div>';
  else if (!dirs.length) html = '<div class="picker-empty small">No folders here</div>' + html;
  list.innerHTML = html;
  list.scrollTop = 0;
}

export function hideNewFolderRow() {
  $("#folder-new-row")?.classList.add("hidden");
  $("#folder-new")?.classList.remove("hidden");
}
// Why a contact on another network isn't on the fast (direct) path.
export function speedHtml(sp) {
  if (!sp) return "";
  const yn = (v) => (v ? "yes" : "no");
  const tips = (sp.tips || []).map((t) => `<li>${escapeHtml(t)}</li>`).join("");
  return `<p><strong>Speed:</strong> ${escapeHtml(sp.reason || "")}</p>` +
    `<p class="muted">Public address here: ${yn(sp.my_public)} · on their side: ${yn(sp.their_public)}` +
    ` · IPv6 here: ${yn(sp.my_ipv6)}` +
    (sp.symmetric_nat ? " · symmetric NAT here (hard: a new port for every destination)"
      : sp.nat === "easy" ? " · NAT here: easy (keeps its port)"
      : sp.nat === "unknown" ? " · NAT here: unknown (only one STUN server answered)" : "") +
    `</p>` +
    (tips ? `<ul>${tips}</ul>` : "");
}

export function startInterval(fn, ms) {
  const id = setInterval(fn, ms);
  state.timers.push(id);
  return id;
}

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  $("#folder-list")?.addEventListener("click", (e) => {
    const row = e.target.closest(".picker-row.dir");
    if (row) browseFolder(row.dataset.path);
  });
  $("#folder-crumbs")?.addEventListener("click", (e) => {
    const crumb = e.target.closest("button.picker-crumb");
    if (crumb) browseFolder(crumb.dataset.path);
  });
  $("#folder-up")?.addEventListener("click", () => {
    const up = $("#folder-up").dataset.path;
    if (up) browseFolder(up);
  });
  $("#folder-new")?.addEventListener("click", () => {
    $("#folder-new")?.classList.add("hidden");
    $("#folder-new-row")?.classList.remove("hidden");
    const input = $("#folder-new-name");
    if (input) {
      input.value = "";
      input.focus();
    }
  });
  $("#folder-new-cancel")?.addEventListener("click", hideNewFolderRow);
  $("#folder-new-row")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = ($("#folder-new-name")?.value || "").trim();
    if (!name || !state.folderPath) return;
    const { ok, data } = await apiPost("/api/browse/mkdir", { parent: state.folderPath, name }, { silent: true });
    if (!ok) {
      toast(data?.error || "Couldn't make the folder", "error");
      return;
    }
    hideNewFolderRow();
    await browseFolder(data.path);  // (into the new folder: ready to pick)
  });
  $("#folder-close")?.addEventListener("click", () => closeModal($("#folder-modal")));

  $("#messages")?.addEventListener("click", async (e) => {
    const verifyBtn = e.target.closest("[data-verify-peer]");
    if (verifyBtn) {
      e.stopPropagation();
      openVerify(verifyBtn.dataset.verifyPeer);
      return;
    }
    const dl = e.target.closest("[data-download-transfer]");
    if (dl && !dl.disabled) {
      e.stopPropagation();
      dl.disabled = true;
      const { ok, data } = await apiPost(`/api/transfers/${encodeURIComponent(dl.dataset.downloadTransfer)}/download`, {});
      if (!ok) {
        dl.disabled = false;
        toast(data?.error || "Could not start the download", "error");
      }
      return;
    }
    const stop = e.target.closest("[data-cancel-preparing]");
    if (stop) {
      e.stopPropagation();
      preparing.get(stop.dataset.cancelPreparing)?.xhr?.abort();
      return;
    }
    const btn = e.target.closest("[data-cancel-transfer]");
    if (!btn || btn.disabled) return;
    e.stopPropagation();
    btn.disabled = true;
    cancelTransfer(btn.dataset.cancelTransfer).finally(() => { btn.disabled = false; });
  });

  $("#settings-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    await saveSettings(settingsPayload("set"), false);
  });

  $("#setup-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const port = parseInt($("#setup-web-port")?.value || "9876", 10);
    await saveSettings(settingsPayload("setup"), true);
    if (String(port) !== location.port) {
      toast(`Restart with --port ${port} to apply new HTTPS port`);
    }
  });

  $("#group-save")?.addEventListener("click", saveGroupModal);
  $("#group-cancel")?.addEventListener("click", () => closeModal($("#group-modal")));
  $("#group-leave")?.addEventListener("click", leaveGroupFromModal);
  setupModalClose($("#group-modal"));
  $("#request-accept")?.addEventListener("click", () => answerContactRequest(true));
  $("#request-decline")?.addEventListener("click", () => answerContactRequest(false));

  document.querySelectorAll(".peer-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.peerTabChosen = true;
      state.peerTab = tab.dataset.tab;
      document.querySelectorAll(".peer-tab").forEach((t) => t.classList.toggle("active", t === tab));
      renderContacts();
    });
  });

  $("#stat-version")?.addEventListener("click", async () => {
    const { ok, data } = await apiGet("/api/release-notes", { fallback: { notes: "" } });
    if (!ok) {
      toast("Could not load release notes", "error");
      return;
    }
    $("#release-notes-body").textContent = data?.notes || "";
    $("#release-modal").classList.add("open");
  });

  document.querySelectorAll("[data-update-box]").forEach(wireUpdateBox);
  startInterval(pruneTerminalTransfers, 60_000);  // (memory: see media.js)

  $("#btn-update-restart")?.addEventListener("click", async (e) => {
    e.target.disabled = true;
    await apiPost("/api/relaunch", {}, { silent: true });
    toast("Restarting into the new version…");
    setTimeout(() => location.reload(), 6000);
  });

  $("#btn-restart")?.addEventListener("click", async () => {
    if (!(await ask("Restart Airgap?", { ok: "Restart" }))) return;
    await apiPost("/api/restart", {}, { silent: true });
    toast("Restarting…");
    setTimeout(() => location.reload(), 3000);
  });

  document.addEventListener("click", (e) => {
    const deleteFolderBtn = e.target.closest("[data-folder-delete]");
    if (deleteFolderBtn) {
      deleteSettingsFolder(deleteFolderBtn.dataset.folderDelete);
      return;
    }

    const browseBtn = e.target.closest("[data-browse]");
    if (browseBtn) {
      e.preventDefault();
      openFolderPicker(browseBtn.dataset.browse);
      return;
    }
    if (!e.target.closest("#contact-menu")) closeContactMenu();
  });

  $("#contact-menu")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn || !state.contactMenuTarget) return;
    const { hashId, name } = state.contactMenuTarget;
    const peer = state.trusted.find((p) => p.hash_id === hashId);
    switch (btn.dataset.action) {
      case "copy-hash":
        closeContactMenu();
        await copyMessageText(hashId);
        break;
      case "send-folder":
        closeContactMenu();
        openFolderSendPicker(hashId, name);
        break;
      case "clear-chat":
        openDeleteChat(hashId, name);
        break;
      case "edit":
      case "rename":
        openEditContact(hashId);
        break;
      case "block":
        if (peer?.blocked) {
          closeContactMenu();
          const { ok } = await apiPatch(`/api/trusted/${encodeURIComponent(hashId)}`, {
            blocked: false,
          });
          if (!ok) {
            toast("Unblock failed", "error");
            return;
          }
          toast(`${name} unblocked`);
          loadPeers();
        } else {
          await blockContact(hashId, name);
        }
        break;
      case "delete":
        await deleteTrusted(hashId, name);
        break;
      case "sync":
        closeContactMenu();
        openSyncModal(hashId);
        break;
      default:
        break;
    }
  });

  $("#folder-select")?.addEventListener("click", async () => {
    const path = state.folderPath || "";
    if (state.folderTarget === "folder-send" && state.folderSendTarget) {
      const { hashId, peerName } = state.folderSendTarget;
      state.folderSendTarget = null;
      state.folderTarget = null;
      closeModal($("#folder-modal"));
      await sendFolderToPeer(path, hashId, peerName);
      return;
    }
    const field = state.folderTarget ? $(`#${CSS.escape(state.folderTarget)}`) : null;
    if (field) {
      field.value = path;
      field.dispatchEvent(new Event("change", { bubbles: true }));
    }
    closeModal($("#folder-modal"));
  });

  $("#folder-cancel")?.addEventListener("click", () => closeModal($("#folder-modal")));
  $("#release-close")?.addEventListener("click", () => closeModal($("#release-modal")));
  $("#btn-sync-folder")?.addEventListener("click", () => {
    const peer = state.selectedPeer && !groupById(state.selectedPeer) ? state.selectedPeer : null;
    const hasOne = (state.syncList || []).some((x) => x.peer === peer && x.state !== "stopped");
    openSyncModal(hasOne ? null : peer);
  });
  $("#edit-contact-check")?.addEventListener("click", async () => {
    const hashId = state.editContactTarget;
    const out = $("#edit-contact-check-result");
    if (!hashId || !out) return;
    out.classList.remove("hidden");
    out.textContent = "Checking…";
    const { ok, data } = await apiPost(`/api/trusted/${hashId}/diagnose`, {}, { silent: true });
    if (!ok) {
      out.textContent = data?.error || "Check failed";
      return;
    }
    const rows = (data.addresses || []).map((a) =>
      `<li class="${a.ok ? "ok" : "bad"}">${a.ok ? "✓" : "✗"} ${escapeHtml(a.address)} — ${escapeHtml(a.detail)}</li>`
    ).join("");
    const tor = !data.tor?.enabled ? "off" : data.tor.state === "ready"
      ? (data.tor.contact_has_address ? "ready" : "ready (contact's Tor address not known yet)")
      : `${data.tor.state}${data.tor.detail ? ` — ${data.tor.detail}` : ""}`;
    const signIn = androidNetworkState().captive
      ? `<p><strong>This Wi-Fi is waiting for you to sign in</strong> (its sign-in page), so nothing can reach the internet yet. Tap <em>Sign in</em> at the top.</p>`
      : "";
    out.innerHTML = signIn + `<p>${escapeHtml(data.summary || "")}</p>` +
      (rows ? `<ul>${rows}</ul>` : "") +
      `<p class="muted">Now: ${escapeHtml(data.path || "not connected")} · Tor: ${escapeHtml(tor)} · Your addresses: ${escapeHtml((data.my_addresses || []).join(", ") || "none")}</p>` +
      speedHtml(data.speed) +
      (data.report ? `<button type="button" class="btn btn-secondary btn-sm" id="btn-copy-conn-report">Copy connection report</button>
        <small class="muted"> (no IP addresses in it: send it along when something doesn't connect)</small>` : "");
    $("#btn-copy-conn-report")?.addEventListener("click", async () => {
      try {
        await writeClipboard(data.report);
        toast("Report copied");
      } catch (_) {
        window.AirgapAndroid?.shareText?.("Airgap connection report", data.report);
      }
    });
  });
  $("#btn-chat-media")?.addEventListener("click", openMediaGallery);
  $("#media-close")?.addEventListener("click", () => closeModal($("#media-modal")));
  setupModalClose($("#media-modal"), () => closeModal($("#media-modal")));
  document.querySelectorAll('input[name="media-tab"]').forEach((r) => r.addEventListener("change", renderMediaGallery));
  $("#media-search")?.addEventListener("input", renderMediaGallery);
  $("#media-search")?.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && e.target.value) { // (first Escape clears the search, the next closes)
      e.preventDefault();
      e.stopPropagation();
      e.target.value = "";
      renderMediaGallery();
    }
  });
  $("#media-search-clear")?.addEventListener("click", () => {
    const input = $("#media-search");
    if (!input) return;
    input.value = "";
    renderMediaGallery();
    input.focus();
  });
  // Press and hold (phone) or right-click (desktop) a photo, video or file:
  // the same menu as in the chat (Save, Copy, Info, Delete).
  const mediaBody = $("#media-body");
  if (mediaBody) {
    onLongPress(mediaBody, (ev) => {
      const item = ev.target.closest?.("[data-msg-id]");
      if (item && mediaBody.contains(item)) openMessageSheet(item.dataset.msgId, item, { fromMedia: true });
    });
  }
  document.addEventListener("airgap:messages-deleted", () => {
    if ($("#media-modal")?.classList.contains("open")) renderMediaGallery();
  });
  $("#media-body")?.addEventListener("click", (e) => {
    const save = e.target.closest("[data-save-transfer]");
    if (save) {
      e.preventDefault();
      saveTransferFile(save.dataset.saveTransfer, save.getAttribute("href"), save.getAttribute("download") || "file");
      return;
    }
    const cell = e.target.closest("[data-media-open]");
    if (!cell) return;
    openMediaLightbox(cell.dataset.mediaOpen, cell.dataset.mediaKind, cell.dataset.mediaName);
  });
  $("#media-lightbox-close")?.addEventListener("click", closeMediaLightbox);
  setupModalClose($("#media-lightbox"), closeMediaLightbox);
  $("#media-zoom-in")?.addEventListener("click", () => setMediaZoom(0.25));
  $("#media-zoom-out")?.addEventListener("click", () => setMediaZoom(-0.25));
  $("#media-zoom-reset")?.addEventListener("click", resetMediaZoom);

  loadUnreadState();

  window.addEventListener("beforeunload", () => {
    state.pageUnloading = true;
    state.timers.forEach(clearInterval);
    state.timers.length = 0;
    if (state.wsReconnectTimer) clearTimeout(state.wsReconnectTimer);
    if (state.transferPatchTimer) clearTimeout(state.transferPatchTimer);
    if (state.ws) {
      state.ws.onclose = null;
      state.ws.onerror = null;
      try { state.ws.close(); } catch (_) { /* ignore */ }
      state.ws = null;
    }
  });

  window.addEventListener("unhandledrejection", (ev) => {
    console.warn("Unhandled promise rejection:", ev.reason);
    if (!state.pageUnloading) {
      toast("Something went wrong — check the console", "error");
    }
    ev.preventDefault();
  });

  $("#btn-network-viz")?.addEventListener("click", async () => {
    openModal($("#network-modal"));
    await renderNetworkGraph();
  });
  $("#network-close")?.addEventListener("click", () => {
    closeModal($("#network-modal"));
    stopNetworkAnimation();
  });
  $("#network-refresh")?.addEventListener("click", () => renderNetworkGraph());

  $("#identities")?.addEventListener("click", async (e) => {
    const regen = e.target.closest("[data-regen]");
    const del = e.target.closest("[data-del-id]");
    if (regen && (await ask(`Regenerate ${regen.dataset.regen} identity?`, { ok: "Regenerate", danger: true }))) {
      const { ok } = await safeFetch(
        `/api/identities/${regen.dataset.regen}/regenerate`,
        { method: "POST" },
        { fallback: {} }
      );
      if (!ok) toast("Identity regenerate failed", "error");
      else await fetchStatus();
    }
    if (del && (await ask(`Delete ${del.dataset.delId} identity?`, { ok: "Delete", danger: true }))) {
      const { ok } = await apiDelete(`/api/identities/${del.dataset.delId}`);
      if (!ok) toast("Identity delete failed", "error");
      else await fetchStatus();
    }
  });

  $("#me-onion")?.addEventListener("click", copyMyOnion);
  $("#me-onion")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); copyMyOnion(); }
  });
  $("#tor-new-address")?.addEventListener("click", newTorAddress);
  $("#me-hash")?.addEventListener("click", async () => {
    const hash = $("#me-hash")?.dataset.fullHash || $("#me-hash")?.textContent || "";
    if (!hash) return;
    try {
      await writeClipboard(hash);
      toast("Hash ID copied");
    } catch (_) {
      toast(hash);
    }
  });
}

/* ── Check for updates (Settings → General, and the release notes) ── */
function wireUpdateBox(box) {
  const status = box.querySelector("[data-update-status]");
  const install = box.querySelector("[data-update-install]");
  const page = box.querySelector("[data-update-page]");
  const bar = box.querySelector("[data-update-progress]");
  const fill = bar?.querySelector(".progress-fill");
  const say = (text, newer = false) => {
    status.textContent = text;
    status.classList.toggle("newer", newer);
  };
  box.querySelector("[data-update-check]")?.addEventListener("click", async (e) => {
    e.target.disabled = true;
    install.classList.add("hidden");
    page.classList.add("hidden");
    say("Checking…");
    const { ok, data } = await apiGet("/api/update/check", { fallback: {} });
    e.target.disabled = false;
    if (!ok) {
      say(data?.error || "Couldn't check for updates");
      return;
    }
    if (!data.newer) {
      say(`You have the latest version (${data.current}).`);
      return;
    }
    say(`Airgap ${data.latest} is available (you have ${data.current}).`, true);
    if (data.can_install && window.AirgapAndroid?.installUpdate) {
      install.textContent = `Update to ${data.latest}${data.size ? ` (${formatBytes(data.size)})` : ""}`;
      install.classList.remove("hidden");
    } else {
      page.href = data.page;
      page.classList.remove("hidden");
    }
  });
  install?.addEventListener("click", async () => {
    install.disabled = true;
    const { ok, data } = await apiPost("/api/update/download", {}, { silent: true });
    if (!ok) {
      say(data?.error || "Couldn't download the update");
      install.disabled = false;
      return;
    }
    bar.classList.remove("hidden");
    for (;;) {
      await new Promise((r) => setTimeout(r, 400));
      const { data: st } = await apiGet("/api/update/status", { fallback: {} });
      if (st?.total) fill.style.width = `${Math.min(100, Math.round((100 * st.done) / st.total))}%`;
      if (st?.state === "downloading") {
        say(`Downloading… ${st.total ? Math.round((100 * st.done) / st.total) : 0}%`, true);
        continue;
      }
      bar.classList.add("hidden");
      install.disabled = false;
      if (st?.state !== "ready") {
        say(st?.error || "The download failed");
        return;
      }
      say("Downloaded and verified. Installing…", true);
      const message = window.AirgapAndroid.installUpdate();
      if (message) say(message, true);
      return;
    }
  });
}

