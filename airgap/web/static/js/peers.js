/* Airgap Chat UI: Contacts, discovered peers, Tor and serial status. (Split from app.js; see main.js for the load order.) */
import { $, ask, escapeHtml, state, writeClipboard } from "./core.js";
import { morphHtml } from "./morph.js";
import { apiPost, fetchStatus, formatSpeed, toast } from "./api.js";

/* Settings → Serial: what the serial device is doing (live). */
// Throughput right now, from two samples of the line's counters (at least a
// second apart; the last figure stays until the next one).
let serialSample = null;
let serialRates = null;
export function serialThroughput(link) {
  const now = Date.now();
  const prev = serialSample;
  if (prev && now - prev.at < 1000) return serialRates;
  serialSample = { at: now, out: link.bytes_out || 0, in: link.bytes_in || 0 };
  if (!prev || now - prev.at > 15000) {
    serialRates = null;
    return null;
  }
  const secs = (now - prev.at) / 1000;
  serialRates = {
    up: Math.max(0, (serialSample.out - prev.out) / secs),
    down: Math.max(0, (serialSample.in - prev.in) / secs),
  };
  return serialRates;
}

const ROUTE_PILLS = { radio: "Serial", network: "Wi-Fi / mobile", waiting: "Waiting", both: "Checking" };

function serialSummary(dot, title, detail) {
  return `<div class="serial-summary"><span class="status-dot ${dot}"></span><div>`
    + `<strong>${escapeHtml(title)}</strong><small>${escapeHtml(detail)}</small></div></div>`;
}

function serialStat(label, value, tone = "") {
  return `<div class="serial-stat ${tone}"><span>${escapeHtml(label)}</span><b>${escapeHtml(value)}</b></div>`;
}

/** Each contact: which way it is reached now, and why (core/radio/device.py). */
export function serialRoutesHtml(contacts) {
  if (!contacts?.length) return "";
  return `<ul class="serial-routes">${contacts.map((c) => `<li class="serial-route">`
    + `<span class="serial-route-name">${escapeHtml(c.name)}</span>`
    + `<span class="route-pill ${escapeHtml(c.state)}">${escapeHtml(ROUTE_PILLS[c.state] || c.state)}</span>`
    + `<small>${escapeHtml(c.text)}</small></li>`).join("")}</ul>`;
}

export function renderSerialLink(serial) {
  const el = $("#serial-link-status");
  if (!el) return;
  const lineEl = $("#serial-line-stats");
  const link = serial?.link || {};
  if (!serial || !serial.active) {
    serialSample = serialRates = null;
    if (lineEl) lineEl.textContent = "";
    morphHtml(el, !serial
      ? serialSummary("", "Off", "Your contacts are reached over Wi-Fi or mobile data.")
      : serialSummary("pending", "Not open", serial.error || "Plug in the adapter, or pick it below and save."));
    return;
  }
  const peers = serial.peers || [];
  const ago = link.last_rx ? Math.max(0, Math.round(Date.now() / 1000 - link.last_rx)) : null;
  const title = peers.length ? `Connected · ${peers.join(", ")}`
    : link.packets_in ? "Hearing the other side" : "Listening";
  const dot = peers.length ? "online" : link.packets_in ? "pending" : "";
  const rates = serialThroughput(link);
  const loss = typeof link.loss === "number" && link.packets_in ? link.loss : null;
  const delivered = loss === null ? "—" : `${Math.round((1 - loss) * 100)}%`;
  const tone = loss === null ? "" : loss <= 0.05 ? "good" : loss >= 0.15 ? "poor" : "";
  let html = serialSummary(dot, title, `${serial.port || "Automatic"} · ${serial.baud} baud`);
  html += `<div class="serial-stats">`
    + serialStat("Sending", rates ? formatSpeed(rates.up) || "0 B/s" : "—")
    + serialStat("Receiving", rates ? formatSpeed(rates.down) || "0 B/s" : "—")
    + serialStat("Delivered", delivered, tone)
    + serialStat("Last heard", ago === null ? "—" : ago < 2 ? "now" : `${ago} s ago`)
    + `</div>`;
  if ((link.bytes_in || 0) > 200 && !link.packets_in) {
    html += `<p class="serial-warning">Data arrives but none of it is readable: check both sides use the same baud rate, and the radios pass data through unchanged (transparent mode).</p>`;
  } else if ((link.bytes_out || 0) > 2000 && !(link.bytes_in || 0)) {
    html += `<p class="serial-warning">Nothing comes back: is the other device's serial on, with the same baud rate? Are the radios set to talk to each other (same channel, network ID and air speed)?</p>`;
  }
  html += serialRoutesHtml(serial.contacts)
    || `<p class="serial-warning">No contacts yet: the serial device only connects contacts. Pair first (Pair, or Add Contact).</p>`;
  morphHtml(el, html);
  if (lineEl) {
    const kb = (n) => (n >= 10240 ? `${Math.round(n / 1024)} KB` : `${n} B`);
    lineEl.textContent = [
      `Sent ${kb(link.bytes_out || 0)} · received ${kb(link.bytes_in || 0)}`,
      `${link.packets_in || 0} good / ${link.bad_packets || 0} damaged packets · ${link.resent || 0} resent`,
      link.rate ? `Pace ${formatSpeed(link.rate)} · answer time ${Math.round((link.rtt || 0) * 1000)} ms` : "",
      link.datagrams_out || link.datagrams_in
        ? `Call packets ${link.datagrams_out || 0} sent / ${link.datagrams_in || 0} received · ${link.datagrams_dropped || 0} too late to send`
        : "",
    ].filter(Boolean).join("\n");
  }
}

/* Your Tor address under your hash ID: shortened, tap copies all of it. */
export function shortOnion(onion) {
  const id = (onion || "").replace(/\.onion$/, "");
  return id.length > 20 ? `${id.slice(0, 10)}…${id.slice(-6)}.onion` : onion;
}

export function renderMyOnion(tor) {
  const el = $("#me-onion");
  if (!el) return;
  state.torEnabled = !!(tor && tor.enabled);
  const onion = tor && tor.enabled && tor.state === "ready" ? (tor.onion || "") : "";
  el.dataset.fullOnion = onion;
  el.textContent = onion ? `Tor: ${shortOnion(onion)}` : "";
  el.classList.toggle("hidden", !onion);
}

export async function copyMyOnion() {
  const onion = $("#me-onion")?.dataset.fullOnion || "";
  if (!onion) return;
  try {
    await writeClipboard(onion);
    toast("Tor address copied — share it only with people you add");
  } catch (_) {
    toast(onion);
  }
}

export async function newTorAddress() {
  if (!(await ask("Make a new Tor address? Contacts you're connected to get it at once; "
    + "anyone else you gave the old one to will need the new one.", { ok: "New address" }))) return;
  const btn = $("#tor-new-address");
  if (btn) btn.disabled = true;
  try {
    const { ok, data } = await apiPost("/api/tor/new-address", {});
    if (!ok) {
      toast(data?.error || "Could not make a new Tor address", "error");
      return;
    }
    toast("New Tor address ready");
    await fetchStatus();
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* Settings → Network: Tor. */
export function renderTorStatus(tor) {
  const el = $("#tor-status");
  if (tor) renderMyOnion(tor);  // (your address under your hash ID, once Tor is ready)
  if (!el || !tor) return;
  let text = "";
  let ok = false;
  if (!tor.enabled) text = "Off.";
  else if (tor.state === "ready") {
    ok = true;
    text = "Tor: connected. Your contacts can reach you from any network.";
  } else if (tor.state === "starting") {
    // (Tor's own words for the step it's on, and any warning: e.g. a network blocking Tor.)
    text = `Tor: connecting to the Tor network… ${tor.progress || 0}%${tor.detail ? ` — ${tor.detail}` : ""}`;
  }
  else if (tor.state === "unavailable") text = `Tor: ${tor.detail || "not available"}`;
  else if (tor.state === "error") text = `Tor: problem — ${tor.detail || "retrying"}`;
  else text = "Tor: starting…";
  el.textContent = text;
  el.className = `net-status ${ok ? "ok" : ""}`;
  $("#tor-new-address-section")?.classList.toggle("hidden", !ok);
}

/* ── Group chats ── */
export const GROUP_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></svg>';

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  // Live radio stats while Settings → Serial is open.
  setInterval(() => {
    const panel = document.querySelector('.settings-panel[data-panel="serial"]');
    const modal = $("#settings-window");
    if (panel?.classList.contains("active") && modal && !modal.classList.contains("hidden")) {
      fetchStatus();
    }
  }, 3000);
}
