/* Airgap Chat UI: updates. Check for a newer Airgap (when you tap Check for
 * updates, and now and then by itself unless that's turned off), offer it,
 * and install it in the apps: the node downloads it and checks the release
 * signature; the desktop app checks it again and runs the installer; the
 * Android app hands the APK to the system installer. */
import { $, state } from "./core.js";
import { apiGet, apiPost, formatBytes } from "./api.js";

const AUTO_FIRST_MS = 20_000; // (after Airgap starts: not in the way of connecting)
const AUTO_EVERY_MS = 6 * 60 * 60_000;
const LATER_KEY = "airgap-update-later";
const LATER_MS = 24 * 60 * 60_000;
const DOWNLOAD_MAX_MS = 60 * 60_000;

let running = null; // the download + install under way (one at a time)
const listeners = new Set();
let autoStarted = false;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** What installs updates here: "desktop", "android" or "" (you do). */
export function installer() {
  if (typeof window.airgapDesktop?.installUpdate === "function") return "desktop";
  if (typeof window.AirgapAndroid?.installUpdate === "function") return "android";
  return "";
}

function installable(data) {
  return !!(data?.newer && data.can_install && installer());
}

function report(text, percent) {
  listeners.forEach((fn) => {
    try {
      fn(text, percent);
    } catch (_) { /* (one view's problem) */ }
  });
}

/** Download the update the last check found, then install it. Resolves
 * { ok, message }. A second call joins the one under way. */
export function downloadAndInstall(version, progress) {
  if (typeof progress === "function") listeners.add(progress);
  if (!running) {
    running = downloadThenInstall(version).finally(() => {
      running = null;
      listeners.clear();
    });
  }
  return running;
}

async function downloadThenInstall(version) {
  report("Downloading…", 0);
  const { ok, data } = await apiPost("/api/update/download", {}, { silent: true });
  if (!ok) return { ok: false, message: data?.error || "Couldn't download the update" };
  const deadline = Date.now() + DOWNLOAD_MAX_MS;
  let misses = 0;
  for (;;) {
    await sleep(500);
    const res = await apiGet("/api/update/status", { fallback: {} });
    if (!res.ok) {
      if (++misses > 20) return { ok: false, message: "The download stopped" };
      continue;
    }
    misses = 0;
    const st = res.data || {};
    const percent = st.total ? Math.min(100, Math.round((100 * st.done) / st.total)) : null;
    if (st.state === "downloading") {
      if (Date.now() > deadline) return { ok: false, message: "The download is taking too long. Try again later." };
      report(`Downloading… ${percent ?? 0}%`, percent);
      continue;
    }
    if (st.state !== "ready") return { ok: false, message: st.error || "The download failed" };
    break;
  }
  report("Downloaded and verified. Installing…", 100);
  if (installer() === "desktop") {
    try {
      // (Windows and macOS: Airgap closes here and opens again as the new
      // version. Linux: the system asks for your password first.)
      const res = await window.airgapDesktop.installUpdate(version);
      if (res?.ok) return { ok: true, message: "Installed. Airgap is restarting…" };
      return { ok: false, message: res?.message || "The update wasn't installed" };
    } catch (_) {
      return { ok: false, message: "The update couldn't be installed" };
    }
  }
  try {
    const message = window.AirgapAndroid.installUpdate();
    return { ok: true, message: message || "" };
  } catch (_) {
    return { ok: false, message: "Could not open the update" };
  }
}

function installLabel(data) {
  return `Update to ${data.latest}${data.size ? ` (${formatBytes(data.size)})` : ""}`;
}

/* ── Settings → General (and the release notes): Check for updates ── */

export function wireUpdateBox(box) {
  const status = box.querySelector("[data-update-status]");
  const install = box.querySelector("[data-update-install]");
  const page = box.querySelector("[data-update-page]");
  const bar = box.querySelector("[data-update-progress]");
  const fill = bar?.querySelector(".progress-fill");
  const check = box.querySelector("[data-update-check]");
  let found = null;
  const say = (text, newer = false) => {
    status.textContent = text;
    status.classList.toggle("newer", newer);
  };
  check?.addEventListener("click", async () => {
    check.disabled = true;
    install.classList.add("hidden");
    page.classList.add("hidden");
    say("Checking…");
    const { ok, data } = await apiGet("/api/update/check", { fallback: {} });
    check.disabled = false;
    if (!ok) {
      say(data?.error || "Couldn't check for updates");
      return;
    }
    if (!data.newer) {
      say(`You have the latest version (${data.current}).`);
      return;
    }
    found = data;
    say(`Airgap ${data.latest} is available (you have ${data.current}).`, true);
    if (installable(data)) {
      install.textContent = installLabel(data);
      install.classList.remove("hidden");
    } else {
      page.href = data.page;
      page.classList.remove("hidden");
    }
  });
  install?.addEventListener("click", async () => {
    if (!found) return;
    install.disabled = true;
    check.disabled = true;
    bar?.classList.remove("hidden");
    const res = await downloadAndInstall(found.latest, (text, percent) => {
      say(text, true);
      if (fill && percent != null) fill.style.width = `${percent}%`;
    });
    bar?.classList.add("hidden");
    install.disabled = false;
    check.disabled = false;
    if (res.message || !res.ok) say(res.message || "The update wasn't installed", res.ok);
  });
}

/* ── Now and then: offer a new version (the bar at the top) ── */

function laterFor(version) {
  try {
    const later = JSON.parse(localStorage.getItem(LATER_KEY) || "null");
    return !!later && later.version === version && Date.now() < Number(later.until || 0);
  } catch (_) {
    return false;
  }
}

function offer(data) {
  const bar = $("#update-offer");
  const text = $("#update-offer-text");
  const install = $("#btn-update-offer-install");
  const later = $("#btn-update-offer-later");
  if (!bar || !text || !install || !later) return;
  text.textContent = `Airgap ${data.latest} is available${data.size ? ` (${formatBytes(data.size)})` : ""}.`;
  install.textContent = "Update";
  install.disabled = false;
  later.disabled = false;
  // (Assigned, not added: offering again replaces the handlers.)
  install.onclick = async () => {
    install.disabled = true;
    later.disabled = true;
    const res = await downloadAndInstall(data.latest, (t) => { text.textContent = t; });
    if (res.ok) {
      text.textContent = res.message || "Installing…";
      if (installer() === "android") setTimeout(() => bar.classList.add("hidden"), 8000);
      return;
    }
    text.textContent = res.message || "The update wasn't installed";
    install.textContent = "Try again";
    install.disabled = false;
    later.disabled = false;
  };
  later.onclick = () => {
    try {
      localStorage.setItem(LATER_KEY, JSON.stringify({ version: data.latest, until: Date.now() + LATER_MS }));
    } catch (_) { /* (private mode: it asks again next time) */ }
    bar.classList.add("hidden");
  };
  bar.classList.remove("hidden");
}

async function autoCheck() {
  if (state.settings?.auto_update_check === false || running) return;
  if (!$("#update-offer")?.classList.contains("hidden")) return; // (already offered)
  const { ok, data } = await apiGet("/api/update/check", { fallback: {} });
  if (!ok || !installable(data) || laterFor(data.latest)) return;
  offer(data);
}

/** In the apps (desktop, Android): look for a new version now and then. */
export function startAutoUpdateCheck() {
  if (autoStarted || !installer()) return;
  autoStarted = true;
  setTimeout(autoCheck, AUTO_FIRST_MS);
  const id = setInterval(autoCheck, AUTO_EVERY_MS);
  state.timers?.push(id);
}
