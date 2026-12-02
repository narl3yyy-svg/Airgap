/* Airgap Chat UI: The WebSocket: live events from the node. (Split from app.js; see main.js for the load order.) */
import { $, TERMINAL_TRANSFER_STATES, state } from "./core.js";
import { inTransferCooldown, isOutgoing, logActivity, markTransferCooldown, notifyUser, peerByHash, safeFetch, scheduleWsReconnect, setAvatar, setStatusDot, toast } from "./api.js";
import { dropAnsweredRequests, onGroupUpdate, showContactRequest, updateGroupHeader } from "./groups.js";
import { closePairModal } from "./pairing.js";
import { loadMessages, promptVerify, refreshPeerStatus } from "./contacts.js";
import { onMessagesRemoved, renderContacts, renderStatus, selectPeer, updatePeerStatus } from "./render.js";
import { syncTransferMessage } from "./messages.js";
import { loadSyncs, onSyncInvite } from "./sync.js";
import { chatHiddenFromUser, onNewMessage, pruneTerminalTransfers, updateChatTransfer } from "./media.js";
import { applyRestoredPeer } from "./ui.js";

export function setConnectionStatus(text, online = false) {
  // Only shown while the app can't reach its own background service.
  const el = $("#connection-status");
  if (!el) return;
  el.textContent = online ? "" : text;
  $("#sidebar-header")?.classList.toggle("hidden", online);
}

export function connectWs() {
  const host = location.host || "127.0.0.1:9876";
  if (state.ws) {
    state.ws.onclose = null;
    state.ws.onerror = null;
    try { state.ws.close(); } catch (_) { /* ignore */ }
  }
  state.ws = new WebSocket(`wss://${host}/ws`);

  state.ws.onopen = () => {
    state.wsConnected = true;
    if (state.wsReconnectTimer) {
      clearTimeout(state.wsReconnectTimer);
      state.wsReconnectTimer = null;
    }
    setConnectionStatus("Connected", true);
    // Catch up on anything that arrived while the socket was down.
    if (state.selectedPeer) loadMessages().catch(() => {});
    loadPeers().catch(() => {});
  };

  state.ws.onerror = () => {
    state.wsConnected = false;
  };

  state.ws.onclose = () => {
    state.wsConnected = false;
    setConnectionStatus("Reconnecting…", false);
    scheduleWsReconnect();
  };

  state.ws.onmessage = (ev) => {
    let payload;
    try {
      payload = JSON.parse(ev.data);
    } catch (_) {
      return;
    }
    const { type, data } = payload;
    switch (type) {
      case "status":
        renderStatus(data);
        break;
      case "message":
        onNewMessage(data);
        break;
      case "peer_discovered":
        loadPeers();
        renderContacts();
        break;
      case "link_up":
        state.links[data.hash_id] = true;
        if (data.transport) {
          state._lastLinks = state._lastLinks || [];
          const existing = state._lastLinks.find((l) => l.hash_id === data.hash_id);
          if (existing) {
            existing.handshake_complete = true;
            existing.transport = data.transport;
            existing.address = data.address || "";
          } else {
            state._lastLinks.push({
              hash_id: data.hash_id,
              handshake_complete: true,
              transport: data.transport,
              address: data.address || "",
            });
          }
        }
        loadPeers();
        if (state.selectedPeer === data.hash_id) {
          refreshPeerStatus(data.hash_id);
          const msgInput = $("#msg-input");
          const sendBtn = $("#send-btn");
          if (msgInput) msgInput.disabled = false;
          if (sendBtn) sendBtn.disabled = false;
        }
        logActivity(`Link up: ${data.name || data.hash_id?.slice(0, 8)}`);
        break;
      case "link_down":
        if (inTransferCooldown(data.hash_id)) {
          if (state.selectedPeer === data.hash_id) refreshPeerStatus(data.hash_id);
          break;
        }
        delete state.links[data.hash_id];
        delete state.linkMetrics[data.hash_id];
        // The cached link list is only refreshed by the next poll; drop the
        // dead link now so the header and file sends don't think it's up.
        state._lastLinks = (state._lastLinks || []).filter((l) => l.hash_id !== data.hash_id);
        loadPeers();
        if (state.selectedPeer === data.hash_id) {
          refreshPeerStatus(data.hash_id);
        }
        logActivity(`Link down: ${data.name || data.hash_id?.slice(0, 8)}`);
        break;
      case "peer_metrics":
        state.linkMetrics[data.hash_id] = {
          rtt_ms: data.rtt_ms,
          link_quality_pct: data.link_quality_pct,
        };
        loadPeers();
        if (state.selectedPeer === data.hash_id) refreshPeerStatus(data.hash_id);
        break;
      case "transfer_progress":
      case "transfer_complete":
        // Progress lives in the file's own bubble, in the chat with the
        // contact it is going to or coming from — nowhere else.
        syncTransferMessage(data);
        if (state.selectedPeer) updateChatTransfer(data);
        if (type === "transfer_complete") {
          markTransferCooldown(data.sender_hash, data.recipient_hash);
          // Only for files you receive: a file you send already said
          // "Sending …" and its bubble shows ✓✓ (a second notice with just
          // the file name looked like the text twice). No pop-up over the
          // chat it's in.
          if (data.sender_hash && !isOutgoing(data.sender_hash)) {
            const inOpenChat = state.selectedPeer === data.sender_hash && !chatHiddenFromUser();
            notifyUser(
              "File received",
              `Received ${data.filename || "a file"}`,
              { tag: `transfer-${data.id}`, inApp: !inOpenChat }
            );
          }
        }
        if (TERMINAL_TRANSFER_STATES.has(data.state)) setTimeout(pruneTerminalTransfers, 600);
        break;
      case "group_update":
        onGroupUpdate(data.group);
        break;
      case "refused_unverified": {
        const who = peerByHash(data.hash_id)?.name || data.hash_id?.slice(0, 8) || "A contact";
        notifyUser(
          "Not verified",
          `${who} tried to send you ${data.what || "something"}, but you haven't verified them yet`,
          { tag: `unverified-${data.hash_id}`, inApp: false }
        );
        promptVerify(data.hash_id,
          `${who} tried to send you ${data.what || "something"}. It was refused because you `
          + "haven't verified them yet.\n\nCompare safety numbers with them (in person or on a "
          + "call). Once you've both verified each other, files, calls and synced folders work.",
          { force: true });
        break;
      }
      case "avatar": {
        // A contact set or removed their picture.
        const peer = (state.trusted || []).find((p) => p.hash_id === data.hash_id);
        if (peer) peer.avatar = data.sha || "";
        renderContacts();
        if (state.selectedPeer === data.hash_id) setAvatar($("#peer-avatar"), state.selectedName, data.hash_id);
        break;
      }
      case "verify_status": {
        const peer = peerByHash(data.hash_id);
        if (peer) {
          peer.verified_me = !!data.verified_me;
          peer.verified = !!data.verified;
        }
        if (data.verified_me && !data.verified) {
          const who = peer?.name || data.name || "A contact";
          promptVerify(data.hash_id,
            `${who} verified you.\n\nCheck the safety numbers too, so you can send each other `
            + "files, call and sync folders.");
        } else if (data.verified_me && data.verified) {
          toast(`${peer?.name || data.name || "Contact"} verified you too: files and calls work both ways`);
        }
        break;
      }
      case "messages_removed":
        onMessagesRemoved(data.ids);
        break;
      case "sync_invite":
        onSyncInvite(data.sync);
        break;
      case "sync_update":
        // (Any folder: on the owner's device a change from one contact shows
        // in the same folder's list with the others.)
        loadSyncs();  // (the window if open, and the sidebar button)
        break;
      case "contact_request":
        loadPeers();
        showContactRequest({ ...data, _event: true });
        notifyUser(
          "Contact request",
          `${data.name || data.hash_id?.slice(0, 8)} wants to add you as a contact`,
          { tag: `req-${data.hash_id}` }
        );
        logActivity(`Contact request: ${data.name || data.hash_id?.slice(0, 8)}`);
        break;
      case "paired": {
        // Someone scanned our QR / opened our link: they're a contact now
        // on both sides. Show them, like on the scanning device.
        const label = data.name || data.hash_id?.slice(0, 8);
        toast(`${label} scanned your code — you're now contacts`);
        logActivity(`Paired with ${label}`);
        setPeerTab("trusted");
        loadPeers().then(() => {
          if ($("#pair-modal")?.classList.contains("open")) {
            closePairModal();
            if (data.hash_id) selectPeer(data.hash_id, label);
          }
        });
        break;
      }
      case "call_signal":
        if (typeof window.airgapOnCallSignal === "function") window.airgapOnCallSignal(data);
        break;
      case "transport_event":
        logActivity(`Transport: ${data.kind}${data.hash_id ? ` (${data.hash_id.slice(0, 8)})` : ""}`);
        if (data.kind === "disconnected" && data.hash_id) {
          if (inTransferCooldown(data.hash_id)) {
            if (state.selectedPeer === data.hash_id) {
              updatePeerStatus("Encrypted · Online");
              setStatusDot("status-dot online");
            }
            break;
          }
          delete state.links[data.hash_id];
          delete state.linkMetrics[data.hash_id];
          if (state.selectedPeer === data.hash_id) refreshPeerStatus(data.hash_id);
          loadPeers();
        }
        break;
    }
  };
}

export function setPeerTab(tab) {
  state.peerTab = tab;
  document.querySelectorAll(".peer-tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === tab));
}

/* ── API ── */
export async function loadPeers() {
  if (state.loadingPeers) return;
  state.loadingPeers = true;
  try {
    const [pRes, tRes, gRes] = await Promise.all([
      safeFetch("/api/peers", {}, { silent: true, fallback: [] }),
      safeFetch("/api/trusted", {}, { silent: true, fallback: [] }),
      safeFetch("/api/groups", {}, { silent: true, fallback: [] }),
    ]);
    if (pRes.ok) state.peers = pRes.data || [];
    if (gRes.ok) {
      state.groups = gRes.data || [];
      if (state.selectedGroup) updateGroupHeader();
    }
    if (tRes.ok) {
      state.trusted = tRes.data || [];
      dropAnsweredRequests();
    }
    if (tRes.ok && !state.peerTabChosen) {
      // First load: open on Trusted once there is someone to talk to.
      state.peerTabChosen = true;
      setPeerTab(state.trusted.some((t) => !t.blocked) ? "trusted" : "discovered");
    }
    renderContacts();
    if (state._restorePeer) applyRestoredPeer();
    state.peers.filter((p) => p.metadata?.contact_request).forEach((p) => showContactRequest(p));
  } finally {
    state.loadingPeers = false;
  }
}
