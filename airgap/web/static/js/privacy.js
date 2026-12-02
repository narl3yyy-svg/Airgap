/* Airgap Chat UI: This phone's privacy settings, encrypted backup and restore. (Split from app.js; see main.js for the load order.) */
import { $, ask, openModal } from "./core.js";
import { apiPost, safeFetch, setCheckbox, setInputValue, toast } from "./api.js";
import { androidBridge } from "./groups.js";
import { androidHas } from "./pairing.js";
import { saveDownload, saveTransferFile } from "./chat.js";

// ── This phone: app lock, private lock-screen notifications (Android) ──
// Stored by the Android app itself (it locks before the page exists) and
// applied at once, not with "Save settings".

export const APP_LOCK_HINT = "Ask for your fingerprint, face or screen lock when Airgap is opened, "
  + "and after 30 seconds away. Messages and calls still arrive while it's locked.";

export function refreshPhonePrivacy() {
  const box = $("#phone-privacy");
  if (!box || !androidHas("appLockState")) return;
  box.classList.remove("hidden");
  const bridge = androidBridge();
  const lock = String(bridge.appLockState());
  const toggle = $("#set-app-lock");
  if (toggle) {
    toggle.checked = lock === "on";
    toggle.disabled = false;
  }
  const hint = $("#app-lock-hint");
  if (hint) {
    hint.textContent = lock === "unavailable"
      ? "Set up a screen lock (PIN, pattern, password, fingerprint or face) in Android settings first."
      : APP_LOCK_HINT;
  }
  setCheckbox("set-private-notifications", !!bridge.privateNotifications());
}

// ── Encrypted backup / restore ──

export async function createBackup() {
  const pw = $("#backup-password")?.value || "";
  if (pw.length < 8) {
    toast("Use a backup password of at least 8 characters", "error");
    return;
  }
  if (pw !== ($("#backup-password2")?.value || "")) {
    toast("The two passwords are different", "error");
    return;
  }
  const btn = $("#btn-backup-create");
  if (btn) btn.disabled = true;
  toast("Creating the encrypted backup…");
  const { ok, data } = await apiPost("/api/backup", { password: pw }, { silent: true });
  if (btn) btn.disabled = false;
  if (!ok || !data?.filename) {
    toast(data?.error || "Backup failed", "error");
    return;
  }
  setInputValue("backup-password", "");
  setInputValue("backup-password2", "");
  const bridge = window.AirgapAndroid;
  if (bridge && typeof bridge.saveBackup === "function") {
    const err = bridge.saveBackup(data.filename);  // system "Save as"
    if (err) toast(err, "error");
    return;
  }
  await saveDownload(`/api/backup/${encodeURIComponent(data.filename)}`, data.filename);
}

export function openRestore() {
  const file = $("#restore-file");
  if (file) file.value = "";
  setInputValue("restore-password", "");
  setRestoreStatus("");
  openModal($("#restore-modal"));
}

export function setRestoreStatus(text, error = false) {
  const el = $("#restore-status");
  if (!el) return;
  el.textContent = text;
  el.classList.toggle("error", error);
  el.classList.toggle("hidden", !text);
}

export async function submitRestore() {
  const file = $("#restore-file")?.files?.[0];
  const pw = $("#restore-password")?.value || "";
  if (!file || !pw) {
    setRestoreStatus("Pick the backup file and enter its password.", true);
    return;
  }
  if (!(await ask("Replace the identity, contacts and chats on this device with the backup's?", { ok: "Replace", danger: true }))) return;
  const btn = $("#restore-submit");
  if (btn) btn.disabled = true;
  setRestoreStatus("Checking the password and restoring…");
  const form = new FormData();
  form.append("password", pw);
  form.append("file", file);
  const { ok, data } = await safeFetch(
    "/api/backup/restore", { method: "POST", body: form }, { fallback: {} }
  );
  if (btn) btn.disabled = false;
  if (!ok || !data?.restored) {
    setRestoreStatus(data?.error || "Restore failed", true);
    return;
  }
  setRestoreStatus(`Restored ${data.name || "your identity"}: ${data.contacts} contacts, `
    + `${data.messages} messages. Restarting Airgap…`);
  const bridge = window.AirgapAndroid;
  if (data.restart === "app") {
    if (bridge && typeof bridge.restartApp === "function") {
      setTimeout(() => bridge.restartApp(), 1200);
    } else {
      setRestoreStatus("Restored. Close Airgap and open it again to finish.");
    }
    return;
  }
  // Desktop: the app restarts itself; reload once it answers again.
  const reload = async (tries) => {
    try {
      const res = await fetch("/api/status", { credentials: "same-origin" });
      if (res.ok) { location.reload(); return; }
    } catch (_) { /* still restarting */ }
    if (tries > 0) setTimeout(() => reload(tries - 1), 1000);
  };
  setTimeout(() => reload(30), 2500);
}

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  window.onAppLockChanged = (lockState) => {
    refreshPhonePrivacy();
    if (lockState === "unavailable") {
      toast("Set up a screen lock in Android settings first", "error");
    } else {
      toast(lockState === "on" ? "App lock is on" : "App lock is off");
    }
  };

  window.onAndroidFileSaved = (ok) => {
    toast(ok ? "File saved" : "Could not save the file", ok ? "info" : "error");
  };
  window.onAndroidFilesSaved = (saved, total) => {
    toast(saved === total ? `Saved ${saved} files` : `Saved ${saved} of ${total} files`,
      saved ? "info" : "error");
  };

  // Phones have no hover: tapping a message's tick explains it.
  document.addEventListener("click", (e) => {
    const tick = e.target.closest?.(".bubble-status[title]");
    if (tick?.title) toast(tick.title);
  });

  document.addEventListener("click", (e) => {
    const link = e.target.closest?.("a.file-download, #media-lightbox-download");
    if (!link) return;
    const href = link.getAttribute("href") || "";
    const tid = link.dataset.saveTransfer
      || (href.match(/\/api\/transfers\/([^/]+)\/file/) || [])[1];
    if (!tid) return;
    e.preventDefault();
    saveTransferFile(decodeURIComponent(tid), href, link.getAttribute("download") || "");
  });
}
