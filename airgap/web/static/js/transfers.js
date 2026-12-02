/* Airgap Chat UI: Sending files and folders: uploads, drag and drop, paste. (Split from app.js; see main.js for the load order.) */
import { $, ask, escapeHtml, state } from "./core.js";
import { activeLinkTransport, apiGet, apiPost, formatBytes, formatEta, formatSpeed, isPeerLinked, logActivity, toast } from "./api.js";
import { groupById } from "./groups.js";
import { connectPeer, loadMessages, readyToSend, shrinkPhoto } from "./contacts.js";
import { isAndroidApp } from "./render.js";
import { renderMessages } from "./chat.js";
import { peerName } from "./sync.js";
import { openFolderPicker } from "./folders.js";

/* ── "Preparing to send": copying a picked file into Airgap ──
 * A file picked in the page is first copied into Airgap (it can't read
 * the original on its own); a big one on a slow disk takes minutes. Until
 * the transfer starts, the chat shows it with progress and a Cancel. */
export let preparingSeq = 0;
export const preparing = new Map(); // key -> { peer, name, size, sent, started, phase, xhr, speed }

export function preparingHtml(peer) {
  let html = "";
  for (const [key, p] of preparing) {
    if (p.peer !== peer) continue;
    html += `<div class="bubble-row out" data-preparing="${key}">
        <div class="bubble out"><div class="file-bubble preparing">
          <div class="file-icon">⏳</div>
          <div class="file-info">
            <div class="file-name">${escapeHtml(p.name)}</div>
            <div class="file-progress-meta" data-preparing-line>${escapeHtml(preparingLine(p))}</div>
            <div class="progress-track chat-progress"><div class="progress-fill" data-preparing-fill style="width:${preparingPct(p)}%"></div></div>
          </div>
          <button type="button" class="file-cancel" data-cancel-preparing="${key}" title="Cancel" aria-label="Cancel">✕</button>
        </div></div>
      </div>`;
  }
  return html;
}

export function preparingPct(p) {
  return p.size ? Math.min(100, Math.round((p.sent / p.size) * 100)) : 0;
}

export function preparingLine(p) {
  if (p.phase === "starting") return `Starting the transfer… · ${formatBytes(p.size)}`;
  const parts = [`Preparing to send · ${preparingPct(p)}% · ${formatBytes(p.sent)} of ${formatBytes(p.size)}`];
  if (p.speed > 0) {
    parts.push(formatSpeed(p.speed));
    parts.push(formatEta((p.size - p.sent) / p.speed));
  }
  return parts.filter(Boolean).join(" · ");
}

export function showPreparing(key) {
  const p = preparing.get(key);
  const row = $(`[data-preparing="${key}"]`);
  if (!p || !row) {
    if (p && p.peer === state.selectedPeer) renderMessages(state.messageCache || [], { preserveScroll: true });
    return;
  }
  const line = row.querySelector("[data-preparing-line]");
  const fill = row.querySelector("[data-preparing-fill]");
  if (line) line.textContent = preparingLine(p);
  if (fill) fill.style.width = `${preparingPct(p)}%`;
}

export function endPreparing(key) {
  if (!preparing.delete(key)) return;
  $(`[data-preparing="${key}"]`)?.remove();
}

/** POST the file to /api/upload with progress (fetch has no upload progress). */
export function uploadWithProgress(file, key) {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    const p = preparing.get(key);
    if (p) p.xhr = xhr;
    let lastAt = performance.now();
    let lastSent = 0;
    xhr.upload.onprogress = (e) => {
      const cur = preparing.get(key);
      if (!cur) return;
      cur.sent = e.loaded;
      const now = performance.now();
      if (now - lastAt >= 1000) {
        const rate = ((e.loaded - lastSent) * 1000) / (now - lastAt);
        cur.speed = cur.speed ? cur.speed * 0.6 + rate * 0.4 : rate;  // (smoothed)
        lastAt = now;
        lastSent = e.loaded;
      }
      showPreparing(key);
    };
    xhr.upload.onload = () => {
      const cur = preparing.get(key);
      if (cur) { cur.sent = cur.size; cur.phase = "starting"; showPreparing(key); }
    };
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText || "{}"); } catch (_) { /* not JSON */ }
      resolve({ ok: xhr.status >= 200 && xhr.status < 300, status: xhr.status, data });
    };
    xhr.onerror = () => resolve({ ok: false, status: 0, data: {}, error: new Error("network error") });
    xhr.onabort = () => resolve({ ok: false, status: 0, data: {}, aborted: true });
    xhr.open("POST", "/api/upload");
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

/** Upload and send one file. Resolves to "sending", "queued" (the
 *  contact is away; it goes out when they're back) or false. ``quiet``
 *  leaves the progress toasts to the caller (several files at once). */
export async function sendFileToPeer(file, hashId, peerName, { quiet = false } = {}) {
  if (!hashId || !file) return false;
  // Not connected right now is fine: the file waits and goes out when the
  // contact is reachable again, like a message.
  if (!groupById(hashId) && !isPeerLinked(hashId)) await connectPeer(hashId, false);
  if (state.settings?.shrink_photos) file = await shrinkPhoto(file);
  const key = `p${++preparingSeq}`;
  preparing.set(key, { peer: hashId, name: file.name, size: file.size || 0, sent: 0,
    started: Date.now(), phase: "copying", speed: 0, xhr: null });
  if (state.selectedPeer === hashId) {
    state.stickBottom = true;
    renderMessages(state.messageCache || [], { preserveScroll: true });
  }
  try {
    return await uploadAndSend(file, hashId, peerName, quiet, key);
  } finally {
    endPreparing(key);
  }
}

export async function uploadAndSend(file, hashId, peerName, quiet, key) {
  // The desktop app knows where the picked file is: no copy, it's sent
  // straight from there (a 4 GB file starts at once).
  let local = "";
  try { local = window.airgapDesktop?.pathForFile?.(file) || ""; } catch (_) { local = ""; }
  let uploaded = local ? { path: local } : null;
  if (!uploaded) {
    const { ok: upOk, status, data, error, aborted } = await uploadWithProgress(file, key);
    if (aborted) {
      toast(`${file.name} not sent`);
      return false;
    }
    uploaded = upOk ? data : null;
    if (!uploaded?.path) {
      reportUploadFailure(file, status, data, error);
      return false;
    }
  } else {
    const p = preparing.get(key);
    if (p) { p.phase = "starting"; p.sent = p.size; showPreparing(key); }
  }
  return startFileTransfer(uploaded.path, file, hashId, peerName, quiet);
}

export function reportUploadFailure(file, status, uploaded, error) {
  // Say why: "Upload failed" alone can't be acted on.
  const why = uploaded?.error
    || (status === 0
      ? `couldn't read ${file.name} on this device${error?.message ? ` (${error.message})` : ""}. `
        + "If it's still downloading, wait until it's finished, or pick it again from Files"
      : `the app answered ${status}`);
  toast(why.startsWith("Upload failed") ? why : `Upload failed: ${why}`, "error");
  logActivity(`Upload of ${file.name} failed: ${why}`);
}

/** A file or a folder to a group: each member who is your contact gets it. */
export async function sendToGroup(gid, path, { folder = false, quiet = false, label = "" } = {}) {
  const { ok, data } = await apiPost(`/api/groups/${encodeURIComponent(gid)}/transfer`,
    { path, folder }, { silent: true });
  if (!ok) {
    toast(data?.error || "Sending to the group failed", "error");
    return false;
  }
  if (!quiet) {
    const later = data.queued ? ` (${data.queued} when they're back)` : "";
    toast(`Sending ${label} to ${data.sent} member${data.sent === 1 ? "" : "s"}${later}`);
  }
  if (data.skipped?.length) {
    toast(`Not sent to ${data.skipped.join(", ")}: only to members who are your contacts`);
  }
  if (state.selectedGroup === gid) loadMessages();
  return data.queued === data.sent ? "queued" : "sending";
}

export async function startFileTransfer(path, file, hashId, peerName, quiet) {
  if (groupById(hashId)) return sendToGroup(hashId, path, { quiet, label: file.name });
  const { ok, data: sent } = await apiPost("/api/transfer", {
    recipient_hash: hashId,
    path,
    transport: activeLinkTransport(hashId),
  });
  if (!ok) {
    toast(sent?.error || "File send failed", "error");
    return false;
  }
  const queued = sent?.state === "paused";
  if (quiet) {
    // the caller sums up
  } else if (queued) {
    toast(`${peerName || "Contact"} isn't reachable right now — ${file.name} will be sent when they're back`);
  } else {
    toast(`Sending ${file.name}…`);
  }
  if (state.selectedPeer === hashId) loadMessages();
  return queued ? "queued" : "sending";
}

export async function sendFiles(files) {
  if (!state.selectedPeer || !files?.length) return;
  await sendDroppedFiles(files, state.selectedPeer, state.selectedName);
}

export async function sendFolderToPeer(folderPath, hashId, peerName) {
  if (!hashId || !folderPath) return false;
  if (groupById(hashId)) {
    const name = folderPath.split("/").filter(Boolean).pop() || "folder";
    toast(`Zipping ${name}…`);
    return !!(await sendToGroup(hashId, folderPath, { folder: true, label: `${name}.zip` }));
  }
  if (!(await readyToSend(hashId))) return false;
  if (!isPeerLinked(hashId)) {
    toast(`Connecting to ${peerName || "peer"}…`);
    await connectPeer(hashId, false);
    if (!isPeerLinked(hashId)) {
      toast("Cannot send folder — peer not connected");
      return false;
    }
  }
  const folderName = folderPath.split("/").filter(Boolean).pop() || "folder";
  toast(`Zipping and sending ${folderName}…`);
  const { ok, data: sent } = await apiPost("/api/transfer-folder", {
    recipient_hash: hashId,
    path: folderPath,
    transport: activeLinkTransport(hashId),
  });
  if (!ok) {
    toast(sent?.error || "Folder send failed", "error");
    return false;
  }
  toast(`Sending folder ${folderName}.zip…`);
  if (state.selectedPeer === hashId) loadMessages();
  return true;
}

export function openFolderSendPicker(hashId, peerName) {
  state.folderSendTarget = { hashId, peerName };
  openFolderPicker("folder-send");
}

export async function sendDroppedFiles(files, hashId, peerName) {
  const list = [...files].filter((f) => f && f.size >= 0);
  if (!list.length) return;
  if (!groupById(hashId) && !(await readyToSend(hashId))) return;
  if (list.length === 1) {
    await sendFileToPeer(list[0], hashId, peerName);
    return;
  }
  toast(`Preparing ${list.length} files…`);
  let sending = 0;
  let queued = 0;
  for (const file of list) {
    const result = await sendFileToPeer(file, hashId, peerName, { quiet: true });
    if (result === "sending") sending += 1;
    else if (result === "queued") queued += 1;
  }
  if (sending) toast(`Sending ${sending} file${sending === 1 ? "" : "s"}…`);
  if (queued) {
    toast(`${peerName || "Contact"} isn't reachable right now — ${queued} file${queued === 1 ? "" : "s"} will be sent when they're back`);
  }
}

export function setupDragDrop() {
  const contacts = $("#contacts");
  const overlay = $("#drop-overlay");
  if (!contacts) return;

  document.addEventListener("dragenter", (e) => {
    if (!e.dataTransfer?.types?.includes("Files")) return;
    e.preventDefault();
  });

  contacts.addEventListener("dragover", (e) => {
    if (!e.dataTransfer?.types?.includes("Files")) return;
    e.preventDefault();
    const contact = e.target.closest(".contact");
    if (!contact?.dataset.hash) return;
    state.dropTargetHash = contact.dataset.hash;
    overlay?.classList.remove("hidden");
    contacts.querySelectorAll(".contact").forEach((c) => c.classList.remove("drop-target"));
    contact.classList.add("drop-target");
    e.dataTransfer.dropEffect = "copy";
  });

  contacts.addEventListener("dragleave", (e) => {
    if (e.relatedTarget && contacts.contains(e.relatedTarget)) return;
    overlay?.classList.add("hidden");
    contacts.querySelectorAll(".contact.drop-target").forEach((c) => c.classList.remove("drop-target"));
    state.dropTargetHash = null;
  });

  contacts.addEventListener("drop", async (e) => {
    e.preventDefault();
    overlay?.classList.add("hidden");
    contacts.querySelectorAll(".contact.drop-target").forEach((c) => c.classList.remove("drop-target"));
    const contact = e.target.closest(".contact");
    const hashId = contact?.dataset.hash || state.dropTargetHash;
    const peerName = contact?.dataset.name;
    state.dropTargetHash = null;
    if (!hashId || !e.dataTransfer?.files?.length) return;
    try {
      await sendDroppedFiles(e.dataTransfer.files, hashId, peerName);
    } catch (err) {
      console.warn("drop send failed:", err);
      toast("File drop send failed", "error");
    }
  });

  // Drop files or images anywhere in the open chat (header, messages, the
  // message box): they go to that contact. A drop anywhere else does
  // nothing (never opens the file in place of the app).
  const chat = $("#chat-active");
  const chatOverlay = $("#chat-drop-overlay");
  let chatDragDepth = 0;
  const hideChatOverlay = () => {
    chatDragDepth = 0;
    chatOverlay?.classList.add("hidden");
  };
  if (chat) {
    chat.addEventListener("dragenter", (e) => {
      if (!e.dataTransfer?.types?.includes("Files") || !state.selectedPeer) return;
      e.preventDefault();
      chatDragDepth += 1;
      const label = $("#chat-drop-label");
      if (label) {
        label.textContent = `Drop to send to ${state.selectedName || "this contact"}`;
      }
      chatOverlay?.classList.remove("hidden");
    });
    chat.addEventListener("dragover", (e) => {
      if (!e.dataTransfer?.types?.includes("Files") || !state.selectedPeer) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
    });
    chat.addEventListener("dragleave", (e) => {
      if (!e.dataTransfer?.types?.includes("Files")) return;
      chatDragDepth = Math.max(0, chatDragDepth - 1);
      if (!chatDragDepth) chatOverlay?.classList.add("hidden");
    });
    chat.addEventListener("drop", async (e) => {
      if (!e.dataTransfer?.types?.includes("Files")) return;
      e.preventDefault();
      hideChatOverlay();
      if (!state.selectedPeer || !e.dataTransfer.files?.length) return;
      try {
        await sendFiles(e.dataTransfer.files);
      } catch (err) {
        console.warn("chat drop failed:", err);
        toast("File drop send failed", "error");
      }
    });
  }
  document.addEventListener("dragover", (e) => {
    if (e.dataTransfer?.types?.includes("Files")) e.preventDefault();
  });
  document.addEventListener("drop", (e) => {
    if (e.dataTransfer?.types?.includes("Files")) e.preventDefault();
    hideChatOverlay();
  });
  window.addEventListener("dragend", hideChatOverlay);
}

/** Files or an image on the clipboard (Ctrl+V / Cmd+V in the chat):
 *  a screenshot gets a readable name instead of "image.png". */
export function filesFromClipboard(e) {
  const data = e.clipboardData;
  if (!data) return [];
  const files = [...(data.files || [])];
  if (!files.length) {
    for (const item of data.items || []) {
      if (item.kind === "file") {
        const f = item.getAsFile();
        if (f) files.push(f);
      }
    }
  }
  const d = new Date();  // (local time, like a screenshot's own name)
  const two = (n) => String(n).padStart(2, "0");
  const stamp = `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} `
    + `${two(d.getHours())}-${two(d.getMinutes())}-${two(d.getSeconds())}`;
  return files.map((f, i) => {
    const generic = !f.name || /^image\.(png|jpe?g|gif|webp|bmp)$/i.test(f.name);
    if (!generic || !f.type.startsWith("image/")) return f;
    const ext = (f.type.split("/")[1] || "png").replace("jpeg", "jpg").split("+")[0];
    const name = `Pasted image ${stamp}${files.length > 1 ? ` (${i + 1})` : ""}.${ext}`;
    try {
      return new File([f], name, { type: f.type, lastModified: Date.now() });
    } catch (_) {
      return f;
    }
  });
}

export function setupPasteToSend() {
  document.addEventListener("paste", async (e) => {
    if (!state.selectedPeer || $("#chat-active")?.classList.contains("hidden")) return;
    // Only in the chat itself (the message box or the conversation), never
    // in other fields (search, settings, dialogs).
    const t = e.target;
    const inChat = t === document.body || t === $("#msg-input")
      || !!(t instanceof Element && t.closest("#messages"));
    if (!inChat) return;
    const files = filesFromClipboard(e);
    if (!files.length) return;  // (text: pasted as usual)
    e.preventDefault();
    const name = state.selectedName || "this contact";
    const what = files.length === 1 ? `“${files[0].name}”` : `${files.length} files`;
    if (!(await ask(`Send ${what} to ${name}?`, { ok: "Send" }))) return;
    try {
      await sendFiles(files);
    } catch (err) {
      console.warn("paste send failed:", err);
      toast("Could not send the pasted file", "error");
    }
  });
}

/* ── Render ── */
export async function loadSerialSettings(selectedPort, selectedBaud) {
  const portEl = $("#set-serial-port");
  const baudEl = $("#set-serial-baud");
  if (!portEl || !baudEl) return;
  try {
    const [portsRes, baudRes] = await Promise.all([
      apiGet("/api/serial/ports", { fallback: { ports: [], group: {} } }),
      apiGet("/api/serial/baud-rates", { fallback: { rates: [115200] } }),
    ]);
    const portsData = portsRes.data || { ports: [], group: {} };
    const baudData = baudRes.data || { rates: [115200] };
    const ports = portsData.ports || [];
    const group = portsData.group || {};
    const android = isAndroidApp();
    const inUse = state.transportStatus?.serial?.active ? state.transportStatus.serial.port : "";
    const inUseName = ports.find((p) => p.device === inUse)?.description || inUse;
    // "Automatic" (empty value): the adapter plugged in most recently.
    const auto = android
      ? `Automatic — the adapter plugged in${inUseName ? ` (now: ${inUseName})` : ""}`
      : "Automatic (default port)";
    portEl.innerHTML = `<option value="" ${selectedPort ? "" : "selected"}>${escapeHtml(auto)}</option>`
      + ports.map((p) => {
          const access = p.accessible ? "" : android ? " — allow when asked" : " — no permission";
          return `<option value="${escapeHtml(p.device)}" ${p.device === selectedPort ? "selected" : ""}>${escapeHtml(p.description)}${access}</option>`;
        }).join("");
    if (selectedPort && !ports.some((p) => p.device === selectedPort)) {
      portEl.innerHTML += `<option value="${escapeHtml(selectedPort)}" selected>${escapeHtml(selectedPort)} (saved, not plugged in)</option>`;
    }
    $("#btn-serial-forget")?.classList.toggle("hidden", !selectedPort);
    const hintEl = $("#set-serial-hint");
    const serialErr = state.transportStatus?.serial?.error;
    if (hintEl && android) {
      hintEl.textContent = serialErr && $("#set-enable-serial")?.checked
        ? serialErr
        : ports.some((p) => !p.accessible)
          ? "Pick the adapter and save: Android asks once to allow Airgap to use it (or accept Airgap when you plug it in). It opens by itself then."
          : "USB serial adapters (FTDI, CP210x, CH340, PL2303, Arduino/ESP32 boards) work through the phone's USB port (USB-C OTG). Both sides need serial on and the same baud rate.";
    } else if (hintEl) {
      if (group.needs_relogin && group.group) {
        hintEl.textContent = `You are in '${group.group}' but this session has not picked it up — restart via ./run.sh web or log out/in.`;
      } else if (group.group && !group.in_session && !group.in_account) {
        hintEl.textContent = `Add your user to '${group.group}' (Arch: uucp, Debian/Ubuntu: dialout), log out/in, then restart Airgap.`;
      } else if (ports.length && ports.every((p) => !p.accessible) && group.group) {
        // (Linux only: Windows and macOS have no serial device groups.)
        hintEl.textContent = `Serial device(s) detected but not readable — check ${group.group} group permissions.`;
      } else if (serialErr && $("#set-enable-serial")?.checked) {
        hintEl.textContent = serialErr;
      } else {
        hintEl.textContent = "Both sides need serial on with the same baud rate. Only contacts connect over the radio.";
      }
    }
    baudEl.innerHTML = (baudData.rates || [115200]).map((r) =>
      `<option value="${r}" ${r === selectedBaud ? "selected" : ""}>${r}</option>`
    ).join("");
  } catch (_) {
    portEl.innerHTML = `<option value="${escapeHtml(selectedPort)}">${escapeHtml(selectedPort || "—")}</option>`;
    baudEl.innerHTML = `<option value="57600">57600</option>`;
  }
}
