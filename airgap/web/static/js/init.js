/* Airgap Chat UI: Start-up. (Split from app.js; see main.js for the load order.) */
import { $, state } from "./core.js";
import { apiGet, fetchStatus, safeFetch, toast } from "./api.js";
import { connectWs, loadPeers } from "./ws.js";
import { renderMyOnion, renderTorStatus } from "./peers.js";
import { applyClockVisibility, loadMessages } from "./contacts.js";
import { setupDragDrop } from "./transfers.js";
import { fillSettingsForm, isAndroidApp, pollSystemStats, showSetupIfNeeded } from "./render.js";
import { scrollMessagesToBottom } from "./messages.js";
import { setupMediaPan } from "./chat.js";
import { markOpenChatSeen } from "./media.js";
import { startAutoUpdateCheck } from "./updates.js";
import { androidNavigateBack, applyMobileLayout, saveMobileSession } from "./ui.js";
import { startInterval } from "./folders.js";

export async function initApp() {
  applyMobileLayout(
    document.documentElement.classList.contains("android-app")
      ? "android"
      : null
  );
  const [settingsRes, versionRes] = await Promise.all([
    apiGet("/api/settings", { fallback: {} }),
    apiGet("/api/version", { fallback: {} }),
  ]);
  if (versionRes.ok && versionRes.data?.platform) {
    state.settings = state.settings || {};
    state.settings.platform = versionRes.data.platform;
    applyMobileLayout(versionRes.data.platform);
    if (versionRes.data.platform === "android") {
      $("#stat-cpu")?.classList.add("hidden");
    }
  }
  if (settingsRes.ok && settingsRes.data) {
    state.settings = settingsRes.data;
    showSetupIfNeeded(settingsRes.data);
    fillSettingsForm(settingsRes.data);
    applyClockVisibility();
  }
  startAutoUpdateCheck(); // (the apps: offers a new version, unless turned off in Settings)
  if (versionRes.ok && versionRes.data?.version) {
    const ver = $("#stat-version");
    if (ver) ver.textContent = `v${versionRes.data.version}`;
  }
  const status = await fetchStatus();
  if (!status || !Object.keys(status).length) {
    toast("Failed to load status", "error");
  }
}

// Back from the background: show what arrived meanwhile, newest at the bottom.
export function onAppResumed() {
  markOpenChatSeen();
  if (!state.selectedPeer) return;
  scrollMessagesToBottom();
  loadMessages().then(() => requestAnimationFrame(scrollMessagesToBottom));
}

/* Wi-Fi waiting for its sign-in page (planes, hotels): Android knows; say so. */
export function androidNetworkState() {
  try {
    return JSON.parse(window.AirgapAndroid?.networkState?.() || "{}") || {};
  } catch {
    return {};
  }
}
export function showNetworkState(st) {
  $("#wifi-signin")?.classList.toggle("hidden", !st?.captive);
}

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  /* ── Init ── */
  setupDragDrop();
  setupMediaPan();
  connectWs();
  pollSystemStats();
  startInterval(pollSystemStats, 10000);
  // Settings → Network open while Tor connects: its progress, live (small request).
  startInterval(async () => {
    const el = $("#tor-status");
    if (!el || !el.offsetParent || el.classList.contains("ok")) return;
    const { ok, data } = await safeFetch("/api/tor/status", {}, { silent: true, fallback: null });
    if (ok && data) renderTorStatus(data);
  }, 2000);
  // Tor still connecting (it takes a while on a phone): show your Tor address
  // under your hash ID as soon as it's ready, without a reload.
  startInterval(async () => {
    if (!state.torEnabled || !$("#me-onion")?.classList.contains("hidden")) return;
    const { ok, data } = await safeFetch("/api/tor/status", {}, { silent: true, fallback: null });
    if (ok && data) renderMyOnion(data);
  }, 5000);
  startInterval(async () => {
    if (state.settings.show_clock === false) return;
    const { ok, data } = await safeFetch("/api/system", {}, { silent: true, fallback: {} });
    if (ok && data.local_time && $("#header-clock")) {
      $("#header-clock").textContent = data.local_time;
    }
  }, 1000);
  startInterval(() => { loadPeers().catch(() => {}); }, 5000);
  startInterval(() => {
    if (!state.wsConnected && state.selectedPeer && $("#chat-active") && !$("#chat-active").classList.contains("hidden")) {
      loadMessages().catch(() => {});
    }
  }, 4000);


  // The desktop app (desktop/main.js) adds "AirgapDesktop/<version>" to its user agent.
  if (/AirgapDesktop\//.test(navigator.userAgent)) document.documentElement.classList.add("desktop-app");

  window.applyMobileLayout = applyMobileLayout;

  window.addEventListener("popstate", () => {
    if (isAndroidApp()) androidNavigateBack();
  });
  window.airgapOnResume = () => {
    onAppResumed();
    showNetworkState(androidNetworkState());
  };
  window.onNetworkState = showNetworkState;
  $("#btn-wifi-signin")?.addEventListener("click", () => window.AirgapAndroid?.openWifiSettings?.());
  showNetworkState(androidNetworkState());

  // Back in front of you: the open chat is read (and the unread badge goes).
  window.addEventListener("focus", markOpenChatSeen);
  window.airgapDesktop?.onWindowState?.((front) => { if (front) markOpenChatSeen(); });

  document.addEventListener("visibilitychange", () => {
    saveMobileSession();
    if (!document.hidden) onAppResumed();
    if (!document.hidden && document.documentElement.classList.contains("android-app")) {
      try {
        if (window.Notification && Notification.permission === "default") {
          Notification.requestPermission();
        }
      } catch (_) { /* ignore */ }
    }
  });

  window.addEventListener("resize", () => {
    applyMobileLayout(
      document.documentElement.classList.contains("android-app")
        ? "android"
        : null
    );
  });

  initApp().catch((err) => {
    console.warn("init failed:", err);
    toast("Failed to initialize app", "error");
  });
}
