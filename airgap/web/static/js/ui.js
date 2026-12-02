/* Airgap Chat UI: Layout helpers (mobile, sidebar, settings window). (Split from app.js; see main.js for the load order.) */
import { $, closeModal, state } from "./core.js";
import { closeAddContactModal, closeGroupMenu, dismissContactRequest, groupById, selectGroup } from "./groups.js";
import { closePairModal } from "./pairing.js";
import { closeContactMenu, closeEditContact } from "./contacts.js";
import { loadSerialSettings } from "./transfers.js";
import { fillSettingsForm, isAndroidApp, selectPeer } from "./render.js";
import { closeMessageSheet, stopSelecting } from "./messages.js";
import { closeMediaLightbox } from "./media.js";

/* ── UI helpers ── */
export function autoResize(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 120) + "px";
}

export function toggleNtpField() {
  const src = $("#set-clock-source")?.value || "system";
  $("#ntp-server-field")?.classList.toggle("hidden", src !== "ntp");
}

export function switchSettingsTab(tab) {
  document.querySelectorAll(".settings-tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.tab === tab);
  });
  document.querySelectorAll(".settings-panel").forEach((p) => {
    p.classList.toggle("active", p.dataset.panel === tab);
  });
}

export const MOBILE_SESSION_KEY = "airgap_mobile_session";

export function isMobileLayout() {
  return document.documentElement.classList.contains("mobile-layout");
}

export function blurComposer() {
  const input = $("#msg-input");
  if (input && typeof input.blur === "function") input.blur();
  const active = document.activeElement;
  if (active && active !== document.body && typeof active.blur === "function") {
    active.blur();
  }
}

export function mobileSessionStorage() {
  return isAndroidApp() ? localStorage : sessionStorage;
}

export function setAndroidView(view, { skipHistory = false } = {}) {
  if (!isAndroidApp()) return;
  const prev = state.androidView;
  state.androidView = view;
  const sidebar = $("#sidebar");
  const chat = $("#chat-panel");
  if (view === "sidebar") {
    sidebar?.classList.remove("android-nav-hidden");
    chat?.classList.remove("android-nav-visible");
  } else if (view === "chat") {
    sidebar?.classList.add("android-nav-hidden");
    chat?.classList.add("android-nav-visible");
  }
  if (!skipHistory && prev !== view && view !== "settings") {
    try {
      history.pushState({ airgapAndroid: view }, "");
    } catch (_) { /* ignore */ }
  }
  saveMobileSession();
}

// Popups closed by the Android back gesture, topmost first. Each entry is
// [element id, close function].
export const BACK_CLOSERS = [
  ["media-lightbox", () => closeMediaLightbox()],
  ["media-modal", () => closeModal($("#media-modal"))],
  ["folder-modal", () => closeModal($("#folder-modal"))],
  ["edit-contact-modal", () => closeEditContact()],
  ["pair-modal", () => closePairModal()],
  ["add-contact-modal", () => closeAddContactModal()],
  ["network-modal", () => $("#network-close")?.click()],
  ["release-modal", () => closeModal($("#release-modal"))],
  ["request-modal", () => dismissContactRequest()],
  ["group-modal", () => closeModal($("#group-modal"))],
];

export function androidNavigateBack() {
  if (!isAndroidApp()) return false;
  // During a call, back goes to the chat while the call goes on (a small
  // window); it never hangs up. A ringing call stays on screen.
  const callOv = $("#call-overlay");
  if (callOv && !callOv.classList.contains("hidden") && !callOv.classList.contains("mini")) {
    window.airgapCalls?.minimize?.();
    return true;
  }
  if (!$("#msg-sheet")?.classList.contains("hidden")) {
    closeMessageSheet();
    return true;
  }
  if (!$("#group-menu")?.classList.contains("hidden")) {
    closeGroupMenu();
    return true;
  }
  if ($("#msg-info-modal")?.classList.contains("open")) {
    closeModal($("#msg-info-modal"));
    return true;
  }
  if (state.selected) {
    stopSelecting();
    return true;
  }
  const menu = $("#contact-menu");
  if (menu && !menu.classList.contains("hidden")) {
    closeContactMenu();
    return true;
  }
  for (const [id, close] of BACK_CLOSERS) {
    if ($(`#${id}`)?.classList.contains("open")) {
      close();
      return true;
    }
  }
  if ($("#settings-window") && !$("#settings-window").classList.contains("hidden")) {
    closeSettings();
    return true;
  }
  if (state.androidView === "chat") {
    setAndroidView("sidebar", { skipHistory: true });
    return true;
  }
  return false;
}

export function saveMobileSession() {
  if (!isAndroidApp()) return;
  try {
    mobileSessionStorage().setItem(
      MOBILE_SESSION_KEY,
      JSON.stringify({
        selectedPeer: state.selectedPeer,
        selectedName: state.selectedName,
        androidView: state.androidView,
      })
    );
  } catch (_) { /* ignore */ }
}

export function peekMobileSession() {
  if (!isAndroidApp()) return null;
  try {
    const raw = mobileSessionStorage().getItem(MOBILE_SESSION_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch (_) {
    return null;
  }
}

export function openSettings() {
  const panel = $("#settings-window");
  if (!panel) return;
  if (isAndroidApp()) {
    blurComposer();
    try {
      history.pushState({ airgapAndroid: "settings" }, "");
    } catch (_) { /* ignore */ }
  }
  panel.classList.remove("hidden");
  panel.setAttribute("aria-hidden", "false");
  state.settingsFormDirty = true;
  const s = state.settings || {};
  fillSettingsForm(s);
  loadSerialSettings(s.serial_port || "", s.serial_baud || 57600);
}

export function closeSettings() {
  const panel = $("#settings-window");
  if (!panel) return;
  panel.classList.add("hidden");
  panel.setAttribute("aria-hidden", "true");
  state.settingsFormDirty = false;
  if (isAndroidApp()) {
    setAndroidView("sidebar", { skipHistory: true });
  }
}

export function applyRestoredPeer() {
  const saved = state._restorePeer;
  if (!saved?.selectedPeer) return;
  delete state._restorePeer;
  if (groupById(saved.selectedPeer)) {
    selectGroup(saved.selectedPeer);
    if (isAndroidApp()) setAndroidView("chat", { skipHistory: true });
    return;
  }
  const peer = state.peers.find((p) => p.hash_id === saved.selectedPeer)
    || state.trusted.find((p) => p.hash_id === saved.selectedPeer);
  const name = saved.selectedName || peer?.name || saved.selectedPeer.slice(0, 8);
  selectPeer(saved.selectedPeer, name);
  if (isAndroidApp()) {
    setAndroidView("chat", { skipHistory: true });
  } else {
    closeSidebarMobile();
  }
}

export function openSidebarMobile() {
  if (!isMobileLayout()) return;
  $("#sidebar")?.classList.add("open");
  const backdrop = $("#sidebar-backdrop");
  backdrop?.classList.remove("hidden");
  backdrop?.setAttribute("aria-hidden", "false");
}

export function closeSidebarMobile() {
  $("#sidebar")?.classList.remove("open");
  const backdrop = $("#sidebar-backdrop");
  backdrop?.classList.add("hidden");
  backdrop?.setAttribute("aria-hidden", "true");
}

export function toggleSidebarMobile() {
  if ($("#sidebar")?.classList.contains("open")) closeSidebarMobile();
  else openSidebarMobile();
}

export function applyMobileLayout(platform) {
  if (platform == null && !document.documentElement.classList.contains("android-app")) {
    if (!window.matchMedia("(max-width: 768px)").matches) {
      document.documentElement.classList.remove("mobile-layout");
      closeSidebarMobile();
      return;
    }
  }
  const root = document.documentElement;
  const narrow = window.matchMedia("(max-width: 768px)").matches;
  const android =
    platform === "android" || root.classList.contains("android-app");
  if (!android && !narrow) return;
  root.classList.add("mobile-layout");
  if (android) root.classList.add("android-app");
  if (android) {
    const saved = peekMobileSession();
    if (state.selectedPeer) {
      // Already showing a chat (e.g. the keyboard resized the window): keep it.
    } else if (saved?.selectedPeer && saved.androidView === "chat") {
      state._restorePeer = saved;
    } else {
      setAndroidView("sidebar", { skipHistory: true });
    }
  }
}

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  window.androidNavigateBack = androidNavigateBack;
}
