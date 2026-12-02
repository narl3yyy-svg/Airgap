/* Airgap Chat UI: Contacts, discovered peers, Tor and serial status. (Split from app.js; see main.js for the load order.) */
import { $, ask, state, writeClipboard } from "./core.js";
import { apiPost, fetchStatus, formatSpeed, toast } from "./api.js";

/* Settings → Serial: what the radio link is doing (live). */
// Throughput on the radio right now, from two samples of its counters.
export let serialSample = null;
export function serialThroughput(link) {
  const now = Date.now();
  const prev = serialSample;
  serialSample = { at: now, out: link.bytes_out || 0, in: link.bytes_in || 0 };
  if (!prev || now - prev.at < 1000 || now - prev.at > 15000) return "";
  const secs = (now - prev.at) / 1000;
  const up = Math.max(0, (serialSample.out - prev.out) / secs);
  const down = Math.max(0, (serialSample.in - prev.in) / secs);
  return ` · now ↑ ${formatSpeed(up) || "0 B/s"} ↓ ${formatSpeed(down) || "0 B/s"}`;
}

/** The radios hear each other but no session forms: say why (the radio
 *  only connects contacts, and the same Wi-Fi/LAN comes first). */
export function radioQuietReason(serial) {
  const names = (list) => list.join(", ");
  const onLan = serial.radio_on_lan || [];
  const noKey = serial.radio_no_key || [];
  if (serial.contacts === 0) {
    return "Hearing another radio, but you have no contacts: the radio only connects contacts. "
      + "Pair with that device first (Pair, or Add Contact).";
  }
  if (serial.radio_calls > 0) {
    return "Hearing the other radio — connecting… (only a device that is one of your contacts connects)";
  }
  if (onLan.length) {
    return `Hearing the other radio. Not needed now: ${names(onLan)} ${onLan.length === 1 ? "is" : "are"} `
      + "connected over your Wi-Fi/LAN, which comes first. The radio takes over by itself when that "
      + "connection goes (to try it, turn Wi-Fi/Ethernet off on one device).";
  }
  if (noKey.length) {
    return `Hearing the other radio, but ${names(noKey)} ${noKey.length === 1 ? "hasn't" : "haven't"} `
      + "connected with you even once yet, so the radio can't recognise them. Connect once "
      + "(Wi-Fi, VPN or internet), or pair in person, then the radio works.";
  }
  return "Hearing the other radio — your contacts are connected another way already.";
}

export function renderSerialLink(serial) {
  const el = $("#serial-link-status");
  if (!el) return;
  const link = serial?.link || {};
  if (!serial || !serial.active || !Object.keys(link).length) {
    el.textContent = "";
    el.className = "net-status";
    serialSample = null;
    return;
  }
  const kb = (n) => (n >= 10240 ? `${Math.round(n / 1024)} KB` : `${n} B`);
  const ago = link.last_rx ? Math.max(0, Math.round(Date.now() / 1000 - link.last_rx)) : null;
  const peers = serial.peers || [];
  const lines = [
    peers.length
      ? `Connected over the radio: ${peers.join(", ")}`
      : link.packets_in
        ? radioQuietReason(serial)
        : "Port open — nothing heard from the other radio yet",
    `Sent ${kb(link.bytes_out || 0)} · received ${kb(link.bytes_in || 0)} · ${link.packets_in || 0} good / ${link.bad_packets || 0} bad packets · ${link.resent || 0} resent`
      + (ago !== null ? ` · last heard ${ago}s ago` : "")
      + serialThroughput(link)
      + (link.rate ? ` · pace ${formatSpeed(link.rate)}` : ""),
  ];
  if ((link.bytes_in || 0) > 200 && !link.packets_in) {
    lines.push("Data arrives but none of it is readable: check both sides use the same baud rate, and the radios are in transparent serial mode.");
  } else if ((link.bytes_out || 0) > 2000 && !(link.bytes_in || 0)) {
    lines.push("Nothing comes back: is the other phone's serial on, with the same baud rate? Are the radios paired (same channel / net ID / air speed)?");
  }
  el.textContent = lines.join("\n");
  el.className = `net-status ${peers.length ? "ok" : ""}`;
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
