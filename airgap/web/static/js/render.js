/* Airgap Chat UI: Rendering: status, contacts, file bubbles, albums. (Split from app.js; see main.js for the load order.) */
import { $, ACTIVE_TRANSFER_STATES, ask, escapeHtml, hashColor, mediaMsgType, mergeTransferMeta, onLongPress, state, writeClipboard } from "./core.js";
import { activeLinkTransport, apiGet, apiPost, avatarInner, avatarUrl, clearUnread, fetchStatus, formatBytes, formatDate, inTransferCooldown, isPeerLinked, setAvatar, setCheckbox, setInputValue, setSelectValue, syncLinksFromStatus, toast, transferProgressLine, transportBadge, unreadCount } from "./api.js";
import { loadPeers } from "./ws.js";
import { renderMyOnion, renderSerialLink, renderTorStatus } from "./peers.js";
import { renderGroups, trustPeer } from "./groups.js";
import { applyClockVisibility, connectPeer, loadMessages, openContactMenu, refreshPeerStatus } from "./contacts.js";
import { loadSerialSettings } from "./transfers.js";
import { messageForTransfer, stopSelecting } from "./messages.js";
import { closeChatSearch, renderMessages } from "./chat.js";
import { refreshPhonePrivacy } from "./privacy.js";
import { closeSidebarMobile, saveMobileSession, setAndroidView, toggleNtpField } from "./ui.js";
import { settingsPayload } from "./events.js";

export async function loadInterfaces(selectEl, selectedIp) {
  if (!selectEl) return;
  const { ok, data } = await apiGet("/api/interfaces", { fallback: { interfaces: [] } });
  state.interfaces = ok ? (data?.interfaces || []) : [];
  // "Automatic" keeps working when the phone changes networks; pinning an IP
  // only makes sense for multi-homed desktops.
  const opts = ['<option value="">Automatic (recommended)</option>'];
  let found = !selectedIp;
  for (const i of state.interfaces) {
    const sel = i.ip === selectedIp;
    found = found || sel;
    opts.push(`<option value="${escapeHtml(i.ip)}" ${sel ? "selected" : ""}>${escapeHtml(i.label)}</option>`);
  }
  if (!found) {
    opts.push(`<option value="${escapeHtml(selectedIp)}" selected>${escapeHtml(selectedIp)} (not currently present)</option>`);
  }
  selectEl.innerHTML = opts.join("");
  if (!selectedIp) selectEl.value = "";
}

export function fillSettingsForm(settings) {
  if (!settings) return;
  setInputValue("set-name", settings.display_name || "");
  setInputValue("set-web-port", String(settings.web_port || 9876));
  setInputValue("set-tcp-port", String(settings.tcp_port || 7825));
  setInputValue("set-discovery-port", String(settings.discovery_port || 7826));
  setSelectValue("set-retention", settings.message_retention_preset || "1m");
  setInputValue("set-incoming", settings.incoming_files_dir || "");
  setCheckbox("set-direct-internet", settings.direct_internet !== false);
  setCheckbox("set-lan-beacons", settings.lan_beacons !== false);
  setInputValue("set-stun-servers", settings.stun_servers || "");
  setCheckbox("set-tor-enabled", settings.tor_enabled !== false);
  setCheckbox("set-shrink-photos", !!settings.shrink_photos);
  setCheckbox("set-auto-update", settings.auto_update_check !== false);
  setSelectValue("set-auto-download", String(settings.auto_download_mb ?? 1024));
  setSelectValue("set-auto-download-radio", String(settings.auto_download_radio_mb ?? 1));
  refreshPhonePrivacy();
  setCheckbox("set-enable-serial", !!settings.enable_serial);
  loadSerialSettings(settings.serial_port || "", settings.serial_baud || 57600);
  const tzEl = $("#set-timezone");
  if (tzEl) loadTimezones(tzEl, settings.timezone || "");
  setCheckbox("set-show-clock", settings.show_clock !== false);
  setSelectValue("set-clock-source", settings.clock_source || "system");
  setInputValue("set-ntp-server", settings.ntp_server || "pool.ntp.org");
  document.dispatchEvent(new Event("airgap-settings-loaded"));
  toggleNtpField();
  applyClockVisibility();
  if (!$("#settings-window")?.classList.contains("hidden") || !state.interfacesLoaded) {
    loadInterfaces($("#set-lan-ip"), settings.lan_ip || "");
    state.interfacesLoaded = true;
  }
}

export async function saveSettings(formData, complete) {
  const prev = { ...state.settings };
  const { ok, data } = await apiPost("/api/settings", {
    ...formData,
    setup_complete: complete,
  });
  if (!ok) {
    toast(data?.error || "Failed to save settings", "error");
    return false;
  }
  state.settings = data || state.settings;
  const serialStatus = state.settings.transports?.serial;
  if (serialStatus) {
    state.transportStatus = state.settings.transports;
    delete state.settings.transports;
  }
  const portsChanged = ["web_port", "tcp_port", "discovery_port"].some(
    (k) => prev[k] !== state.settings[k]
  );
  if (portsChanged) {
    toast("Settings saved — restart Airgap to apply port changes");
  } else if (formData.enable_serial && serialStatus && !serialStatus.active) {
    toast(serialStatus.error || "Serial port could not be opened — check permissions");
  } else {
    toast(complete ? "Setup complete!" : "Settings saved");
  }
  if (complete) $("#setup-overlay")?.classList.add("hidden");
  await fetchStatus();
  return true;
}

export function showSetupIfNeeded(settings) {
  if (!settings || settings.setup_complete) return;
  $("#setup-overlay")?.classList.remove("hidden");
  setInputValue("setup-name", settings.display_name || "");
  setInputValue("setup-web-port", String(settings.web_port || 9876));
  setSelectValue("setup-retention", settings.message_retention_preset || "1m");
  loadInterfaces($("#setup-lan-ip"), settings.lan_ip || "");
}

export async function loadTimezones(selectEl, selectedTz) {
  if (!selectEl) return;
  if (!state.timezones.length) {
    const { ok, data } = await apiGet("/api/timezones", { fallback: { timezones: ["UTC"] } });
    state.timezones = ok ? (data?.timezones || ["UTC"]) : ["UTC"];
  }
  const current = selectedTz || Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const options = state.timezones.includes(current)
    ? state.timezones
    : [current, ...state.timezones];
  selectEl.innerHTML = options.map((tz) =>
    `<option value="${escapeHtml(tz)}" ${tz === selectedTz ? "selected" : ""}>${escapeHtml(tz)}</option>`
  ).join("");
  if (!selectedTz) selectEl.value = current;
}

export function isAndroidApp() {
  return document.documentElement.classList.contains("android-app") ||
    state.settings?.platform === "android";
}

export async function deleteSettingsFolder(inputId) {
  const input = $(`#${inputId}`);
  const folderPath = input?.value?.trim();
  if (!folderPath) {
    toast("No folder selected", "error");
    return;
  }
  if (!(await ask(`Delete folder on device?\n\n${folderPath}\n\nThis cannot be undone.`, { ok: "Delete", danger: true }))) return;
  const { ok, data } = await apiPost("/api/folders/delete", { path: folderPath }, { fallback: {} });
  if (!ok) {
    toast(data?.error || "Could not delete folder", "error");
    return;
  }
  if (input) input.value = "";
  await saveSettings(settingsPayload("set"), false);
  toast("Folder deleted");
}

export async function pollSystemStats() {
  const { ok, data } = await apiGet("/api/system", { fallback: {} });
  if (!ok || !data) return;
  const cpuEl = $("#stat-cpu .stat-value");
  const tempEl = $("#stat-temp .stat-value");
  const headerClock = $("#header-clock");
  if (!isAndroidApp() && data.cpu_percent != null && cpuEl) {
    cpuEl.textContent = `${data.cpu_percent}%`;
    cpuEl.className = "stat-value" + (data.cpu_percent > 80 ? " hot" : data.cpu_percent > 50 ? " warn" : "");
  }
  if (data.cpu_temp_c != null && tempEl) {
    tempEl.textContent = `${data.cpu_temp_c}°C`;
    tempEl.className = "stat-value" + (data.cpu_temp_c > 85 ? " hot" : data.cpu_temp_c > 70 ? " warn" : "");
  }
  if (state.settings.show_clock !== false && data.local_time && headerClock) {
    headerClock.textContent = data.local_time;
  }
}

export function peerEndpoint(peer) {
  if (peer.transport === "tcp" && peer.tcp_host) {
    return `${peer.tcp_host}:${peer.tcp_port || 7825}`;
  }
  if (peer.transport === "serial" && peer.address) {
    return peer.address;
  }
  if (isPeerLinked(peer.hash_id)) return "Connected";
  return "Offline";
}

export let networkAnimFrame = null;
export let networkGraphData = null;

export function stopNetworkAnimation() {
  if (networkAnimFrame) {
    cancelAnimationFrame(networkAnimFrame);
    networkAnimFrame = null;
  }
}

export function layoutNetworkNodes(nodes, w, h) {
  const centerX = w / 2;
  const centerY = h / 2;
  const radius = Math.min(w, h) * 0.36;
  const positions = {};
  const selfNodes = nodes.filter((n) => n.role === "self");
  selfNodes.forEach((n, idx) => {
    const angle = (idx / Math.max(selfNodes.length, 1)) * Math.PI * 2 - Math.PI / 2;
    positions[n.id] = {
      x: centerX + Math.cos(angle) * 52,
      y: centerY + Math.sin(angle) * 52,
      r: 20,
    };
  });
  const others = nodes.filter((n) => n.role !== "self");
  others.forEach((n, i) => {
    const angle = (i / Math.max(others.length, 1)) * Math.PI * 2 - Math.PI / 2;
    positions[n.id] = {
      x: centerX + Math.cos(angle) * radius,
      y: centerY + Math.sin(angle) * radius,
      r: 15,
    };
  });
  return positions;
}

export function drawNetworkFrame(canvas, data, tick) {
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  const nodes = data.nodes || [];
  const edges = data.edges || [];
  const positions = layoutNetworkNodes(nodes, w, h);

  const grad = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, w * 0.55);
  grad.addColorStop(0, "#141824");
  grad.addColorStop(1, "#0a0c12");
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, w, h);

  ctx.strokeStyle = "rgba(91, 141, 239, 0.06)";
  ctx.lineWidth = 1;
  for (let x = 40; x < w; x += 40) {
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, h);
    ctx.stroke();
  }
  for (let y = 40; y < h; y += 40) {
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(w, y);
    ctx.stroke();
  }

  edges.forEach((e, i) => {
    const a = positions[e.from];
    const b = positions[e.to];
    if (!a || !b) return;
    const discovered = e.state === "discovered";
    const linked = e.state === "up" || e.state === "linked" || e.state === "active";
    const pulse = linked ? 0.65 + 0.35 * Math.sin(tick * 0.04 + i) : 1;
    const color = discovered
      ? "rgba(139, 149, 168, 0.45)"
      : e.transport === "serial"
        ? `rgba(62, 207, 142, ${0.55 * pulse})`
        : `rgba(91, 141, 239, ${0.7 * pulse})`;
    ctx.strokeStyle = color;
    ctx.lineWidth = linked ? 2.5 : discovered ? 1.5 : 2;
    ctx.setLineDash(discovered ? [7, 6] : []);
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.stroke();
    if (linked) {
      const mx = (a.x + b.x) / 2;
      const my = (a.y + b.y) / 2;
      ctx.fillStyle = e.transport === "serial" ? "#3ecf8e" : "#5b8def";
      ctx.beginPath();
      ctx.arc(mx, my, 3 + Math.sin(tick * 0.06 + i) * 1.2, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.setLineDash([]);
  });

  nodes.forEach((n) => {
    const p = positions[n.id];
    if (!p) return;
    const linked = edges.some(
      (e) =>
        (e.from === n.id || e.to === n.id) &&
        (e.state === "up" || e.state === "linked" || e.state === "active")
    );
    const roleColor =
      n.role === "self" ? "#5b8def" : n.role === "trusted" ? "#3ecf8e" : "#f5a623";
    if (linked || n.role === "self") {
      const glow = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, p.r + 14);
      glow.addColorStop(0, `${roleColor}55`);
      glow.addColorStop(1, "transparent");
      ctx.fillStyle = glow;
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.r + 14, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.fillStyle = roleColor;
    ctx.beginPath();
    ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = "rgba(255,255,255,0.15)";
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.fillStyle = "#e8ecf4";
    ctx.font = "600 11px DM Sans, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText((n.label || "").slice(0, 16), p.x, p.y + p.r + 16);
    const badge = (n.transport || "tcp").toUpperCase();
    ctx.fillStyle = n.transport === "serial" ? "#7dffb8" : "#8eb8ff";
    ctx.font = "500 9px JetBrains Mono, monospace";
    ctx.fillText(badge, p.x, p.y + p.r + 28);
  });
}

export async function renderNetworkGraph() {
  const canvas = $("#network-canvas");
  if (!canvas) return;
  stopNetworkAnimation();
  const { ok, data } = await apiGet("/api/network", { fallback: { nodes: [], edges: [] } });
  if (!ok) {
    toast("Could not load network map", "error");
    return;
  }
  networkGraphData = data;
  let tick = 0;
  const loop = () => {
    if (!$("#network-modal")?.classList.contains("open")) {
      stopNetworkAnimation();
      return;
    }
    drawNetworkFrame(canvas, networkGraphData, tick);
    tick += 1;
    networkAnimFrame = requestAnimationFrame(loop);
  };
  loop();
}

export function renderStatus(data) {
  const ids = data.identities || {};
  state.myHashes = {};
  state.settings = data.settings || state.settings;
  let primary = null;

  const verEl = $("#stat-version");
  if (data.version && verEl) verEl.textContent = `v${data.version}`;
  if (data.pq_backend) {
    const pqEl = $("#pq-backend");
    if (pqEl) pqEl.textContent = data.pq_backend;
    const line = $("#pq-backend-line");
    if (line) line.hidden = false;
  }
  // Installed an update while this kept running (in the tray): the old
  // version still runs until a restart, so say so.
  const newer = data.installed_version && data.version && data.installed_version !== data.version
    ? data.installed_version : "";
  const bar = $("#update-bar");
  if (bar) {
    bar.classList.toggle("hidden", !newer);
    const text = $("#update-bar-text");
    if (text && newer) {
      text.textContent = `Airgap ${newer} is installed, but ${data.version} is still running. Restart to use it.`;
    }
  }

  if (state.settings && Object.keys(state.settings).length) {
    // (The settings form is filled when Settings opens, never here: a status
    // refresh every few seconds would undo what you changed but haven't
    // saved yet.)
    showSetupIfNeeded(state.settings);
    applyClockVisibility();
  }

  const idHtml = Object.entries(ids)
    .map(([t, id]) => {
      state.myHashes[t] = id.hash_id;
      if (t === "tcp" || !primary) primary = id;
      return `<div class="identity-card">
          <strong>${t}</strong>
          ${escapeHtml(id.name)}
          <code>${escapeHtml(id.hash_id)}</code>
          <div class="identity-actions">
            <button type="button" class="action-btn small" data-regen="${t}">Regenerate</button>
            <button type="button" class="action-btn small danger" data-del-id="${t}">Delete</button>
          </div>
        </div>`;
    })
    .join("");

  const identitiesEl = $("#identities");
  if (identitiesEl) {
    identitiesEl.innerHTML = idHtml || '<div class="empty-hint">No identities</div>';
  }

  const transportStatus = data.transports || {};
  state.transportStatus = transportStatus;

  const tcpBtn = $("#btn-announce-tcp");
  if (tcpBtn) {
    const tcpActive = !!transportStatus.tcp?.active;
    tcpBtn.disabled = !tcpActive;
    tcpBtn.title = tcpActive
      ? "Announce on TCP/LAN"
      : "TCP transport unavailable — restart the node";
  }
  renderTorStatus(transportStatus.tor);
  renderSerialLink(transportStatus.serial);

  const serialBtn = $("#btn-announce-serial");
  if (serialBtn) {
    const serialActive = !!transportStatus.serial?.active;
    serialBtn.disabled = !serialActive;
    const serialErr = transportStatus.serial?.error;
    serialBtn.title = serialActive
      ? "Send a private radio beacon: contacts in range answer and connect (nobody new is shown)"
      : serialErr
        ? serialErr
        : ids.serial
          ? "Serial port not open — see Settings → Serial"
          : "Enable serial in settings first";
  }

  if (primary) {
    state.myName = primary.name;
    const meName = $("#me-name");
    if (meName) meName.textContent = primary.name;
    const meHash = $("#me-hash");
    if (meHash) {
      meHash.textContent = primary.hash_id;
      meHash.title = "Click to copy full hash ID";
      meHash.dataset.fullHash = primary.hash_id;
    }
    renderMyOnion(transportStatus.tor);
    setAvatar($("#me-avatar"), primary.name, primary.hash_id);
    const prev = $("#set-avatar-preview");
    if (prev) setAvatar(prev, primary.name, primary.hash_id);
  }

  syncLinksFromStatus(data.links || []);

  loadPeers();
  if (state.selectedPeer) refreshPeerStatus(state.selectedPeer);
}

export function dedupePeers(peers) {
  const seen = new Set();
  return peers.filter((p) => {
    const id = (p.hash_id || "").toLowerCase();
    if (!id || !/^[0-9a-f]{32}$/.test(id) || seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

export function renderContacts() {
  if (state.peerTab === "groups") {
    renderGroups();
    return;
  }
  const q = state.search.toLowerCase();
  state.trusted = dedupePeers(state.trusted);
  const trustedIds = new Set(state.trusted.map((p) => p.hash_id.toLowerCase()));
  const list = state.peerTab === "trusted"
    ? state.trusted
    : dedupePeers(state.peers).filter((p) => !trustedIds.has(p.hash_id.toLowerCase()));
  const filtered = list.filter(
    (p) =>
      !q ||
      p.name.toLowerCase().includes(q) ||
      p.hash_id.toLowerCase().includes(q)
  );

  const el = $("#contacts");
  const label = $("#contacts-label");
  if (!el) return;
  if (label) label.textContent = state.peerTab === "trusted" ? "Trusted Peers" : "Discovered Peers";

  if (!filtered.length) {
    el.innerHTML = `<div class="contacts-empty">
        ${state.peerTab === "trusted"
        ? "No trusted peers.<br>Trust someone from <strong>Discovered</strong>."
        : "No peers yet.<br>Click <strong>Announce</strong> or use <strong>Add Contact</strong> with a peer hash ID."}
      </div>`;
    return;
  }

  // The list is rebuilt every few seconds; keep keyboard focus on the same row.
  const focusedHash = document.activeElement?.closest?.("#contacts .contact")?.dataset.hash;
  el.innerHTML = filtered
    .map((p) => {
      const active = state.selectedPeer === p.hash_id ? " active" : "";
      const lm = state.linkMetrics[p.hash_id] || {};
      const metrics = [];
      const rtt = lm.rtt_ms ?? p.rtt_ms;
      if (rtt != null) metrics.push(`${Math.round(rtt)}ms`);
      const lq = lm.link_quality_pct ?? p.link_quality_pct;
      if (p.transport === "serial" && lq != null) metrics.push(`${lq}% link`);
      const linked = isPeerLinked(p.hash_id);
      if (linked && !metrics.length) metrics.push("online");
      const endpoint = peerEndpoint(p);
      const metricsStr = metrics.length ? ` · ${metrics.join(" · ")}` : "";
      const meta = `${transportBadge(linked ? activeLinkTransport(p.hash_id) : p.transport)}<span class="contact-endpoint">${escapeHtml(endpoint)}${escapeHtml(metricsStr)}</span>`;
      const isRequest = !!p.metadata?.contact_request;
      const trustBtn = state.peerTab === "discovered" && !trustedIds.has(p.hash_id)
        ? `<button type="button" class="contact-trust" data-trust="${p.hash_id}">${isRequest ? "Accept" : "Trust"}</button>` : "";
      // A div, not a <button>: the row contains its own Trust/Accept button and
      // nested buttons are invalid HTML (the browser hoists them out of the row).
      return `<div class="contact${active}" role="button" tabindex="0" data-hash="${p.hash_id}" data-name="${escapeHtml(p.name)}">
          <div class="avatar${avatarUrl(p.hash_id) ? " has-pic" : ""}" style="background:${hashColor(p.hash_id)}22;color:${hashColor(p.hash_id)};border-color:${hashColor(p.hash_id)}44">
            ${avatarInner(p.name, p.hash_id)}
          </div>
          <div class="contact-info">
            <div class="contact-name">${escapeHtml(p.name)}${p.metadata?.contact_request ? '<span class="contact-request-tag">wants to chat</span>' : ""}${p.blocked ? '<span class="contact-request-tag">blocked</span>' : ""}</div>
            <div class="contact-preview">${meta}</div>
          </div>
          <div class="contact-meta">${state.peerTab === "trusted" ? `<button type="button" class="contact-more" data-more="${p.hash_id}" aria-label="Contact options" title="Edit, block, delete…">⋮</button>` : ""}${trustBtn}${linked ? '<span class="contact-online" title="Connected">●</span>' : ""}${unreadCount(p.hash_id) ? `<span class="unread-badge">${unreadCount(p.hash_id) > 99 ? "99+" : unreadCount(p.hash_id)}</span>` : ""}</div>
        </div>`;
    })
    .join("");

  el.querySelectorAll(".contact").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      if (ev.target.closest(".contact-trust")) return;
      const more = ev.target.closest(".contact-more");
      if (more) {
        ev.stopPropagation();
        openContactMenu(btn.dataset.hash, btn.dataset.name, more);
        return;
      }
      selectPeer(btn.dataset.hash, btn.dataset.name);
      closeSidebarMobile();
    });
    btn.addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter" && ev.key !== " ") return;
      if (ev.target !== btn) return;
      ev.preventDefault();
      selectPeer(btn.dataset.hash, btn.dataset.name);
      closeSidebarMobile();
    });
    if (state.peerTab === "trusted") {
      onLongPress(btn, () => openContactMenu(btn.dataset.hash, btn.dataset.name, btn));
    }
  });
  el.querySelectorAll(".contact-trust").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      trustPeer(btn.dataset.trust);
    });
  });
  if (focusedHash) el.querySelector(`.contact[data-hash="${CSS.escape(focusedHash)}"]`)?.focus();
}

export function selectPeer(hashId, name) {
  if (!hashId) return;
  stopSelecting(false);
  closeChatSearch();
  state.selectedPeer = hashId;
  state.selectedName = name;
  const switching = state.selectedGroup || state.selectedPeerShown !== hashId;
  state.selectedGroup = null;
  $("#chat-active")?.classList.remove("group-chat");
  state.stickBottom = true;
  clearUnread(hashId);
  if (switching) {
    // Never show the previous chat's messages under the new name.
    state.messageCache = [];
    renderMessages([]);
  }
  state.selectedPeerShown = hashId;
  const input = $("#msg-input");
  if (input) input.placeholder = "Message…";

  $("#chat-empty")?.classList.add("hidden");
  $("#chat-active")?.classList.remove("hidden");

  const peerNameEl = $("#chat-peer-name");
  if (peerNameEl) peerNameEl.textContent = name;
  setAvatar($("#peer-avatar"), name, hashId);

  refreshPeerStatus(hashId);

  const msgInput = $("#msg-input");
  const sendBtn = $("#send-btn");
  if (msgInput) msgInput.disabled = false;
  if (sendBtn) sendBtn.disabled = false;
  if (isAndroidApp()) {
    setAndroidView("chat");
  } else {
    msgInput?.focus();
  }

  renderContacts();
  loadMessages();
  if (!isPeerLinked(hashId) && !inTransferCooldown(hashId)) connectPeer(hashId, false);
  saveMobileSession();
}

export function updatePeerStatus(text) {
  const meta = $("#chat-peer-meta");
  if (meta) meta.textContent = text;
}

export function renderFileBubble(m, out) {
  const meta = m.metadata || {};
  const tid = meta.transfer_id || "";
  const live = mergeTransferMeta(tid, meta);
  const mediaType = mediaMsgType(m);
  const size = live.size || 0;
  const offset = live.offset || 0;
  const pct = size ? Math.min(100, Math.round((offset / size) * 100)) : 0;
  const stateLabel = live.state || "transferring";
  const filename = live.filename || m.text || "file";
  const fileUrl = tid ? `/api/transfers/${encodeURIComponent(tid)}/file` : "";
  const downloadUrl = fileUrl ? `${fileUrl}?download=1` : "";
  const cancelled = stateLabel === "cancelled";
  const failed = stateLabel === "failed";
  const stateClass = cancelled ? " cancelled" : failed ? " failed" : "";
  const canPreviewImage = mediaType === "image" && fileUrl && stateLabel === "complete";
  const canPreviewVideo = mediaType === "video" && fileUrl && stateLabel === "complete";
  const previewUrl = canPreviewImage || canPreviewVideo
    ? `${fileUrl}?v=${encodeURIComponent(stateLabel)}`
    : fileUrl;
  const progressLine = transferProgressLine(live);
  const progressBar = stateLabel !== "complete" && !cancelled && !failed && !live.ask
    ? `<div class="progress-track chat-progress"><div class="progress-fill" style="width:${pct}%"></div></div>`
    : "";
  const tapDownload = live.ask && !cancelled && !failed ? tapDownloadButton(tid) : "";
  const cancelBtn = tid && ACTIVE_TRANSFER_STATES.has(stateLabel)
    ? `<button type="button" class="file-cancel" data-cancel-transfer="${escapeHtml(tid)}" title="Cancel transfer" aria-label="Cancel transfer">✕</button>`
    : "";
  const verifyPeer = failed && live.reason === "not_verified" && out ? m.recipient_hash : "";
  const verifyBtn = verifyPeer
    ? `<button type="button" class="file-tap-download" data-verify-peer="${escapeHtml(verifyPeer)}">Verify now</button>`
    : "";
  const unpackedTo = live.unpacked_to || meta.unpacked_to || "";
  const showDownload = stateLabel === "complete" && downloadUrl && !unpackedTo;
  const downloadLabel = folderDownloadLabel({ ...meta, ...live });
  const downloadLink = showDownload
    ? `<a class="file-download" href="${downloadUrl}" download="${escapeHtml(filename)}" data-save-transfer="${escapeHtml(tid)}">${downloadLabel}</a>`
    : "";

  if (canPreviewImage) {
    return `<div class="file-bubble image-bubble${stateClass}" data-transfer="${escapeHtml(tid)}">
        <button type="button" class="media-preview-btn" data-media-open="${escapeHtml(previewUrl)}" data-media-kind="image" data-media-name="${escapeHtml(filename)}">
          <img src="${previewUrl}" alt="${escapeHtml(filename)}" class="chat-image" loading="lazy" />
        </button>
        <div class="file-name">${escapeHtml(filename)}</div>
        <div class="file-progress-meta">${cancelled ? "Transfer cancelled" : progressLine}</div>
        ${progressBar}
        ${downloadLink}
      </div>`;
  }

  if (canPreviewVideo) {
    return `<div class="file-bubble video-bubble${stateClass}" data-transfer="${escapeHtml(tid)}">
        <button type="button" class="media-preview-btn" data-media-open="${escapeHtml(previewUrl)}" data-media-kind="video" data-media-name="${escapeHtml(filename)}">
          <video src="${previewUrl}" class="chat-video" controls preload="metadata" playsinline></video>
        </button>
        <div class="file-name">${escapeHtml(filename)}</div>
        <div class="file-progress-meta">${cancelled ? "Transfer cancelled" : progressLine}</div>
        ${progressBar}
        ${downloadLink}
      </div>`;
  }

  return `<div class="file-bubble${stateClass}" data-transfer="${escapeHtml(tid)}">
      <div class="file-icon">${cancelled ? "✕" : failed ? "!" : "📎"}</div>
      <div class="file-info">
        <div class="file-name">${escapeHtml(filename)}</div>
        <div class="file-progress-meta">${cancelled ? "Transfer cancelled" : progressLine}</div>
        ${progressBar}
        ${tapDownload}
        ${verifyBtn}
        ${downloadLink}
      </div>
    ${cancelBtn}
    </div>`;
}

export function folderDownloadLabel(meta) {
  if (meta.is_folder_lode) return "Download folder (.lode)";
  return meta.is_folder_zip ? "Download folder ZIP" : "Download file";
}

export function tapDownloadButton(tid) {
  return `<button type="button" class="file-tap-download" data-download-transfer="${escapeHtml(tid)}">Download</button>`;
}

// Photos and videos sent together show as one album (a grid), like Signal.
export const ALBUM_GAP_S = 120;

export function albumable(m) {
  const t = mediaMsgType(m);
  return (t === "image" || t === "video") && !!m.metadata?.transfer_id;
}

/** The photos/videos shown together with this one (its album), the same
 * grouping the chat draws; just this message when it isn't in one. */
export function albumOf(id) {
  const msgs = state.messageCache || [];
  for (let i = 0; i < msgs.length;) {
    let end = i;
    if (albumable(msgs[i])) {
      while (end + 1 < msgs.length && sameAlbum(msgs[end], msgs[end + 1])) end++;
    }
    const group = msgs.slice(i, end + 1);
    if (group.some((m) => m.id === id)) return group;
    i = end + 1;
  }
  return [];
}

/** The album's files that have fully arrived: what "Save all" saves. */
export function albumSaveable(id) {
  return albumOf(id).map((m) => {
    const tid = m.metadata?.transfer_id || "";
    const live = tid ? mergeTransferMeta(tid, m.metadata || {}) : null;
    return live?.state === "complete"
      ? { tid, filename: live.filename || m.metadata?.filename || m.text || "file" } : null;
  }).filter(Boolean);
}

export function sameAlbum(a, b) {
  return albumable(b) && a.sender_hash === b.sender_hash
    && (a.metadata?.group_id || "") === (b.metadata?.group_id || "")
    && Math.abs(b.timestamp - a.timestamp) <= ALBUM_GAP_S
    && formatDate(a.timestamp) === formatDate(b.timestamp);
}

export function renderAlbumTile(m) {
  const meta = m.metadata || {};
  const tid = meta.transfer_id || "";
  const live = mergeTransferMeta(tid, meta);
  const kind = mediaMsgType(m);
  const stateLabel = live.state || "transferring";
  const filename = escapeHtml(live.filename || m.text || "file");
  const url = `/api/transfers/${encodeURIComponent(tid)}/file?v=complete`;
  if (stateLabel === "complete") {
    const media = kind === "video"
      ? `<video src="${url}" preload="metadata" muted playsinline></video><span class="album-play" aria-hidden="true">▶</span>`
      : `<img src="${url}" alt="${filename}" loading="lazy" />`;
    return `<button type="button" class="album-tile ${kind}-bubble${state.selected?.has(m.id) ? " selected" : ""}" data-msg-id="${escapeHtml(m.id)}" data-transfer="${escapeHtml(tid)}" data-media-open="${escapeHtml(url)}" data-media-kind="${kind}" data-media-name="${filename}" title="${filename}">${media}</button>`;
  }
  const cancelled = stateLabel === "cancelled";
  const failed = stateLabel === "failed";
  const size = live.size || 0;
  const pct = size ? Math.min(100, Math.round(((live.offset || 0) / size) * 100)) : 0;
  const line = cancelled ? "Cancelled" : failed ? "Failed" : live.ask ? formatBytes(size) : transferProgressLine(live);
  const busy = !cancelled && !failed && !live.ask;
  return `<div class="album-tile pending${cancelled ? " cancelled" : failed ? " failed" : ""}${state.selected?.has(m.id) ? " selected" : ""}" data-msg-id="${escapeHtml(m.id)}" data-transfer="${escapeHtml(tid)}" title="${filename}">
      <div class="album-tile-icon" aria-hidden="true">${kind === "video" ? "🎬" : "🖼"}</div>
      <div class="file-progress-meta">${escapeHtml(line)}</div>
    ${busy ? `<div class="progress-track chat-progress"><div class="progress-fill" style="width:${pct}%"></div></div>` : ""}
    ${live.ask && !cancelled && !failed ? tapDownloadButton(tid) : ""}
    ${tid && ACTIVE_TRANSFER_STATES.has(stateLabel) ? `<button type="button" class="file-cancel" data-cancel-transfer="${escapeHtml(tid)}" title="Cancel" aria-label="Cancel">✕</button>` : ""}
    </div>`;
}

export function ensureTransferDownloadLink(bubble, transferId, filename) {
  if (!transferId || bubble.querySelector(".file-download")) return;
  const url = `/api/transfers/${encodeURIComponent(transferId)}/file?download=1`;
  const link = document.createElement("a");
  link.className = "file-download";
  link.href = url;
  link.setAttribute("download", filename || "file");
  link.dataset.saveTransfer = transferId;
  const msg = messageForTransfer(transferId);
  if (msg?.metadata?.unpacked_to) return;  // (unpacked into a folder: no file to download)
  link.textContent = folderDownloadLabel(msg?.metadata || {});
  const info = bubble.querySelector(".file-info");
  const imageBubble = bubble.classList.contains("image-bubble") || bubble.classList.contains("video-bubble");
  if (info) {
    info.appendChild(link);
  } else if (imageBubble) {
    bubble.appendChild(link);
  }
}

export async function copyMessageText(text) {
  try {
    await writeClipboard(text);
    toast("Copied to clipboard");
  } catch (_) {
    toast("Copy failed");
  }
}


export function onMessagesRemoved(ids) {
  const gone = new Set(ids || []);
  if (!gone.size || !state.messageCache) return;
  const left = state.messageCache.filter((m) => !gone.has(m.id));
  if (left.length !== state.messageCache.length) {
    state.messageCache = left;
    renderMessages(left, { preserveScroll: true });
  }
}

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  // Forget the saved adapter: back to "Automatic", saved at once.
  $("#btn-serial-forget")?.addEventListener("click", async () => {
    const res = await apiPost("/api/settings", { serial_port: "" });
    if (!res.ok) {
      toast("Couldn't forget the adapter", "error");
      return;
    }
    if (state.settings) state.settings.serial_port = "";
    await fetchStatus();
    await loadSerialSettings("", parseInt($("#set-serial-baud")?.value || "57600", 10));
    toast("Saved adapter forgotten: the one plugged in is used");
  });

  $("#btn-serial-refresh")?.addEventListener("click", async () => {
    await fetchStatus();
    await loadSerialSettings($("#set-serial-port")?.value || state.settings?.serial_port || "",
      parseInt($("#set-serial-baud")?.value || state.settings?.serial_baud || "57600", 10));
  });
}
