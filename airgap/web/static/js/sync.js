/* Airgap Chat UI: Synced folders. (Split from app.js; see main.js for the load order.) */
import { $, ask, closeModal, escapeHtml, openModal, setupModalClose, state } from "./core.js";
import { apiDelete, apiGet, apiPost, formatDate, formatTime, isPeerLinked, notifyUser, peerByHash, setInputValue, toast } from "./api.js";
import { openVerify, readyToSend } from "./contacts.js";
import { closeSidebarMobile, isMobileLayout } from "./ui.js";
import { FOLDER_ICON } from "./folders.js";

// ── Synced folders (two-way: everyone in it can change it) ──
// One window for all of them. On the owner's device a folder synced with
// several people is one card (one sync per person underneath, see sync.py).

export const SYNC_VERBS = { added: "added", changed: "changed", deleted: "deleted" };
export const SYNC_SHOW = 8;// changes shown before "Show all"

export function syncWhen(at) {
  return `${formatDate(at)} ${formatTime(at)}`;
}

export function syncAgo(at) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - at));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return syncWhen(at);
}

export function peerName(hash, fallback = "") {
  return peerByHash(hash)?.name || fallback || String(hash || "").slice(0, 8);
}

/** Every change to the folder, by everyone, newest first, with its time. */
export function syncTimeline(activity, key) {
  const items = Array.isArray(activity) ? activity : [];
  if (!items.length) {
    return '<p class="sync-empty-log">No changes yet. Anything anyone adds, changes or deletes shows up here.</p>';
  }
  const all = state.syncShowAll?.has(key);
  const shown = all ? items : items.slice(0, SYNC_SHOW);
  const row = (a) => {
    const at = Number(a.at) || 0;
    const verb = a.dir ? `${a.action === "deleted" ? "deleted" : "added"} folder` : (SYNC_VERBS[a.action] || "changed");
    return `<li class="sync-change ${escapeHtml(a.action || "")}">
          <span class="sync-change-dot" aria-hidden="true"></span>
          <div class="sync-change-body">
            <div><span class="sync-change-who${a.you ? " you" : ""}">${escapeHtml(a.name || "")}</span>
              ${verb} <span class="sync-change-path">${escapeHtml(a.path || "")}${a.dir ? "/" : ""}</span></div>
            <time datetime="${new Date(at * 1000).toISOString()}" title="${escapeHtml(syncWhen(at))}">${escapeHtml(syncWhen(at))}</time>
          </div>
        </li>`;
  };
  const more = items.length > SYNC_SHOW
    ? `<button type="button" class="link-btn" data-sync-more="${escapeHtml(key)}">${all ? "Show fewer" : `Show all ${items.length}`}</button>`
    : "";
  return `<ol class="sync-timeline">${shown.map(row).join("")}</ol>${more}`;
}

/** One person's line on a folder card (the owner sees everyone). */
export function syncPersonChip(s, { owner }) {
  const name = escapeHtml(s.peer_name || peerName(s.peer));
  let note = "";
  let cls = "";
  if (s.state === "invited") { note = "invited, hasn't accepted yet"; cls = "wait"; }
  else if (s.state === "paused") { note = "paused"; cls = "wait"; }
  else if (s.state === "stopped") {
    note = s.reason === "not_verified" ? "hasn't verified you yet" : "left";
    cls = "off";
  } else if (s.pending) { note = `${s.pending} to download`; cls = "busy"; }
  else if (isPeerLinked(s.peer)) { note = "connected"; cls = "ok"; }
  else { note = "offline: catches up when back"; cls = "away"; }
  const id = escapeHtml(s.id);
  const extra = [];
  if (owner && s.state === "stopped") {
    if (s.reason === "not_verified") {
      extra.push(`<button type="button" class="link-btn" data-verify-peer="${escapeHtml(s.peer)}">Verify</button>`);
    }
    extra.push(`<button type="button" class="link-btn" data-sync-reinvite="${id}">Invite again</button>`);
  }
  if (owner) {
    extra.push(`<button type="button" class="chip-x" data-sync-remove="${id}" title="Stop syncing with ${name}" aria-label="Stop syncing with ${name}">×</button>`);
  }
  return `<li class="sync-person ${cls}"><span class="sync-person-dot" aria-hidden="true"></span>
        <span class="sync-person-name">${name}</span><span class="sync-person-note">${escapeHtml(note)}</span>${extra.join("")}</li>`;
}

export function syncGroupStatus(group) {
  const live = group.filter((s) => s.state !== "stopped");
  if (!live.length) return ["Stopped", "off"];
  if (live.every((s) => s.state === "paused")) return ["Paused", "wait"];
  const pending = live.reduce((n, s) => n + (s.pending || 0), 0);
  if (pending) return [`Syncing · ${pending} file${pending === 1 ? "" : "s"}`, "busy"];
  if (live.every((s) => s.state === "invited")) return ["Waiting for them to accept", "wait"];
  return ["Up to date", "ok"];
}

export function renderSyncCard(group) {
  const first = group[0];
  const owner = !!first.owner_is_me;
  const key = first.root || first.id;
  const [label, cls] = syncGroupStatus(group);
  const live = group.filter((s) => s.state !== "stopped");
  const paused = live.length && live.every((s) => s.state === "paused");
  const files = Math.max(...group.map((s) => s.files || 0));
  const lastAt = Math.max(0, ...group.flatMap((s) => (s.activity || []).map((a) => Number(a.at) || 0)));
  const activity = owner
    ? [...new Map(group.flatMap((s) => s.activity || []).map((a) => [`${a.path}|${a.by}|${a.at}|${a.action}`, a])).values()]
      .sort((a, b) => b.at - a.at)
    : first.activity || [];
  const conflicts = group.reduce((n, s) => n + (s.conflicts || 0), 0);
  const ids = escapeHtml(group.map((s) => s.id).join(","));
  const people = owner
    ? group.map((s) => syncPersonChip(s, { owner: true })).join("")
    : `<li class="sync-person owner"><span class="sync-person-dot" aria-hidden="true"></span>
          <span class="sync-person-name">${escapeHtml(first.peer_name || peerName(first.peer))}</span>
          <span class="sync-person-note">shared it with you${isPeerLinked(first.peer) ? " · connected" : " · offline"}</span></li>`;
  const addOpen = state.syncAddOpen === key;
  const inIt = new Set(group.filter((s) => s.state !== "stopped").map((s) => s.peer));
  const addable = (state.trusted || []).filter((p) => !p.blocked && !inIt.has(p.hash_id));
  const addRow = owner && addOpen
    ? `<div class="sync-add">
          <div class="chip-picker" data-sync-add-people>${addable.length ? addable.map((p) => contactChip(p, false)).join("")
          : '<span class="step-hint">Everyone in your contacts is in this folder already.</span>'}</div>
          <div class="sync-new-actions">
            <button type="button" class="action-btn small secondary" data-sync-add-cancel>Cancel</button>
            ${addable.length ? `<button type="button" class="action-btn small primary-action" data-sync-add-go="${escapeHtml(key)}" data-sync-add-name="${escapeHtml(first.name)}">Invite</button>` : ""}
          </div>
        </div>`
    : "";
  const actions = [];
  if (live.length) {
    actions.push(`<button type="button" class="action-btn small" data-sync-now="${ids}">Sync now</button>`);
    if (owner) actions.push(`<button type="button" class="action-btn small secondary" data-sync-add="${escapeHtml(key)}">Add people</button>`);
    actions.push(paused
      ? `<button type="button" class="action-btn small secondary" data-sync-resume="${ids}">Resume</button>`
      : `<button type="button" class="action-btn small secondary" data-sync-pause="${ids}">Pause</button>`);
  }
  actions.push(`<button type="button" class="action-btn small danger-btn" data-sync-stop="${ids}">${live.length ? (owner ? "Stop syncing" : "Leave") : "Remove"}</button>`);
  const meta = [`${files} file${files === 1 ? "" : "s"}`];
  if (lastAt) meta.push(`last change ${syncAgo(lastAt)}`);
  if (conflicts) meta.push(`${conflicts} conflict cop${conflicts === 1 ? "y" : "ies"} kept`);
  return `<article class="sync-folder">
        <header class="sync-folder-head">
          <span class="sync-folder-icon" aria-hidden="true">${FOLDER_ICON}</span>
          <div class="sync-folder-title">
            <div class="sync-folder-name">${escapeHtml(first.name)}</div>
            <div class="sync-folder-path" title="${escapeHtml(first.root || "")}">${escapeHtml(first.root || "")}</div>
          </div>
          <span class="sync-pill ${cls}">${escapeHtml(label)}</span>
        </header>
        <div class="sync-folder-meta">${escapeHtml(meta.join(" · "))}</div>
        <ul class="sync-people">${people}</ul>
        ${addRow}
        <div class="sync-folder-actions">${actions.join("")}</div>
        <section class="sync-changes">
          <h4>Changes</h4>
          ${syncTimeline(activity, key)}
        </section>
      </article>`;
}

export function renderSyncInvite(s) {
  const id = escapeHtml(s.id);
  const who = escapeHtml(s.peer_name || peerName(s.peer));
  return `<article class="sync-invite">
        <div class="sync-invite-text"><strong>${who}</strong> wants to sync the folder <strong>“${escapeHtml(s.name)}”</strong> with you.
          <small>Everyone in it can add, change and delete files.</small></div>
        <label class="step-title" for="sync-accept-${id}">Put your copy in</label>
        <div class="field-row">
          <input type="text" id="sync-accept-${id}" value="${escapeHtml(s.suggested_root || "")}" readonly />
          <button type="button" class="action-btn small secondary" data-browse="sync-accept-${id}">Choose…</button>
        </div>
        <div class="sync-new-actions">
          <button type="button" class="action-btn small secondary" data-sync-decline="${id}">Decline</button>
          <button type="button" class="action-btn small primary-action" data-sync-accept="${id}">Accept</button>
        </div>
      </article>`;
}

/** The sidebar's Synced folders button: how many, and invitations waiting. */
export function renderSyncTop(list) {
  const meta = $("#sync-top-meta");
  const btn = $("#btn-sync-top");
  if (!meta || !btn) return;
  const invites = list.filter((s) => s.state === "offered").length;
  const folders = new Set(list.filter((s) => s.state !== "offered" && s.state !== "stopped")
    .map((s) => (s.owner_is_me ? `own:${s.root || s.id}` : s.id))).size;
  const busy = list.some((s) => s.state === "active" && s.pending);
  meta.textContent = invites
    ? `${invites} invitation${invites === 1 ? "" : "s"}`
    : folders ? `${folders}${busy ? " · syncing" : ""}` : "";
  btn.classList.toggle("has-invite", !!invites);
}

export function renderSyncs(list) {
  state.syncList = list;
  renderSyncTop(list);
  const invites = list.filter((s) => s.state === "offered");
  const inv = $("#sync-invites");
  if (inv) inv.innerHTML = invites.map(renderSyncInvite).join("");
  const groups = new Map();
  for (const s of list) {
    if (s.state === "offered") continue;
    if (s.state === "stopped" && !s.owner_is_me && !s.root) continue;
    const key = s.owner_is_me ? `own:${s.root || s.id}` : `in:${s.id}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(s);
  }
  const box = $("#sync-list");
  if (!box) return;
  box.innerHTML = groups.size
    ? [...groups.values()].map(renderSyncCard).join("")
    : (invites.length ? "" : `<div class="sync-empty">
          <span class="sync-folder-icon big" aria-hidden="true">${FOLDER_ICON}</span>
          <p>No synced folders yet.</p>
          <small>Start one with <strong>New synced folder</strong>: pick a folder and the people to keep it in sync with.</small>
        </div>`);
}

export async function loadSyncs() {
  const { ok, data } = await apiGet("/api/sync", { fallback: [] });
  if (ok) renderSyncs(Array.isArray(data) ? data : []);
}

/** A contact as a toggle chip (for picking people). */
export function contactChip(p, on) {
  const online = isPeerLinked(p.hash_id);
  return `<label class="contact-chip${on ? " on" : ""}">
        <input type="checkbox" value="${escapeHtml(p.hash_id)}" ${on ? "checked" : ""} />
        <span class="contact-chip-dot${online ? " online" : ""}" aria-hidden="true"></span>
        <span>${escapeHtml(p.name || p.hash_id.slice(0, 8))}</span>
      </label>`;
}

export function renderContactChips(box, chosen) {
  if (!box) return;
  const contacts = (state.trusted || []).filter((p) => !p.blocked);
  box.innerHTML = contacts.length
    ? contacts.map((p) => contactChip(p, chosen.has(p.hash_id))).join("")
    : '<span class="step-hint">No contacts yet: pair with someone first.</span>';
}

export function chosenChips(box) {
  return [...(box?.querySelectorAll("input:checked") || [])].map((i) => i.value);
}

export function showSyncNewForm(show, people = []) {
  $("#sync-new-form")?.classList.toggle("hidden", !show);
  $("#sync-new-toggle")?.classList.toggle("hidden", show);
  if (!show) return;
  setInputValue("sync-new-path", "");
  setInputValue("sync-new-name", "");
  renderContactChips($("#sync-new-people"), new Set(people));
  // (Below the folders you already sync: bring it into view.)
  setTimeout(() => $("#sync-new-form")?.scrollIntoView({ block: "nearest", behavior: "smooth" }), 50);
}

/** The Synced folders window; from a chat or a contact, ready to start one with them. */
export function openSyncModal(hashId = null) {
  state.syncAddOpen = null;
  showSyncNewForm(!!hashId, hashId ? [hashId] : []);
  renderSyncs(state.syncList || []);
  openModal($("#sync-modal"));
  loadSyncs();
}

export function closeSyncModal() {
  closeModal($("#sync-modal"));
}

export function syncModalOpen() {
  return !!$("#sync-modal")?.classList.contains("open");
}

export function onSyncInvite(sync) {
  if (!sync?.peer) return;
  const who = sync.peer_name || "A contact";
  notifyUser("Synced folder", `${who} wants to sync the folder “${sync.name}” with you`, { tag: `sync-${sync.id}` });
  if (!syncModalOpen()) openSyncModal();
  else loadSyncs();
}

export async function syncEach(ids, url, body = {}, method = "POST") {
  let ok = true;
  for (const id of ids) {
    const base = `/api/sync/${encodeURIComponent(id)}`;
    const res = method === "DELETE"
      ? await apiDelete(base)
      : await apiPost(`${base}${url}`, body, { silent: true });
    if (!res.ok) {
      ok = false;
      toast(res.data?.error || "That didn't work", "error");
    }
  }
  await loadSyncs();
  return ok;
}

export async function startSync(path, name, people) {
  let done = 0;
  for (const hash of people) {
    if (!(await readyToSend(hash))) continue;
    const { ok, data } = await apiPost("/api/sync", { recipient_hash: hash, path, name }, { silent: true });
    if (ok) done += 1;
    else toast(`${peerName(hash)}: ${data?.error || "couldn't invite"}`, "error");
  }
  await loadSyncs();
  return done;
}

/** What this part did when the page loaded (main.js runs it in the original order). */
export function wire() {

  document.addEventListener("change", (e) => {
    const input = e.target.closest(".contact-chip input");
    if (input) input.closest(".contact-chip").classList.toggle("on", input.checked);
  });

  $("#sync-modal")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const d = btn.dataset;
    const ids = (v) => String(v || "").split(",").filter(Boolean);
    if (d.syncAccept) {
      const path = $(`#sync-accept-${CSS.escape(d.syncAccept)}`)?.value || "";
      if (await syncEach([d.syncAccept], "/accept", { path })) toast("Syncing started");
    } else if (d.syncDecline) {
      await syncEach([d.syncDecline], "/decline");
    } else if (d.syncNow) {
      btn.disabled = true;
      await syncEach(ids(d.syncNow), "/now");
      btn.disabled = false;
    } else if (d.syncPause) {
      await syncEach(ids(d.syncPause), "/pause", { paused: true });
    } else if (d.syncResume) {
      await syncEach(ids(d.syncResume), "/pause", { paused: false });
    } else if (d.syncReinvite) {
      if (await syncEach([d.syncReinvite], "/reinvite")) toast("Invitation sent again");
    } else if (d.syncRemove) {
      if (!(await ask("Stop syncing this folder with them?\n\nThe files stay on both devices.", { ok: "Stop", danger: true }))) return;
      await syncEach([d.syncRemove], "", {}, "DELETE");
    } else if (d.syncStop) {
      if (!(await ask("Stop syncing this folder?\n\nThe files stay where they are, on every device.", { ok: "Stop syncing", danger: true }))) return;
      await syncEach(ids(d.syncStop), "", {}, "DELETE");
    } else if (d.syncMore) {
      state.syncShowAll ||= new Set();
      if (state.syncShowAll.has(d.syncMore)) state.syncShowAll.delete(d.syncMore);
      else state.syncShowAll.add(d.syncMore);
      renderSyncs(state.syncList || []);
    } else if (d.syncAdd) {
      state.syncAddOpen = state.syncAddOpen === d.syncAdd ? null : d.syncAdd;
      renderSyncs(state.syncList || []);
    } else if ("syncAddCancel" in d) {
      state.syncAddOpen = null;
      renderSyncs(state.syncList || []);
    } else if (d.syncAddGo) {
      const people = chosenChips(btn.closest(".sync-add")?.querySelector("[data-sync-add-people]"));
      if (!people.length) {
        toast("Pick who to add", "error");
        return;
      }
      state.syncAddOpen = null;
      const done = await startSync(d.syncAddGo, d.syncAddName || "", people);
      if (done) toast(`Invited ${done}: they accept it on their device`);
    } else if (d.verifyPeer) {
      openVerify(d.verifyPeer);
    }
  });

  $("#sync-new-toggle")?.addEventListener("click", () => showSyncNewForm(true));
  $("#btn-sync-top")?.addEventListener("click", () => {
    if (isMobileLayout?.()) closeSidebarMobile?.();
    openSyncModal();
  });
  setTimeout(loadSyncs, 1500);  // (the sidebar button shows invitations from the start)
  $("#sync-new-cancel")?.addEventListener("click", () => showSyncNewForm(false));
  $("#sync-new-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const path = $("#sync-new-path")?.value || "";
    const people = chosenChips($("#sync-new-people"));
    if (!path) {
      toast("Choose a folder first", "error");
      return;
    }
    if (!people.length) {
      toast("Pick at least one person", "error");
      return;
    }
    const btn = $("#sync-new-start");
    if (btn) btn.disabled = true;
    const done = await startSync(path, ($("#sync-new-name")?.value || "").trim(), people);
    if (btn) btn.disabled = false;
    if (done) {
      showSyncNewForm(false);
      toast(`Invitation sent to ${done}: syncing starts as soon as they accept`);
    }
  });
  $("#sync-close")?.addEventListener("click", closeSyncModal);
  setupModalClose($("#sync-modal"), closeSyncModal);
}
