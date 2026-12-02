/* Airgap Chat UI: Pairing (QR code, link, NFC). (Split from app.js; see main.js for the load order.) */
import { $, closeModal, openModal, state, writeClipboard } from "./core.js";
import { apiGet, apiPost, logActivity, setInputValue, toast } from "./api.js";
import { loadPeers } from "./ws.js";
import { androidBridge } from "./groups.js";
import { submitVerifyCode } from "./contacts.js";
import { selectPeer } from "./render.js";

export function androidHas(method) {
  const b = androidBridge();
  return !!(b && typeof b[method] === "function");
}

export function renderPairQr(uri, box = $("#pair-qr")) {
  if (!box) return;
  box.innerHTML = "";
  if (typeof window.qrcode !== "function") {
    box.textContent = "QR unavailable — use Copy link";
    return;
  }
  try {
    const qr = window.qrcode(0, "M");
    qr.addData(uri);
    qr.make();
    const img = document.createElement("img");
    img.alt = "Pairing QR code";
    img.src = qr.createDataURL(6, 2);
    box.appendChild(img);
  } catch (err) {
    box.textContent = "Code too long for QR — use Copy link";
  }
}

export async function refreshPairCode() {
  const { ok, data } = await apiGet("/api/pairing/card", { silent: false, fallback: null });
  if (!ok || !data?.uri) {
    toast(data?.error || "Could not create pairing code", "error");
    return;
  }
  state.pairUri = data.uri;
  renderPairQr(data.uri);
  const hashEl = $("#pair-my-hash");
  if (hashEl) hashEl.textContent = (data.hash_id || "").replace(/(.{4})/g, "$1 ").trim();
  const hint = $("#pair-qr-hint");
  if (hint && data.expires) {
    const mins = Math.max(1, Math.round((data.expires * 1000 - Date.now()) / 60000));
    hint.textContent = `Let the other person scan this. Valid for ${mins} minutes, works once.`;
  }
  if (androidHas("setPairingCard")) {
    try { androidBridge().setPairingCard(data.uri); } catch (_) { /* ignore */ }
  }
}

export function setNfcStatus(text, kind = "info") {
  const el = $("#pair-nfc-status");
  if (!el) return;
  el.textContent = text;
  el.dataset.kind = kind;
  el.classList.toggle("hidden", !text);
}

export async function openPairModal() {
  const modal = $("#pair-modal");
  if (!modal) return;
  setInputValue("pair-code-input", "");
  setNfcStatus("");
  $("#pair-share")?.classList.toggle("hidden", !androidHas("shareText") && !navigator.share);
  $("#pair-scan")?.classList.toggle(
    "hidden",
    !androidHas("scanQrCode") && !("BarcodeDetector" in window && navigator.mediaDevices)
  );
  const nfcOk = androidHas("isNfcAvailable") && androidBridge().isNfcAvailable();
  $("#pair-nfc")?.classList.add("hidden");
  state.nfcPaired = false;
  openModal(modal);
  await refreshPairCode();
  if (nfcOk) startNfcScan();
}

export function closePairModal() {
  stopPairCamera();
  if (androidHas("setPairingCard")) {
    try { androidBridge().setPairingCard(""); } catch (_) { /* ignore */ }
  }
  if (androidHas("stopNfcScan")) {
    try { androidBridge().stopNfcScan(); } catch (_) { /* ignore */ }
  }
  closeModal($("#pair-modal"));
}

export async function importPairCode(code, { source = "link" } = {}) {
  const text = (code || "").trim();
  if (!text) {
    toast("Paste or scan a pairing code first", "error");
    return false;
  }
  const { ok, data } = await apiPost(
    "/api/pairing/import",
    { code: text, in_person: source === "qr" },  // scanned from their screen
    { silent: true }
  );
  if (!ok) {
    toast(data?.error || "That pairing code did not work", "error");
    return false;
  }
  toast(`Paired with ${data.name || data.hash_id?.slice(0, 8)}${source === "nfc" ? " via NFC" : ""}`
    + (data.verified ? " — verified" : ""));
  logActivity(`Paired with ${data.name || data.hash_id?.slice(0, 8)} (${source})`);
  state.peerTab = "trusted";
  document.querySelectorAll(".peer-tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === "trusted"));
  await loadPeers();
  closePairModal();
  selectPeer(data.hash_id, data.name || data.hash_id.slice(0, 8));
  return true;
}

// A copied or shared link can reach anyone: pairing through it must not
// count as "verified in person".
export function markPairLinkShared() {
  if (state.pairUri) apiPost("/api/pairing/shared", { uri: state.pairUri }, { silent: true });
}

export async function copyPairLink() {
  if (!state.pairUri) return;
  markPairLinkShared();
  try {
    await writeClipboard(state.pairUri);
    toast("Pairing link copied — send it over a channel you trust");
  } catch (_) {
    setInputValue("pair-code-input", state.pairUri);
    toast("Copy failed — the link is in the text box", "error");
  }
}

export async function sharePairLink() {
  if (!state.pairUri) return;
  markPairLinkShared();
  if (androidHas("shareText")) {
    androidBridge().shareText("My Airgap pairing link", state.pairUri);
  } else if (navigator.share) {
    try { await navigator.share({ title: "Airgap pairing", text: state.pairUri }); } catch (_) { /* cancelled */ }
  }
}

export let pairCameraStream = null;
export let pairCameraTimer = null;
export let pairCameraVideo = null;

export function stopPairCamera() {
  if (pairCameraTimer) clearInterval(pairCameraTimer);
  pairCameraTimer = null;
  if (pairCameraStream) pairCameraStream.getTracks().forEach((t) => t.stop());
  pairCameraStream = null;
  pairCameraVideo?.classList.add("hidden");
  pairCameraVideo = null;
}

/** Scan a QR code that starts with ``prefix``: the Android scanner, or
 *  the browser's camera in ``video``. Android answers through
 *  window.onAndroidQrResult, which routes the code by its prefix. */
export async function scanQr(video, prefix, onHit) {
  if (androidHas("scanQrCode")) {
    androidBridge().scanQrCode();
    return;
  }
  if (!("BarcodeDetector" in window)) {
    toast("QR scanning is not supported in this browser", "error");
    return;
  }
  stopPairCamera();
  try {
    pairCameraStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
  } catch (_) {
    toast("Camera permission denied", "error");
    return;
  }
  pairCameraVideo = video;
  video.srcObject = pairCameraStream;
  video.classList.remove("hidden");
  await video.play();
  const detector = new window.BarcodeDetector({ formats: ["qr_code"] });
  pairCameraTimer = setInterval(async () => {
    try {
      const codes = await detector.detect(video);
      const hit = codes.find((c) => (c.rawValue || "").startsWith(prefix));
      if (hit) {
        stopPairCamera();
        await onHit(hit.rawValue);
      }
    } catch (_) { /* keep scanning */ }
  }, 400);
}

export function scanPairQr() {
  if (!androidHas("scanQrCode") && !("BarcodeDetector" in window)) {
    toast("QR scanning is not supported in this browser — paste the link instead", "error");
    return;
  }
  scanQr($("#pair-camera"), "airgap://pair#", (code) => importPairCode(code, { source: "qr" }));
}

export function startNfcScan() {
  if (!androidHas("startNfcScan")) return;
  const btn = $("#pair-nfc");
  const result = String(androidBridge().startNfcScan());
  if (result === "off") {
    setNfcStatus("NFC is turned off. Turn it on to pair by tapping phones.", "error");
    if (btn) {
      btn.textContent = "Open NFC settings";
      btn.dataset.mode = "settings";
      btn.classList.remove("hidden");
    }
    return;
  }
  if (result !== "ok") return;
  if (btn) {
    btn.dataset.mode = "";
    btn.classList.add("hidden");
  }
  setNfcStatus("NFC ready — open this Pair screen on the other phone too and hold the phones back to back.");
}

export function onNfcButton() {
  const btn = $("#pair-nfc");
  if (btn?.dataset.mode === "settings" && androidHas("openNfcSettings")) {
    androidBridge().openNfcSettings();
    return;
  }
  startNfcScan();
}

// ── Verified contacts (safety numbers) ──

export const VERIFY_PREFIX = "airgap://verify#";

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  // Coming back from Android's NFC settings: try again automatically.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && $("#pair-modal")?.classList.contains("open")
        && $("#pair-nfc")?.dataset.mode === "settings") {
      startNfcScan();
    }
  });

  // Called by the Android app (MainActivity) — see AirgapBridge.kt.
  window.onAndroidQrResult = (text) => {
    if (!text) return;
    if (text.startsWith(VERIFY_PREFIX)) {
      submitVerifyCode(text);
    } else {
      importPairCode(text, { source: "qr" });
    }
  };
}
