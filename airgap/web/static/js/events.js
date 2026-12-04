/* Airgap Chat UI: Event wiring; your profile picture. (Split from app.js; see main.js for the load order.) */
import { $, ask, closeModal, debounce, setupModalClose, state } from "./core.js";
import { apiDelete, apiGet, apiPost, isPeerLinked, notifyUser, peerByHash, setAvatar, toast } from "./api.js";
import { androidBridge, closeAddContactModal, findByIp, groupById, openAddContactModal, openGroupModal, saveManualContact, selectGroup } from "./groups.js";
import { VERIFY_PREFIX, androidHas, closePairModal, copyPairLink, importPairCode, onNfcButton, openPairModal, refreshPairCode, scanPairQr, scanQr, sharePairLink } from "./pairing.js";
import { announceTransport, closeEditContact, closeVerify, confirmVerify, deleteTrusted, openEditContact, openVerify, postVerify, saveEditContact, sendMessage, submitDeleteChat, submitVerifyCode } from "./contacts.js";
import { openFolderSendPicker, sendFiles } from "./transfers.js";
import { isAndroidApp, renderContacts, selectPeer } from "./render.js";
import { closeMessageSheet, stopSelecting } from "./messages.js";
import { createBackup, openRestore, submitRestore } from "./privacy.js";
import { closeMediaLightbox } from "./media.js";
import { autoResize, closeSettings, closeSidebarMobile, openSettings, openSidebarMobile, saveMobileSession, setAndroidView, switchSettingsTab, toggleNtpField, toggleSidebarMobile } from "./ui.js";

/* ── Your profile picture ──
 * Shrunk here to 256×256 (cropped to a square), so it stays small; only
 * your trusted contacts get it, inside the encrypted connection. */
export async function loadMyAvatar() {
  const { ok, data } = await apiGet("/api/avatars/me/info", { fallback: {} });
  if (ok) state.myAvatar = data?.sha || "";
  refreshMyAvatar();
}

export function refreshMyAvatar() {
  const name = $("#me-name")?.textContent || "";
  const me = Object.values(state.myHashes || {})[0] || "me";
  setAvatar($("#me-avatar"), name, me);
  $("#set-avatar-remove")?.classList.toggle("hidden", !state.myAvatar);
  const prev = $("#set-avatar-preview");
  if (prev) setAvatar(prev, name, me);
}

export function shrinkToSquare(file, size = 256) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      URL.revokeObjectURL(url);
      const side = Math.min(img.naturalWidth, img.naturalHeight);
      if (!side) { reject(new Error("not a picture")); return; }
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = size;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, (img.naturalWidth - side) / 2, (img.naturalHeight - side) / 2, side, side,
        0, 0, size, size);
      // (A fresh JPEG: none of the original's metadata, like where it was taken.)
      let q = 0.88;
      let out = canvas.toDataURL("image/jpeg", q);
      while (out.length > 80_000 && q > 0.4) { q -= 0.12; out = canvas.toDataURL("image/jpeg", q); }
      resolve(out.split(",")[1]);
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("not a picture")); };
    img.src = url;
  });
}

export async function setMyAvatar(file) {
  if (!file) return;
  let data;
  try {
    data = await shrinkToSquare(file);
  } catch (_) {
    toast("That file isn't a picture this device can open", "error");
    return;
  }
  const { ok, data: res } = await apiPost("/api/avatars/me", { data }, { silent: true });
  if (!ok) {
    toast(res?.error || "Couldn't set the picture", "error");
    return;
  }
  state.myAvatar = res.sha || "";
  refreshMyAvatar();
  toast("Profile picture set: your trusted contacts see it");
}

export async function removeMyAvatar() {
  if (!(await ask("Remove your profile picture?\n\nYour contacts see your initials again.", { ok: "Remove", danger: true }))) return;
  const { ok } = await apiDelete("/api/avatars/me");
  if (!ok) return;
  state.myAvatar = "";
  refreshMyAvatar();
}

export const avatarInput = document.createElement("input");
export const pickAvatar = () => avatarInput.click();

export function openSettingsFromMobile() {
  if (isAndroidApp()) {
    openSettings();
    return;
  }
  closeSidebarMobile();
  openSettings();
}

// Enter: on a phone or tablet the keyboard's Enter key starts a new line
// (the blue arrow sends); with a real keyboard Enter sends and Shift+Enter
// starts a new line.
export function enterStartsNewLine() {
  if (isAndroidApp()) return true;
  return window.matchMedia?.("(hover: none) and (pointer: coarse)").matches || false;
}

export function settingsPayload(prefix) {
  return {
    display_name: ($(`#${prefix}-name`)?.value || "").trim(),
    web_port: parseInt($(`#${prefix}-web-port`)?.value || "9876", 10),
    tcp_port: parseInt($("#set-tcp-port")?.value || "7825", 10),
    discovery_port: parseInt($("#set-discovery-port")?.value || "7826", 10),
    message_retention_preset: $(`#${prefix}-retention`)?.value || "1m",
    incoming_files_dir: $(`#${prefix}-incoming`)?.value.trim() || "",
    lan_ip: $(`#${prefix}-lan-ip`)?.value || "",
    direct_internet: $("#set-direct-internet")?.checked ?? true,
    lan_beacons: $("#set-lan-beacons")?.checked ?? true,
    stun_servers: ($("#set-stun-servers")?.value || "").trim(),
    tor_enabled: $("#set-tor-enabled")?.checked ?? true,
    shrink_photos: $("#set-shrink-photos")?.checked || false,
    auto_update_check: $("#set-auto-update")?.checked ?? true,
    auto_download_mb: parseInt($("#set-auto-download")?.value || "1024", 10),
    auto_download_radio_mb: parseInt($("#set-auto-download-radio")?.value || "1", 10),
    handshake_protocol: "identity",
    enable_serial: $("#set-enable-serial")?.checked || false,
    serial_port: $("#set-serial-port")?.value || "",
    serial_baud: parseInt($("#set-serial-baud")?.value || "57600", 10),
    timezone: $("#set-timezone")?.value || "",
    show_clock: $("#set-show-clock")?.checked !== false,
    clock_source: $("#set-clock-source")?.value || "system",
    ntp_server: $("#set-ntp-server")?.value.trim() || "pool.ntp.org",
  };
}

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  /* ── Events ── */
  // Desktop app: a notification was clicked (the window is already in
  // front): open the chat it was about.
  window.airgapDesktop?.onNotificationClick?.((tag) => {
    const m = /^(msg|unverified|group)-(.+)$/.exec(String(tag || ""));
    if (!m) return;
    if (m[1] === "group") {
      if (groupById(m[2])) selectGroup(m[2]);
    } else if (peerByHash(m[2])) {
      selectPeer(m[2], peerByHash(m[2])?.name || "");
    }
  });
  window.airgapApp = {
    apiPost,
    toast,
    notifyUser,
    peerByHash,
    getSettings: () => state.settings,
    // (A call shrunk to its small window: show the chat with that contact.)
    openChat: (hash, name) => selectPeer(hash, name || peerByHash(hash)?.name || ""),
    myHash: () => state.myHashes?.tcp || Object.values(state.myHashes || {})[0] || "",
    // Contacts you could add to a call (verified, not blocked).
    callableContacts: () => (state.trusted || []).filter((p) => !p.blocked && p.verified)
      .map((p) => ({ hash: p.hash_id, name: p.name || p.hash_id.slice(0, 8), online: isPeerLinked(p.hash_id) })),
    getSelected: () => (state.selectedPeer
      ? { hash: state.selectedPeer, name: state.selectedName || state.selectedPeer.slice(0, 8) }
      : null),
  };
  avatarInput.type = "file";
  avatarInput.accept = "image/*";
  avatarInput.className = "hidden";
  document.body.appendChild(avatarInput);
  avatarInput.addEventListener("change", () => {
    const file = avatarInput.files?.[0];
    avatarInput.value = "";
    setMyAvatar(file);
  });
  $("#me-avatar")?.addEventListener("click", pickAvatar);
  $("#me-avatar")?.setAttribute("title", "Your profile picture (only your trusted contacts see it): click to change");
  $("#set-avatar-choose")?.addEventListener("click", pickAvatar);
  $("#set-avatar-remove")?.addEventListener("click", removeMyAvatar);
  setTimeout(loadMyAvatar, 800);

  $("#btn-add-contact")?.addEventListener("click", openAddContactModal);
  $("#find-ip-btn")?.addEventListener("click", findByIp);
  $("#find-ip-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") findByIp();
  });
  $("#btn-pair")?.addEventListener("click", () => { closeSidebarMobile(); openPairModal(); });
  $("#edit-contact-save")?.addEventListener("click", saveEditContact);
  $("#edit-contact-cancel")?.addEventListener("click", closeEditContact);
  $("#edit-contact-delete")?.addEventListener("click", async () => {
    const hashId = state.editContactTarget;
    const peer = state.trusted.find((p) => p.hash_id === hashId);
    if (!hashId) return;
    closeEditContact();
    await deleteTrusted(hashId, peer?.name || hashId.slice(0, 8));
  });
  $("#edit-contact-modal")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.tagName === "INPUT") saveEditContact();
  });
  setupModalClose($("#edit-contact-modal"), closeEditContact);
  for (const id of ["#chat-peer-name", "#peer-avatar"]) {
    $(id)?.addEventListener("click", () => {
      if (state.selectedGroup) {
        openGroupModal(state.selectedGroup);
      } else if (state.selectedPeer && state.trusted.some((p) => p.hash_id === state.selectedPeer)) {
        openEditContact(state.selectedPeer);
      }
    });
  }
  $("#chat-peer-verified")?.addEventListener("click", () => {
    if (state.selectedPeer && !state.selectedGroup) openVerify(state.selectedPeer);
  });
  $("#edit-contact-verify")?.addEventListener("click", () => {
    const hashId = state.editContactTarget;
    closeEditContact();
    if (hashId) openVerify(hashId);
  });
  $("#verify-scan")?.addEventListener("click", () =>
    scanQr($("#verify-camera"), VERIFY_PREFIX, submitVerifyCode));
  $("#verify-confirm")?.addEventListener("click", confirmVerify);
  $("#verify-remove")?.addEventListener("click", () => postVerify({ verified: false }));
  $("#verify-close")?.addEventListener("click", closeVerify);
  setupModalClose($("#verify-modal"), closeVerify);
  $("#set-app-lock")?.addEventListener("change", (e) => {
    if (!androidHas("setAppLock")) return;
    e.target.disabled = true;  // until Android answers (onAppLockChanged)
    androidBridge().setAppLock(e.target.checked);
  });
  $("#set-private-notifications")?.addEventListener("change", (e) => {
    if (!androidHas("setPrivateNotifications")) return;
    androidBridge().setPrivateNotifications(e.target.checked);
    toast(e.target.checked ? "Lock screen: message content hidden" : "Lock screen: message content shown");
  });
  $("#btn-backup-create")?.addEventListener("click", createBackup);
  $("#btn-backup-restore")?.addEventListener("click", openRestore);
  $("#setup-restore")?.addEventListener("click", openRestore);
  $("#restore-submit")?.addEventListener("click", submitRestore);
  $("#restore-cancel")?.addEventListener("click", () => closeModal($("#restore-modal")));
  setupModalClose($("#restore-modal"), () => closeModal($("#restore-modal")));
  $("#pair-close")?.addEventListener("click", closePairModal);
  $("#pair-copy")?.addEventListener("click", copyPairLink);
  $("#pair-share")?.addEventListener("click", sharePairLink);
  $("#pair-refresh")?.addEventListener("click", refreshPairCode);
  $("#pair-import")?.addEventListener("click", () => importPairCode($("#pair-code-input")?.value));
  $("#pair-scan")?.addEventListener("click", scanPairQr);
  $("#pair-nfc")?.addEventListener("click", onNfcButton);
  setupModalClose($("#pair-modal"), closePairModal);
  $("#add-contact-cancel")?.addEventListener("click", closeAddContactModal);
  $("#add-contact-save")?.addEventListener("click", saveManualContact);
  $("#add-contact-modal")?.addEventListener("click", (e) => {
    if (e.target.id === "add-contact-modal") closeAddContactModal();
  });
  $("#btn-announce-tcp")?.addEventListener("click", () => announceTransport("tcp"));
  $("#btn-announce-serial")?.addEventListener("click", () => announceTransport("serial"));

  $("#btn-settings")?.addEventListener("click", openSettingsFromMobile);
  $("#btn-close-settings")?.addEventListener("click", closeSettings);
  $("#settings-window-overlay")?.addEventListener("click", closeSettings);
  $("#btn-menu")?.addEventListener("click", toggleSidebarMobile);
  $("#sidebar-backdrop")?.addEventListener("click", closeSidebarMobile);
  document.querySelectorAll(".settings-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      switchSettingsTab(tab.dataset.tab);
      if (tab.dataset.tab === "serial") $("#btn-serial-refresh")?.click();  // adapters come and go
    });
  });
  $("#set-clock-source")?.addEventListener("change", toggleNtpField);
  $("#btn-back")?.addEventListener("click", () => {
    if (isAndroidApp()) {
      setAndroidView("sidebar");
      saveMobileSession();
      return;
    }
    $("#chat-active")?.classList.add("hidden");
    $("#chat-empty")?.classList.remove("hidden");
    openSidebarMobile();
    state.selectedPeer = null;
    state.selectedName = null;
    renderContacts();
    saveMobileSession();
  });

  $("#peer-search")?.addEventListener("input", debounce((e) => {
    state.search = e.target.value;
    renderContacts();
  }, 200));

  // Keep the keyboard open when tapping Send. Cancelling touchstart would also
  // cancel the click (the old bug: the arrow did nothing on phones), so the tap
  // is handled on touchend instead and the synthetic mouse events are dropped.
  $("#send-btn")?.addEventListener("mousedown", (e) => e.preventDefault());
  $("#send-btn")?.addEventListener("touchend", (e) => {
    if (e.cancelable) e.preventDefault();
    if (!e.currentTarget.disabled) sendMessage();
  }, { passive: false });
  $("#send-btn")?.addEventListener("click", () => sendMessage());
  $("#msg-input")?.addEventListener("keydown", (e) => {
    // Not while an IME is composing (CJK / some Android keyboards).
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229 &&
        !enterStartsNewLine()) {
      e.preventDefault();
      sendMessage();
    }
  });

  $("#msg-input")?.addEventListener("input", (e) => autoResize(e.target));

  $("#btn-send-folder-peer")?.addEventListener("click", () => {
    if (!state.selectedPeer) {
      toast("Select a peer first");
      return;
    }
    openFolderSendPicker(state.selectedPeer, state.selectedName);
  });

  $("#delete-chat-cancel")?.addEventListener("click", () => closeModal($("#delete-chat-modal")));
  $("#delete-chat-submit")?.addEventListener("click", submitDeleteChat);
  setupModalClose($("#delete-chat-modal"));

  $("#btn-file")?.addEventListener("click", () => $("#file-input")?.click());

  $("#file-input")?.addEventListener("change", (e) => {
    const files = [...(e.target.files || [])];
    e.target.value = "";
    sendFiles(files);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("#msg-sheet")?.classList.contains("hidden")) {
        closeMessageSheet();
        return;
      }
      if (state.selected) {
        stopSelecting();
        return;
      }
      if ($("#media-lightbox")?.classList.contains("open")) {
        closeMediaLightbox();
        return;
      }
      closeSettings();
    }
    if (
      e.key === "Delete" &&
      state.peerTab === "trusted" &&
      state.selectedPeer &&
      !e.target.closest("input, textarea, select, [contenteditable='true']")
    ) {
      e.preventDefault();
      deleteTrusted(state.selectedPeer, state.selectedName);
    }
  });
}
