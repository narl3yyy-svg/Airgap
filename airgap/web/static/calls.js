/* Airgap voice & video calls.
 *
 * WebRTC (DTLS-SRTP). Call setup (SDP offer/answer + ICE candidates) is
 * relayed through the existing end-to-end encrypted Airgap session, so the
 * DTLS fingerprints are authenticated by the contact's identity key. The media
 * goes through this phone's own local media forwarder (127.0.0.1), which carries
 * it inside the same encrypted session — no third-party signalling, STUN/TURN or relay servers.
 *
 * Over a serial radio the node measures what the line carries and the call
 * is made for it (call_tuning.js, "Calls over a serial radio"): voice only
 * unless the line is fast enough for video, the slower the line the lower
 * the bitrate and the longer the packets, and no call at all on a line too
 * slow for one. Each voice packet goes as one unacknowledged radio packet
 * ahead of everything else. A call that moves onto the radio (or off it)
 * while it runs is changed over the same way.
 */
import * as tuning from "./call_tuning.js";

(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const RING_TIMEOUT_MS = 45000;
  // A network switch (Wi-Fi <-> mobile data) drops the session for a while:
  // the call waits this long for it to come back, then gives up.
  const RECOVER_MS = 90000;
  const RECOVER_EVERY_MS = 3000;
  // Answered but no media yet after this long: the call ends with a reason
  // instead of showing "Connecting…" for good.
  const CONNECT_TIMEOUT_MS = 45000;
  const RADIO_CONNECT_TIMEOUT_MS = 90000;  // call setup over a radio is slow
  const LINK_CHECK_MS = 4000;  // a call asks this often whether its session moved to the radio

  const call = {
    id: null,
    peer: null,
    peerName: "",
    video: false,
    pc: null,
    local: null,
    remote: null,
    role: null,          // "caller" | "callee"
    state: "idle",       // idle | outgoing | incoming | connecting | active
    pendingOffer: null,
    pendingIce: [],
    ringTimer: null,
    startedAt: 0,
    clockTimer: null,
    muted: false,
    cameraOff: false,
    speaker: false,
    lostAt: 0,           // when media stopped (0 = flowing)
    recoverTimer: null,
    restarting: false,
    facing: "user",      // camera in use: "user" (front) | "environment" (rear)
    switching: false,
    narrow: false,       // over a serial radio: the call the line carries
    radio: null,         // …what it carries: { rate, voice, video } (call_plan)
    linkTimer: null,
    connectTimer: null,
    sharing: false,      // sending the screen instead of the camera
    path: "internet",    // how the node reaches the contact: "lan" | "internet" | "serial"
    screenTimer: null,   // while sharing: the frame rate follows the connection
    screenKey: "",
  };
  // Screen sharing needs getDisplayMedia: desktop browsers and the desktop
  // app, not Android's WebView.
  const canShareScreen = () => typeof navigator.mediaDevices?.getDisplayMedia === "function";
  // Answer tapped on the ringing notification, possibly before the offer
  // reached this (freshly opened) page: answer it when it arrives.
  let answerWanted = 0;
  const EAR_TOUCH_PX = 40;  // a fingertip is ~10-30 px across; an ear or cheek far more

  // Android app: route call audio like a phone call (earpiece/speaker).
  const nativeAudio = () => {
    const b = window.AirgapAndroid;
    return b && typeof b.setCallAudio === "function" ? b : null;
  };
  // Answered (connecting) or connected; never while it's still ringing.
  const inCall = () => call.state === "connecting" || call.state === "active";
  function routeAudio(active) {
    try { nativeAudio()?.setCallAudio(!!active, !!call.speaker); } catch (_) { /* ignore */ }
    nativeCall();
  }
  // Android app: a call is under way (calling, connecting or connected):
  // the ongoing-call notification, the small floating window for a video
  // call when you leave the app, and the microphone/camera kept on meanwhile.
  function nativeCall() {
    const b = window.AirgapAndroid;
    if (typeof b?.setCallInfo !== "function") return;
    const on = call.state === "outgoing" || inCall();
    try { b.setCallInfo(on, on && !!call.video, on ? (call.peerName || "Contact") : ""); } catch (_) { /* ignore */ }
  }
  // Android: the app shrank to its floating window (or came back from it).
  let miniBeforePip = false;
  window.airgapOnPip = (on) => {
    const ov = $("#call-overlay");
    if (!ov) return;
    if (on) {
      miniBeforePip = ov.classList.contains("mini");
      expand();
      ov.classList.add("pip");
    } else {
      ov.classList.remove("pip");
      if (miniBeforePip) minimize();
    }
    keepMediaGoing();
  };
  // Android: the proximity sensor is covered (phone at your ear) or free again.
  window.airgapOnNear = (near) => {
    $("#call-overlay")?.classList.toggle("near", !!near);
    if (!near && call.state !== "idle") {
      keepMediaGoing();
      if (inCall()) routeAudio(true);  // (some phones reset the audio route meanwhile)
    }
  };

  /* Keeping a call's sound and picture going: playback the WebView paused
     (screen off, floating window), or a microphone/camera Android took away
     while the app was in the background, comes back by itself. */
  function keepMediaGoing() {
    if (call.state === "idle") return;
    for (const sel of ["#call-remote-audio", "#call-remote-video"]) {
      const el = $(sel);
      if (el?.srcObject && el.paused) el.play?.().catch(() => {});
    }
    if (call.local?.getTracks().some((t) => t.readyState === "ended")) recoverLocal();
  }

  async function recoverLocal() {
    if (!call.pc || !call.local || call.recovering || call.switching) return;
    call.recovering = true;
    try {
      for (const old of call.local.getTracks().filter((t) => t.readyState === "ended")) {
        let track = null;
        try {
          const stream = old.kind === "audio"
            ? await navigator.mediaDevices.getUserMedia({ audio: AUDIO })
            : await openCamera(call.facing);
          track = old.kind === "audio" ? stream.getAudioTracks()[0] : stream.getVideoTracks()[0];
        } catch (_) { continue; }  // (still not allowed: the next check tries again)
        if (!track || !call.local) continue;
        track.enabled = old.kind === "audio" ? !call.muted : !call.cameraOff;
        const sender = call.pc.getSenders().find((x) => x.track === old)
          || call.pc.getSenders().find((x) => x.track?.kind === old.kind);
        call.local.removeTrack(old);
        call.local.addTrack(track);
        try { await sender?.replaceTrack(track); } catch (_) { /* keeps the old sender state */ }
        if (old.kind === "video") {
          const lv = $("#call-local-video");
          if (lv) { lv.srcObject = null; lv.srcObject = call.local; lv.play?.().catch(() => {}); }
        }
      }
    } finally {
      call.recovering = false;
    }
  }
  // Android app: while a call rings or runs it may show over the lock screen;
  // the phone itself rings (notification with the phone's ringtone).
  function callScreen(on) {
    const b = window.AirgapAndroid;
    try { if (typeof b?.setCallScreen === "function") b.setCallScreen(!!on); } catch (_) { /* ignore */ }
  }
  function stopRinging() {
    const b = window.AirgapAndroid;
    try { if (typeof b?.stopRinging === "function") b.stopRinging(); } catch (_) { /* ignore */ }
  }

  const app = () => window.airgapApp || {};

  /* ── Ringing on a computer ──
   * Android rings by itself (the phone's ringtone, from its call
   * notification). A computer had nothing to hear: the call screen only showed
   * in the window, which may be hidden in the tray. So the page rings (a soft
   * two-note chime, made here: no sound file), the desktop app brings its
   * window up without taking the keyboard from you and flashes it, and a
   * notification says who calls. The notes are scheduled on the audio clock
   * for the whole time a call may ring: a hidden window's timers are slowed
   * down, the audio clock isn't. */
  const ringer = {
    ctx: null,
    start(seconds) {
      this.stop();
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      try {
        const ctx = new Ctx();
        this.ctx = ctx;
        ctx.resume?.().catch(() => {});
        const out = ctx.createGain();
        out.gain.value = 0.22;
        out.connect(ctx.destination);
        const note = (at, freq) => {
          const osc = ctx.createOscillator();
          const env = ctx.createGain();
          osc.type = "sine";
          osc.frequency.value = freq;
          env.gain.setValueAtTime(0.0001, at);
          env.gain.exponentialRampToValueAtTime(1, at + 0.015);
          env.gain.exponentialRampToValueAtTime(0.0001, at + 0.45);
          osc.connect(env).connect(out);
          osc.start(at);
          osc.stop(at + 0.5);
        };
        const t0 = ctx.currentTime + 0.05;
        for (let cycle = 0; cycle * 3 < seconds; cycle++) {  // (a ring every 3 s)
          for (let i = 0; i < 3; i++) {
            note(t0 + cycle * 3 + i * 0.36, 1318.5);  // E6
            note(t0 + cycle * 3 + i * 0.36 + 0.18, 1046.5);  // C6
          }
        }
      } catch (_) { this.ctx = null; }
    },
    stop() {
      const ctx = this.ctx;
      this.ctx = null;
      try { ctx?.close(); } catch (_) { /* closed */ }
    },
  };

  /** A call rings here (``on``), or no longer does. */
  function ringHere(on) {
    if (window.AirgapAndroid) return;  // (the phone rings by itself)
    const desktop = window.airgapDesktop;
    if (on) {
      ringer.start(RING_TIMEOUT_MS / 1000);
      try {
        desktop?.incomingCall?.(true, call.peerName,
          call.video ? "Incoming video call" : "Incoming voice call");
      } catch (_) { /* older desktop app */ }
    } else if (ringer.ctx) {
      ringer.stop();
      try { desktop?.incomingCall?.(false, "", ""); } catch (_) { /* older desktop app */ }
    }
  }

  // ICE candidates can overtake the offer (separate requests). Keep them per
  // call id for a short while and hand them over when the offer arrives.
  const earlyIce = new Map();
  function stashEarlyIce(from, sig) {
    const key = `${from}:${sig.call_id}`;
    const list = earlyIce.get(key) || [];
    if (list.length < 64) list.push(sig.candidate);
    earlyIce.set(key, list);
    setTimeout(() => earlyIce.delete(key), 30000);
  }

  // ICE config for one call: this phone's own local media forwarder (on
  // 127.0.0.1). Media then travels inside the encrypted Airgap session over
  // the direct connection, so calls work wherever text does; no outside
  // STUN/TURN servers.
  async function iceConfig(peer) {
    try {
      const res = await fetch(`/api/call/ice?peer=${encodeURIComponent(peer)}`, { credentials: "same-origin" });
      if (res.ok) return await res.json();
    } catch (_) { /* fall through */ }
    return { iceServers: [] };
  }

  /** The RTCPeerConnection part of the ICE config, whether the contact is
   *  reached over a serial radio, and what that radio carries. */
  function splitIceConfig(cfg) {
    const { narrow, radio, path, ...rtc } = cfg || {};
    if (path) call.path = path;  // (what a shared screen may send: screenPlan)
    return { rtc, narrow: !!narrow, radio: narrow ? (radio || null) : null };
  }

  // Over a radio: the planned voice (an older node sends no plan: the
  // settings every radio call had before 0.19.7).
  const radioVoice = () => call.radio?.voice || tuning.RADIO_VOICE;
  // Video may be sent: not on a radio, or on one fast enough for it.
  const videoAllowed = () => !call.narrow || !!call.radio?.video;
  const tooSlow = (radio) => !!radio && !radio.voice;

  function sayTooSlow(radio) {
    app().toast?.(`The radio link is too slow for a call: it carries about ${tuning.kbs(radio.rate)}, `
      + `a call needs ${tuning.kbs(radio.voice_min)}.`, "error");
  }

  function sayVoiceOnly(radio, lead = "Calling with voice only") {
    app().toast?.(radio
      ? `${lead}: video needs a link of ${tuning.kbs(radio.video_min)} or more, `
        + `this radio carries about ${tuning.kbs(radio.rate)}.`
      : `${lead}: video calls need Wi-Fi or mobile data, this call goes over the radio.`);
  }

  /** The call's link, as the node says it is now. */
  function setLink(narrow, radio) {
    call.narrow = narrow;
    call.radio = narrow ? radio : null;
    tuning.useCamera(narrow && radio?.video ? tuning.radioCamera(radio.video) : null);
  }

  function describe(sdp) {
    if (!call.narrow) return tuning.mungeVideoSdp(sdp);
    const voice = tuning.radioVoiceSdp(sdp, radioVoice());
    return call.radio?.video ? tuning.mungeVideoSdp(voice) : voice;
  }

  async function localDescription(pc, description) {
    await pc.setLocalDescription({ type: description.type, sdp: describe(description.sdp) });
  }

  async function remoteDescription(pc, type, sdp) {
    await pc.setRemoteDescription({ type, sdp: call.narrow ? sdp : tuning.mungeVideoSdp(sdp) });
  }

  /** The voice encoder's cap and the playback delay, for the link the call
   *  is on now (once negotiated: before that, some WebViews refuse it). */
  async function tuneVoice(pc) {
    await tuning.limitVoiceSender(pc, call.narrow ? radioVoice() : null);
    if (call.narrow) tuning.tuneVoiceReceivers(pc);
  }

  /** Connected: the camera's encoder settings (and a shared screen's), and
   *  playback as soon as frames arrive. */
  async function tuneConnection(pc) {
    for (const sender of pc.getSenders?.() || []) {
      if (sender.track?.kind === "video") await tuneVideoSender(sender, call.sharing);
    }
    for (const receiver of pc.getReceivers?.() || []) {
      if (receiver.track?.kind === "video") tuning.tuneReceiver(receiver);
    }
    if (call.narrow && pc === call.pc) await tuneVoice(pc);
  }

  /* ── A call whose session moves to the radio, or off it ──
   * Serial is turned on in Settings during a call: the picture would never
   * get through and voice packets made for Wi-Fi are too many for the line. So the call
   * asks its node now and then how the contact is reached; when that changes,
   * video stops (unless the line carries it), the voice is capped at once,
   * and the caller sends a new offer so both sides use the radio's packet
   * length (or go back to normal when the session leaves the radio). */
  const linkKey = (narrow, radio) => JSON.stringify([narrow, radio?.voice || null, radio?.video || null]);

  async function checkLink() {
    const pc = call.pc;
    if (!pc || !call.peer || !inCall() || call.lostAt) return;
    let cfg;
    try {
      const res = await fetch(`/api/call/link?peer=${encodeURIComponent(call.peer)}`, { credentials: "same-origin" });
      if (!res.ok) return;
      cfg = await res.json();
    } catch (_) {
      return;
    }
    if (pc !== call.pc) return;
    if (cfg.path && cfg.path !== call.path) {
      call.path = cfg.path;  // (e.g. moved from the internet to the same Wi-Fi)
      call.screenKey = "";
    }
    if (await linkChanged(!!cfg.narrow, cfg.radio || null) && call.role === "caller") restartIce({ ice: false });
  }

  /** Apply a changed link to the running call. True if it changed. */
  async function linkChanged(narrow, radio) {
    if (linkKey(narrow, narrow ? radio : null) === linkKey(call.narrow, call.radio)) {
      if (narrow && radio) call.radio = radio;  // (the measured rate, for messages)
      return false;
    }
    const onto = narrow && !call.narrow;
    setLink(narrow, radio);
    if (narrow && tooSlow(radio)) {
      sayTooSlow(radio);
      hangup("failed");
      return false;
    }
    if (narrow && !radio?.video && (call.video || call.sharing || call.local?.getVideoTracks().length)) {
      // No picture over this line: the camera (or the shared screen) stops.
      call.sharing = false;
      call.video = false;
      call.speaker = false;
      await useVideoTrack(null);
      $("#call-overlay")?.classList.remove("video", "local-on");
      $("#call-toggle-camera")?.classList.add("hidden");
      $("#call-switch-camera")?.classList.add("hidden");
      showSharing();
      routeAudio(true);
      sayVoiceOnly(radio, "The call moved to the radio and goes on with voice only");
    } else if (onto) {
      app().toast?.("The call moved to the radio");
    }
    $("#call-share-screen")?.classList.toggle("hidden", !(canShareScreen() && videoAllowed()));
    updateButtons();
    if (call.pc) {
      await tuneVoice(call.pc);
      await tuneConnection(call.pc);
    }
    return true;
  }

  function tuneWhenConnected(pc) {
    pc.addEventListener("connectionstatechange", () => {
      if (pc.connectionState === "connected") tuneConnection(pc);
    });
  }

  /** Answered: the call must connect within a while, or it ends with a reason. */
  function startConnectTimer() {
    clearTimeout(call.connectTimer);
    call.connectTimer = setTimeout(() => {
      if (call.state !== "connecting" || call.lostAt) return;
      app().toast?.(call.narrow
        ? "The call couldn't connect over the radio: the radio link is too slow or too busy"
          + " for a call (a file transfer on it also slows calls down)."
        : "Call could not connect — check that the contact is online (a text message should get ✓✓).",
      "error");
      hangup("failed");
    }, call.narrow ? RADIO_CONNECT_TIMEOUT_MS : CONNECT_TIMEOUT_MS);
  }

  function newCallId() {
    const a = new Uint8Array(12);
    crypto.getRandomValues(a);
    return Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  async function signal(peer, payload) {
    const res = await app().apiPost?.(
      "/api/call/signal",
      { recipient_hash: peer, signal: payload },
      { silent: true }
    );
    return !!res?.ok;
  }

  /* ── UI ── */
  function setStatus(text) {
    const el = $("#call-status");
    if (el) el.textContent = text;
  }

  function showOverlay(mode) {
    const ov = $("#call-overlay");
    if (!ov) return;
    ov.classList.remove("hidden");
    ov.dataset.mode = mode;
    ov.classList.toggle("video", call.video);
    $("#call-peer-name").textContent = call.peerName || "Contact";
    const avatar = $("#call-avatar");
    if (avatar) avatar.textContent = (call.peerName || "?").trim().charAt(0).toUpperCase() || "?";
    $("#call-incoming-actions")?.classList.toggle("hidden", mode !== "incoming");
    $("#call-active-actions")?.classList.toggle("hidden", mode === "incoming");
    if (mode !== "incoming") ringHere(false);
    // A voice call can only be answered with voice; a video call offers both.
    $("#call-accept-video")?.classList.toggle("hidden", !call.video);
    $("#call-toggle-camera")?.classList.toggle("hidden", !call.video);
    $("#call-speaker")?.classList.toggle("hidden", !nativeAudio());
    $("#call-switch-camera")?.classList.add("hidden");
    $("#call-minimize")?.classList.toggle("hidden", mode === "incoming");
    if (mode === "incoming") expand();  // (a ringing call is always full screen)
    if (call.video && mode !== "incoming") showSwitchIfTwoCameras();
    renderTiles();
    updateButtons();
    nativeCall();
  }

  async function showSwitchIfTwoCameras() {
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const cams = devices.filter((d) => d.kind === "videoinput").length;
      const show = call.video && call.state !== "idle" && call.state !== "incoming" && cams > 1;
      $("#call-switch-camera")?.classList.toggle("hidden", !show);
    } catch (_) { /* leave it hidden */ }
  }

  /** Front <-> rear camera, without renegotiating: the outgoing track is replaced.
   * Most phones can't open two cameras at once, so the old one closes first. */
  async function openCamera(facing) {
    try {
      return await navigator.mediaDevices.getUserMedia({
        video: { ...tuning.cameraConstraints(facing), facingMode: { exact: facing } },
      });
    } catch (_) {
      return navigator.mediaDevices.getUserMedia({ video: { facingMode: facing } });
    }
  }

  async function switchCamera() {
    if (!call.pc || !call.local || call.switching) return;
    call.switching = true;
    const want = call.facing === "user" ? "environment" : "user";
    const old = call.local.getVideoTracks()[0];
    const sender = call.pc.getSenders().find((s) => s.track === old)
      || call.pc.getSenders().find((s) => s.track?.kind === "video");
    if (old) {
      old.stop();
      call.local.removeTrack(old);
    }
    let facing = want;
    let stream = null;
    try {
      stream = await openCamera(want);
    } catch (err) {
      app().toast?.(`Could not switch camera: ${err?.message || err?.name || "error"}`, "error");
      facing = call.facing;
      try { stream = await openCamera(facing); } catch (_) { /* no camera now */ }
    }
    const track = stream?.getVideoTracks()[0];
    if (track) {
      track.enabled = !call.cameraOff;
      call.local.addTrack(track);
      try { await sender?.replaceTrack(track); } catch (_) { /* keeps the old sender state */ }
      call.facing = facing;
    }
    call.switching = false;
    $("#call-overlay")?.classList.toggle("rear-camera", call.facing === "environment");
    const lv = $("#call-local-video");
    if (lv) {
      lv.srcObject = null;
      lv.srcObject = call.local;
      lv.play?.().catch(() => {});
    }
    $("#call-switch-camera")?.setAttribute("aria-label",
      call.facing === "user" ? "Switch to the rear camera" : "Switch to the front camera");
  }

  /* ── Screen sharing ──
   * The screen goes out as the call's video track (the sender's track is
   * replaced, no renegotiation), so a video call can switch camera <-> screen
   * at any time; the other side just sees a different picture. */
  async function openScreen() {
    // Up to 1080p and 120 frames a second; how much of that goes out
    // follows the connection (tuning.screenPlan, retuneScreen).
    const stream = await navigator.mediaDevices.getDisplayMedia({
      video: tuning.screenCaptureConstraints(),
      audio: false,
    });
    const track = stream.getVideoTracks()[0];
    if (!track) throw new Error("No screen was picked");
    track.contentHint = "motion";  // (smooth first; sharp text on a slow link: screenPlan)
    return track;
  }

  /** The sender of the call's video slot (every call has one, see videoSlot). */
  function videoSender() {
    const pc = call.pc;
    if (!pc) return null;
    const viaTrack = pc.getSenders().find((s) => s.track?.kind === "video");
    if (viaTrack) return viaTrack;
    const tr = pc.getTransceivers?.().find((t) => t.receiver?.track?.kind === "video"
      && t.direction !== "stopped" && !t.stopped);
    return tr?.sender || null;
  }

  /** Every call carries a video slot both ways, even a voice call or one
   *  answered with voice only: either side can then start sharing its screen
   *  (or its camera) at any time by swapping the track in, without a new
   *  negotiation. Nothing is sent while the slot has no track. */
  function videoSlot(pc) {
    const trs = pc.getTransceivers?.() || [];
    // No microphone here: still a voice slot, so their voice comes through.
    if (call.role === "caller" && !trs.some((t) => t.receiver?.track?.kind === "audio")) {
      try { pc.addTransceiver("audio", { direction: "sendrecv" }); } catch (_) { /* old WebView */ }
    }
    const video = trs.filter((t) => t.receiver?.track?.kind === "video");
    // (Not over a radio too slow for a picture: the slot would only make the
    // offer bigger, and the call slower to set up.)
    if (!video.length && call.role === "caller" && videoAllowed()) {
      try { pc.addTransceiver("video", { direction: "sendrecv" }); } catch (_) { /* old WebView */ }
      return;
    }
    for (const t of video) {
      if (t.direction === "recvonly" || t.direction === "inactive") {
        try { t.direction = "sendrecv"; } catch (_) { /* old WebView */ }
      }
    }
  }

  /** The camera's encoder settings, or a shared screen's (as smooth as the
   *  connection carries: tuning.screenPlan). */
  async function tuneVideoSender(sender, screen, available = 0) {
    if (!sender?.getParameters) return;
    if (!screen) {
      await tuning.tuneCameraSender(sender);
      return;
    }
    await tuning.tuneScreenSender(sender, screenPlanFor(available));
  }

  function screenPlanFor(available) {
    return tuning.screenPlan(call.narrow ? "serial" : call.path, available, call.radio?.video || null);
  }

  async function screenTick() {
    await retuneScreen();
    await reportScreenStats();
  }

  /* ── A shared screen's figures ──
   * While a screen is shared either way: the frames captured, encoded,
   * decoded and shown, the resolution, the bitrate, what limits the encoder,
   * losses and freezes, into the node's log (POST /api/call/stats). That is
   * where a share that isn't smooth shows why: the capture, the encoder (the
   * CPU), the connection or the receiving device. If the encoder can't keep
   * up (the CPU limits it, twice in a row), the share moves from VP9 to VP8,
   * which needs far less of it. */
  const stats = { last: null, cpuLimited: 0 };

  async function reportScreenStats() {
    const pc = call.pc;
    if (!pc || !(call.sharing || call.remoteScreen)) {
      stats.last = null;
      stats.cpuLimited = 0;
      return;
    }
    let report;
    try {
      report = await pc.getStats();
    } catch (_) {
      return;
    }
    const cur = { at: performance.now() };
    const codecs = new Map();
    report.forEach((r) => {
      if (r.type === "codec") codecs.set(r.id, r.mimeType);
      if (r.type === "candidate-pair" && (r.nominated || r.state === "succeeded")
          && r.availableOutgoingBitrate) cur.avail = r.availableOutgoingBitrate;
      if (r.kind !== "video") return;
      if (r.type === "media-source") cur.captureFps = r.framesPerSecond;
      if (r.type === "outbound-rtp") {
        Object.assign(cur, {
          enc: r.framesEncoded, out: r.bytesSent, w: r.frameWidth, h: r.frameHeight,
          limit: r.qualityLimitationReason, encoder: r.encoderImplementation,
          encTime: r.totalEncodeTime, outCodec: r.codecId,
        });
      }
      if (r.type === "inbound-rtp") {
        Object.assign(cur, {
          dec: r.framesDecoded, dropped: r.framesDropped, inBytes: r.bytesReceived,
          rw: r.frameWidth, rh: r.frameHeight, freezes: r.freezeCount, lost: r.packetsLost,
          jbDelay: r.jitterBufferDelay, jbCount: r.jitterBufferEmittedCount,
          decoder: r.decoderImplementation, inCodec: r.codecId,
        });
      }
      if (r.type === "remote-inbound-rtp") Object.assign(cur, { rLost: r.fractionLost, rtt: r.roundTripTime });
    });
    const last = stats.last;
    stats.last = cur;
    if (!last) return;
    const secs = (cur.at - last.at) / 1000;
    const rate = (k) => (cur[k] != null && last[k] != null ? (cur[k] - last[k]) / secs : null);
    const line = { path: call.narrow ? "serial" : call.path };
    if (call.sharing && cur.enc != null) {
      Object.assign(line, {
        sending: `${cur.w}x${cur.h}`, codec: (codecs.get(cur.outCodec) || "").replace("video/", ""),
        captured_fps: cur.captureFps, encoded_fps: rate("enc"),
        sent_kbps: Math.round((rate("out") || 0) * 8 / 1000),
        encode_ms: cur.enc > last.enc ? ((cur.encTime - last.encTime) * 1000) / (cur.enc - last.enc) : null,
        limited_by: cur.limit, encoder: cur.encoder,
        available_kbps: cur.avail ? Math.round(cur.avail / 1000) : null,
        their_loss_pct: cur.rLost != null ? Math.round(cur.rLost * 1000) / 10 : null,
        rtt_ms: cur.rtt != null ? Math.round(cur.rtt * 1000) : null,
        max_fps: call.screenKey.split(":")[2] || null,
      });
      stats.cpuLimited = cur.limit === "cpu" ? stats.cpuLimited + 1 : 0;
      if (stats.cpuLimited >= 2 && /vp9/i.test(codecs.get(cur.outCodec) || "")) {
        stats.cpuLimited = 0;
        await useLighterCodec();
      }
    }
    if (call.remoteScreen && cur.dec != null) {
      Object.assign(line, {
        receiving: `${cur.rw}x${cur.rh}`, in_codec: (codecs.get(cur.inCodec) || "").replace("video/", ""),
        decoded_fps: rate("dec"), dropped_fps: rate("dropped"), freezes: (cur.freezes || 0) - (last.freezes || 0),
        recv_kbps: Math.round((rate("inBytes") || 0) * 8 / 1000), lost_packets: (cur.lost || 0) - (last.lost || 0),
        jitter_buffer_ms: cur.jbCount > last.jbCount
          ? Math.round(((cur.jbDelay - last.jbDelay) * 1000) / (cur.jbCount - last.jbCount)) : null,
        decoder: cur.decoder,
      });
    }
    try {
      fetch("/api/call/stats", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(line),
      }).catch(() => {});
    } catch (_) { /* (only figures) */ }
  }

  /** The encoder can't keep up: VP8 instead of VP9 for this share (if both
   *  were agreed for the call; the browser keeps VP9 otherwise). */
  async function useLighterCodec() {
    for (const sender of [videoSender(), ...[...legs.values()].map((l) => videoSenderOf(l.pc))]) {
      if (!sender?.getParameters) continue;
      try {
        const params = sender.getParameters();
        const vp8 = (params.codecs || []).find((c) => /vp8/i.test(c.mimeType));
        if (!vp8 || !params.encodings?.length) continue;
        params.encodings.forEach((e) => { e.codec = vp8; });
        await sender.setParameters(params);
      } catch (_) { /* this browser can't switch codecs on the fly */ }
    }
  }

  /** While sharing: every 2 s, the frame rate follows what the connection
   *  carries now (WebRTC's own measurement), up to 120 a second. */
  async function retuneScreen() {
    if (!call.sharing || !call.pc) return;
    const available = await tuning.availableOutgoing(call.pc);
    const plan = screenPlanFor(available);
    const key = `${plan.contentHint}:${plan.maxBitrate}:${plan.maxFramerate}`;
    if (key === call.screenKey) return;
    call.screenKey = key;
    await tuning.tuneScreenSender(videoSender(), plan);
    for (const leg of legs.values()) {
      await tuning.tuneScreenSender(videoSenderOf(leg.pc), plan);
    }
  }

  async function useVideoTrack(track, { screen = false } = {}) {
    const old = call.local?.getVideoTracks()[0];
    const sender = videoSender();
    if (old) {
      old.onended = null;
      old.stop();
      call.local.removeTrack(old);
    }
    if (track) {
      track.enabled = true;
      call.local.addTrack(track);
    }
    try { await sender?.replaceTrack(track || null); } catch (_) { /* keeps the old sender state */ }
    call.screenKey = "";  // (a new picture: the next retune applies in full)
    if (track) await tuneVideoSender(sender, screen);
    for (const leg of legs.values()) {  // (everyone else in a group call sees it too)
      const ls = videoSenderOf(leg.pc);
      try { await ls?.replaceTrack(track || null); } catch (_) { /* keeps its state */ }
      if (track) await tuneVideoSender(ls, screen);
    }
    const lv = $("#call-local-video");
    if (lv) {
      lv.srcObject = null;
      lv.srcObject = call.local;
      lv.play?.().catch(() => {});
    }
  }

  /* ── Pinch to zoom into a screen someone shares (phone) ──
   * Two fingers zoom (up to 5×) around the point between them, one finger
   * moves the zoomed picture, a double tap goes back. Only for a shared
   * screen: a camera picture stays as it is. */
  const zoom = { scale: 1, x: 0, y: 0, pointers: new Map(), start: null, lastTap: 0 };

  function applyZoom() {
    const rv = $("#call-remote-video");
    if (!rv) return;
    rv.style.transform = zoom.scale === 1 ? "" : `translate(${zoom.x}px, ${zoom.y}px) scale(${zoom.scale})`;
  }

  function resetZoom() {
    Object.assign(zoom, { scale: 1, x: 0, y: 0, start: null });
    zoom.pointers.clear();
    applyZoom();
  }

  function clampZoom() {
    const rv = $("#call-remote-video");
    if (!rv) return;
    const w = rv.clientWidth;
    const h = rv.clientHeight;
    const maxX = (w * (zoom.scale - 1)) / 2;
    const maxY = (h * (zoom.scale - 1)) / 2;
    zoom.x = Math.max(-maxX, Math.min(maxX, zoom.x));
    zoom.y = Math.max(-maxY, Math.min(maxY, zoom.y));
  }

  function setRemoteScreen(on) {
    call.remoteScreen = on;
    $("#call-overlay")?.classList.toggle("remote-screen", on);
    if (!on) resetZoom();
  }

  function setupPinchZoom() {
    const rv = $("#call-remote-video");
    if (!rv) return;
    const active = () => call.remoteScreen && !isMini() && call.state !== "idle";
    const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
    // translate(t) scale(s) about the video's centre c: a point u of the
    // picture (from its centre) shows at c + t + s·u.
    const begin = () => {
      const pts = [...zoom.pointers.values()];
      const rect = rv.getBoundingClientRect();
      const c = { x: rect.left + rect.width / 2 - zoom.x, y: rect.top + rect.height / 2 - zoom.y };
      const mid = pts.length > 1
        ? { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 } : pts[0];
      zoom.start = pts.length ? {
        scale: zoom.scale, x: zoom.x, y: zoom.y, c, mid: { ...mid },
        dist: pts.length > 1 ? dist(pts[0], pts[1]) : 0,
      } : null;
    };
    rv.addEventListener("pointerdown", (e) => {
      if (!active() || e.pointerType !== "touch") return;
      e.stopPropagation();
      rv.setPointerCapture?.(e.pointerId);
      zoom.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (zoom.pointers.size === 1) {
        const now = Date.now();
        if (now - zoom.lastTap < 300) resetZoom();  // double tap: back to the whole screen
        zoom.lastTap = now;
        zoom.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      }
      begin();
    });
    rv.addEventListener("pointermove", (e) => {
      if (!active() || !zoom.pointers.has(e.pointerId) || !zoom.start) return;
      e.stopPropagation();
      zoom.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      const pts = [...zoom.pointers.values()];
      const s0 = zoom.start;
      if (pts.length > 1 && s0.dist > 0) {
        const s1 = Math.max(1, Math.min(5, s0.scale * (dist(pts[0], pts[1]) / s0.dist)));
        const m1 = { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 };
        // The picture point under the fingers at the start stays under them.
        const ux = (s0.mid.x - s0.c.x - s0.x) / s0.scale;
        const uy = (s0.mid.y - s0.c.y - s0.y) / s0.scale;
        zoom.scale = s1;
        zoom.x = m1.x - s0.c.x - s1 * ux;
        zoom.y = m1.y - s0.c.y - s1 * uy;
      } else if (pts.length === 1 && zoom.scale > 1) {
        zoom.x = s0.x + (pts[0].x - s0.mid.x);
        zoom.y = s0.y + (pts[0].y - s0.mid.y);
      }
      clampZoom();
      applyZoom();
    });
    const end = (e) => {
      if (!zoom.pointers.delete(e.pointerId)) return;
      if (zoom.scale <= 1.02) resetZoom();
      else begin();
    };
    rv.addEventListener("pointerup", end);
    rv.addEventListener("pointercancel", end);
  }

  /** Tell everyone in the call whether you send your screen (their phone
   *  then lets them pinch to zoom into it) or your camera. */
  function announceSharing() {
    if (!call.id || call.sentSharing === call.sharing) return;
    call.sentSharing = call.sharing;
    for (const h of [call.peer, ...legs.keys()].filter(Boolean)) {
      signal(h, { type: "screen", call_id: call.id, on: !!call.sharing });
    }
  }

  function showSharing() {
    announceSharing();
    const ov = $("#call-overlay");
    ov?.classList.toggle("screen-sharing", call.sharing);
    // A voice call shows pictures while one of you shares a screen.
    ov?.classList.toggle("video", call.video || call.sharing || !!call.remoteVideo);
    if (call.sharing) ov?.classList.add("local-on");
    const b = $("#call-share-screen");
    if (b) {
      b.classList.toggle("active", call.sharing);
      b.setAttribute("aria-pressed", call.sharing ? "true" : "false");
      b.setAttribute("aria-label", call.sharing ? "Stop sharing your screen" : "Share your screen");
    }
    if (call.sharing) $("#call-switch-camera")?.classList.add("hidden");
    else showSwitchIfTwoCameras();
  }

  function stopWhenEnded(track) {
    // The browser's own "Stop sharing" bar ends the track: back to the camera.
    track.onended = () => { if (call.sharing) toggleScreen(); };
  }

  async function toggleScreen() {
    if (!call.pc || !call.local || call.switching) return;
    if (!call.sharing && !videoAllowed()) {
      sayVoiceOnly(call.radio, "A screen can't be shared here");
      return;
    }
    call.switching = true;
    try {
      if (!call.sharing) {
        let track;
        try {
          track = await openScreen();
        } catch (err) {
          if (err?.name !== "NotAllowedError" && err?.name !== "AbortError") {
            app().toast?.(`Could not share the screen: ${err?.message || err?.name || "error"}`, "error");
          }
          return;
        }
        if (!videoSender()) {
          track.stop();
          app().toast?.("Screen sharing needs Airgap 0.18.3 or newer on both devices", "error");
          return;
        }
        await useVideoTrack(track, { screen: true });
        call.sharing = true;
        call.cameraOff = false;
        stopWhenEnded(track);
      } else {
        call.sharing = false;
        let track = null;
        if (call.video) {
          try { track = (await openCamera(call.facing)).getVideoTracks()[0] || null; } catch (_) { /* no camera */ }
        }
        await useVideoTrack(track);  // (a voice call goes back to no picture)
        if (track) track.enabled = !call.cameraOff;
        if (!call.video) $("#call-overlay")?.classList.remove("local-on");
      }
    } finally {
      call.switching = false;
      showSharing();
      updateButtons();
    }
  }

  function updateButtons() {
    const set = (sel, off, label) => {
      const b = $(sel);
      if (!b) return;
      b.classList.toggle("off", off);
      b.setAttribute("aria-pressed", off ? "true" : "false");
      if (label) b.setAttribute("aria-label", label);
    };
    set("#call-mute", call.muted, call.muted ? "Unmute microphone" : "Mute microphone");
    set("#call-toggle-camera", call.cameraOff, call.cameraOff ? "Turn camera on" : "Turn camera off");
    const spk = $("#call-speaker");
    if (spk) {
      spk.classList.toggle("active", call.speaker);
      spk.setAttribute("aria-pressed", call.speaker ? "true" : "false");
    }
  }

  /* ── Back to the chat while the call goes on ──
   * The call shrinks to a small window over the app (their video, or a pill
   * with the timer for a voice call): drag it anywhere, tap it for full
   * screen, or hang up from it. Android's back gesture does the same. */
  function minimize() {
    const ov = $("#call-overlay");
    if (!ov || ov.classList.contains("hidden") || call.state === "incoming" || call.state === "idle") {
      return false;
    }
    if (!ov.classList.contains("mini")) {
      ov.classList.add("mini");
      ov.setAttribute("aria-modal", "false");
      if (call.peer) app().openChat?.(call.peer, call.peerName);
      enterPip().then((floating) => ov.classList.toggle("floating", floating));
    }
    return true;
  }

  /* ── Desktop app: the small call window floats outside Airgap ──
   * Back to the chat during a video call opens the system's picture-in-
   * picture window: drag it anywhere on the screen, resize it, hang up or
   * mute from it; its "back" button (or clicking it) brings the full call
   * view back in Airgap. */
  const pipWanted = () => !!window.airgapDesktop && !!document.pictureInPictureEnabled;
  let pipActive = false;

  async function enterPip() {
    const rv = $("#call-remote-video");
    const hasPicture = call.remote?.getVideoTracks().some((t) => t.readyState === "live" && !t.muted);
    if (!pipWanted() || !rv || !hasPicture || pipActive) return false;
    try {
      await rv.play?.();
      await rv.requestPictureInPicture();
      pipActive = true;
      setPipActions();
      return true;
    } catch (_) {
      return false;  // (not allowed right now: the small window in Airgap stays)
    }
  }

  function exitPip() {
    if (!pipActive) return;
    pipActive = false;
    if (document.pictureInPictureElement) document.exitPictureInPicture?.().catch(() => {});
  }

  function setPipActions() {
    const ms = navigator.mediaSession;
    if (!ms?.setActionHandler) return;
    const set = (action, fn) => { try { ms.setActionHandler(action, fn); } catch (_) { /* unsupported */ } };
    set("hangup", () => hangup());
    set("togglemicrophone", () => { toggleMute(); syncPipState(); });
    set("togglecamera", () => { toggleCamera(); syncPipState(); });
    syncPipState();
  }

  function syncPipState() {
    const ms = navigator.mediaSession;
    try { ms?.setMicrophoneActive?.(!call.muted); } catch (_) { /* unsupported */ }
    try { ms?.setCameraActive?.(!call.cameraOff); } catch (_) { /* unsupported */ }
  }

  function expand() {
    exitPip();
    const ov = $("#call-overlay");
    if (!ov) return;
    ov.classList.remove("mini", "floating");
    ov.style.left = ov.style.top = ov.style.right = ov.style.bottom = "";
    ov.setAttribute("aria-modal", "true");
  }

  const isMini = () => !!$("#call-overlay")?.classList.contains("mini");

  function hideOverlay() {
    expand();
    $("#call-overlay")?.classList.add("hidden");
    $("#call-overlay")?.classList.remove("remote-playing", "local-on");
    const ra = $("#call-remote-audio");
    if (ra) ra.srcObject = null;
    const rv = $("#call-remote-video");
    const lv = $("#call-local-video");
    if (rv) rv.srcObject = null;
    if (lv) lv.srcObject = null;
  }

  /** Live call latency: the measured round trip of the call's media between
   *  the two devices (RTCP), else of the connection checks. */
  async function updateLatency() {
    const el = $("#call-latency");
    const pc = call.pc;
    if (!el) return;
    if (!pc || call.state === "idle") { el.classList.add("hidden"); return; }
    let rtt = null;
    try {
      const stats = await pc.getStats();
      let media = [];
      let pair = null;
      stats.forEach((r) => {
        if (r.type === "remote-inbound-rtp" && typeof r.roundTripTime === "number") media.push(r.roundTripTime);
        if (r.type === "candidate-pair" && r.nominated && r.state === "succeeded"
            && typeof r.currentRoundTripTime === "number") pair = r.currentRoundTripTime;
      });
      media = media.filter((v) => v > 0);
      if (media.length) rtt = Math.min(...media);
      else if (pair !== null) rtt = pair;
    } catch (_) { /* (closing) */ }
    if (pc !== call.pc) return;
    if (rtt === null) { el.classList.add("hidden"); return; }
    const ms = Math.max(1, Math.round(rtt * 1000));
    el.textContent = `${ms} ms`;
    el.dataset.level = ms < 150 ? "good" : ms < 300 ? "fair" : "poor";
    el.classList.remove("hidden");
  }

  function startClock() {
    if (!call.startedAt) call.startedAt = Date.now();
    clearInterval(call.latencyTimer);
    call.latencyTimer = setInterval(updateLatency, 1000);
    updateLatency();
    clearInterval(call.healthTimer);
    call.healthTimer = setInterval(keepMediaGoing, 2000);
    clearInterval(call.linkTimer);
    call.linkTimer = setInterval(checkLink, LINK_CHECK_MS);
    clearInterval(call.screenTimer);
    call.screenTimer = setInterval(screenTick, 2000);
    clearInterval(call.clockTimer);
    call.clockTimer = setInterval(() => {
      const s = Math.floor((Date.now() - call.startedAt) / 1000);
      setStatus(`${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} · end-to-end encrypted`);
    }, 1000);
  }

  function reset() {
    ringHere(false);
    clearTimeout(call.ringTimer);
    clearTimeout(call.connectTimer);
    clearInterval(call.clockTimer);
    clearInterval(call.recoverTimer);
    clearInterval(call.healthTimer);
    clearInterval(call.latencyTimer);
    clearInterval(call.linkTimer);
    clearInterval(call.screenTimer);
    call.screenKey = "";
    tuning.useCamera(null);
    $("#call-latency")?.classList.add("hidden");
    try { call.pc?.close(); } catch (_) { /* ignore */ }
    for (const leg of legs.values()) {
      clearTimeout(leg.ringTimer);
      try { leg.pc.close(); } catch (_) { /* gone */ }
    }
    legs.clear();
    for (const held of heldLegs.values()) clearTimeout(held.timer);
    heldLegs.clear();
    renderTiles();
    $("#call-people")?.classList.add("hidden");
    exitPip();
    call.local?.getTracks().forEach((t) => t.stop());
    Object.assign(call, {
      id: null, peer: null, peerName: "", video: false, pc: null, local: null,
      remote: null, role: null, state: "idle", pendingOffer: null, pendingIce: [],
      ringTimer: null, muted: false, cameraOff: false, speaker: false,
      startedAt: 0, lostAt: 0, recoverTimer: null, restarting: false, facing: "user", switching: false,
      narrow: false, radio: null, linkTimer: null,
      connectTimer: null, healthTimer: null, recovering: false, latencyTimer: null,
      sharing: false, sentSharing: undefined, remoteScreen: false, remoteVideo: false, host: null, group: null, roster: new Map(), kicked: {},
    });
    $("#call-overlay")?.classList.remove("rear-camera", "screen-sharing", "remote-screen");
    resetZoom();
    $("#call-share-screen")?.classList.remove("active");
    routeAudio(false);  // (also ends the Android call notification)
    callScreen(false);
    $("#call-overlay")?.classList.remove("pip", "near");
    updateButtons();
    hideOverlay();
  }

  /* ── WebRTC plumbing ── */
  const AUDIO = { echoCancellation: true, noiseSuppression: true, autoGainControl: true };
  const onWindows = /Windows/i.test(navigator.userAgent || "");

  /** What to tell the user when the browser can't open the camera or microphone. */
  // "There's no such device here" (as opposed to blocked or busy).
  const NO_DEVICE = new Set(["NotFoundError", "DevicesNotFoundError", "OverconstrainedError"]);

  function mediaHelp(err, what) {
    const name = err?.name || "";
    if (name === "NotAllowedError" || name === "SecurityError") {
      return `${what} blocked. Allow it for this page (the icon at the left of the address bar)`
        + (onWindows ? " and in Windows Settings → Privacy & security → Camera / Microphone:"
          + " turn on access and \"Let desktop apps access…\" (browsers count as desktop apps)." : ".");
    }
    if (name === "NotReadableError" || name === "TrackStartError" || name === "AbortError") {
      return `${what} is busy or blocked: close other apps using it (Teams, Zoom, Skype, the Camera app,`
        + " another browser tab)" + (onWindows ? ", check the camera's privacy switch or key on the laptop"
          + " and any antivirus webcam protection" : "") + ", then try again.";
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError" || name === "OverconstrainedError") {
      return `No ${what.toLowerCase()} found on this device.`;
    }
    return `${what}: ${err?.message || name || "could not be opened"}`;
  }

  /**
   * Microphone (+ camera). The camera is tried with the preferred size, then
   * with anything it offers (some Windows webcam drivers refuse sizes), and if
   * it still can't be opened the call goes ahead with voice only.
   */
  async function getMedia(video) {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error(window.isSecureContext === false
        ? "Calls need a secure page: open Airgap at https://… or http://localhost"
        : "This device/browser does not support calls");
    }
    let videoErr = null;
    if (video) {
      const tries = [
        tuning.cameraConstraints("user"),
        { facingMode: "user", width: { ideal: 1280 }, height: { ideal: 720 } },  // (no frame-rate limit)
        true,
      ];
      for (const v of tries) {
        try {
          return await navigator.mediaDevices.getUserMedia({ audio: AUDIO, video: v });
        } catch (err) {
          videoErr = err;
          if (err?.name === "NotAllowedError" || err?.name === "SecurityError") break;
        }
      }
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: AUDIO, video: false });
    } catch (err) {
      if (!NO_DEVICE.has(err?.name || "")) {
        throw new Error(mediaHelp(videoErr && video ? videoErr : err, video ? "Camera/microphone" : "Microphone"));
      }
      // No microphone (or camera) on this computer at all: the call still
      // goes ahead. You see and hear them, they see your screen if you share
      // it; they just can't hear you.
      app().toast?.("No microphone on this device: they won't hear you, but you'll see and hear them"
        + " and can share your screen");
      return new MediaStream();
    }
    if (videoErr) {
      app().toast?.(`Voice only — ${mediaHelp(videoErr, "Camera")}`, "error");
    }
    return stream;
  }

  function createPeerConnection(config) {
    const pc = new RTCPeerConnection({ ...config, bundlePolicy: "max-bundle" });
    pc.onicecandidate = (ev) => {
      if (ev.candidate && call.peer) {
        signal(call.peer, { type: "ice", call_id: call.id, candidate: ev.candidate.toJSON() });
      }
    };
    wirePrimary(pc);
    tuneWhenConnected(pc);
    return pc;
  }

  /** The handlers of the call's main connection (also for one promoted to it
   *  when the person shown big leaves a group call). */
  function wirePrimary(pc) {
    pc.ontrack = (ev) => {
      if (!call.remote) call.remote = new MediaStream();
      if (!call.remote.getTracks().includes(ev.track)) call.remote.addTrack(ev.track);
      if (ev.track.kind === "video") {
        // Their screen (or camera) starts or stops: in a voice call the
        // picture is shown only while it comes.
        ev.track.onunmute = () => { call.remoteVideo = true; showSharing(); kickRemoteVideo(); };
        ev.track.onmute = () => {
          call.remoteVideo = false;
          if (!call.video) $("#call-overlay")?.classList.remove("remote-playing");
          showSharing();
        };
      }
      // Sound comes from the <audio> element; the <video> stays muted so the
      // voice isn't played twice. play() is explicit: autoplay alone is not
      // enough on Android WebView (it showed a play button and no sound).
      const rv = $("#call-remote-video");
      const ra = $("#call-remote-audio");
      if (rv && rv.srcObject !== call.remote) {
        rv.muted = true;
        rv.srcObject = call.remote;
      }
      if (ra && ra.srcObject !== call.remote) ra.srcObject = call.remote;
      rv?.play?.().catch(() => {});
      ra?.play?.().catch(() => {});
      // Remote audio starts now: apply earpiece/speaker again (the WebView's
      // audio engine can reset the route when it opens its output).
      if (inCall()) routeAudio(true);
    };
    // Older WebViews report only iceConnectionState: map it.
    const state = () => pc.connectionState
      || ({ checking: "connecting", completed: "connected" }[pc.iceConnectionState] ?? pc.iceConnectionState);
    pc.onconnectionstatechange = pc.oniceconnectionstatechange = () => {
      if (pc !== call.pc) return;
      const st = state();
      if (st === "connected") {
        clearTimeout(call.connectTimer);
        if (call.lostAt) {
          connectionBack();
        } else if (call.state !== "active") {
          call.state = "active";
          startClock();
          routeAudio(true);
          $("#call-remote-audio")?.play?.().catch(() => {});
          $("#call-remote-video")?.play?.().catch(() => {});
        }
      } else if (st === "failed" || st === "disconnected") {
        if (call.state === "active") {
          connectionLost();
        } else if (st === "failed" && !call.lostAt) {
          app().toast?.(
            "Call could not connect — check that the contact is online (a text message should get ✓✓).",
            "error"
          );
          hangup("failed");
        }
      }
    };
  }

  /** A picture that starts after the call did (a screen swapped in): make
   *  the player pick it up (some WebViews stay on the first, empty frame). */
  function kickRemoteVideo() {
    const rv = $("#call-remote-video");
    if (!rv || !call.remote) return;
    if (rv.srcObject !== call.remote) rv.srcObject = call.remote;
    rv.play?.().catch(() => {});
  }

  function attachLocal(stream) {
    call.local = stream;
    // Calls always start with the microphone (and camera) on.
    call.muted = false;
    call.cameraOff = false;
    stream.getTracks().forEach((t) => { t.enabled = true; });
    $("#call-overlay")?.classList.add("local-on");
    updateButtons();
    const lv = $("#call-local-video");
    if (lv) {
      lv.srcObject = stream;
      lv.muted = true;
    }
    stream.getTracks().forEach((t) => call.pc.addTrack(t, stream));
    stream.getVideoTracks().forEach((t) => tuning.prepareCameraTransceiver(call.pc, t));
    videoSlot(call.pc);
    // Only now: before the camera is open, browsers list at most one camera
    // (privacy), so a check made earlier hid the button on a phone answering.
    if (call.video) showSwitchIfTwoCameras();
    $("#call-share-screen")?.classList.toggle("hidden", !(canShareScreen() && videoAllowed()));
  }

  /* ── Surviving a network switch ──
   * The media path itself doesn't change (each side's browser talks to its
   * own node), but while the session reconnects no media flows and WebRTC
   * gives up after ~30 s. So: keep the call, say "Reconnecting…", and once
   * the session is back restart ICE (the caller sends a new offer; the callee
   * asks for one). Up to RECOVER_MS, then the call ends. */
  function connectionLost() {
    if (call.lostAt || !call.pc) return;
    call.lostAt = Date.now();
    clearInterval(call.clockTimer);
    setStatus("Reconnecting…");
    call.recoverTimer = setInterval(recoverTick, RECOVER_EVERY_MS);
  }

  function connectionBack() {
    clearInterval(call.recoverTimer);
    call.recoverTimer = null;
    call.lostAt = 0;
    call.state = "active";
    startClock();
    routeAudio(true);
    $("#call-remote-audio")?.play?.().catch(() => {});
    $("#call-remote-video")?.play?.().catch(() => {});
  }

  function recoverTick() {
    if (!call.pc || !call.lostAt) return;
    if (Date.now() - call.lostAt > RECOVER_MS) {
      app().toast?.("Call lost — the connection didn't come back", "error");
      hangup("failed");
      return;
    }
    if (call.role === "caller") restartIce();
    else signal(call.peer, { type: "restart", call_id: call.id });
  }

  // Wait until the description carries all candidates (they'd be lost if
  // sent separately while the session is still coming back).
  function gathered(pc, ms = 3000) {
    if (pc.iceGatheringState === "complete") return Promise.resolve();
    return new Promise((resolve) => {
      const done = () => {
        if (pc.iceGatheringState === "complete") {
          pc.removeEventListener("icegatheringstatechange", done);
          resolve();
        }
      };
      pc.addEventListener("icegatheringstatechange", done);
      setTimeout(resolve, ms);
    });
  }

  async function freshIceConfig(pc) {
    try {
      // (addresses may have changed, and so may the link: onto the radio or off it)
      const { rtc, narrow, radio } = splitIceConfig(await iceConfig(call.peer));
      pc.setConfiguration({ ...pc.getConfiguration(), ...rtc });
      if (pc === call.pc) await linkChanged(narrow, radio);
    } catch (_) { /* keep the old one */ }
  }

  /** A new offer: with new ICE (the session came back), or only new media
   *  settings (``ice: false``: the session moved to the radio or off it). */
  async function restartIce({ ice = true } = {}) {
    const pc = call.pc;
    if (!pc || call.restarting || call.role !== "caller") return;
    call.restarting = true;
    try {
      await freshIceConfig(pc);
      if (pc !== call.pc) return;
      await localDescription(pc, await pc.createOffer(ice ? { iceRestart: true } : {}));
      await gathered(pc);
      if (pc === call.pc) {
        await signal(call.peer, { type: "reoffer", call_id: call.id, sdp: pc.localDescription.sdp });
      }
    } catch (_) {
      /* the session isn't back yet: the next tick tries again */
    } finally {
      call.restarting = false;
    }
  }

  async function onReoffer(sdp) {
    const pc = call.pc;
    if (!pc || call.role !== "callee") return;
    try {
      await freshIceConfig(pc);
      if (pc !== call.pc) return;
      await remoteDescription(pc, "offer", sdp);
      await localDescription(pc, await pc.createAnswer());
      await gathered(pc);
      if (pc === call.pc) {
        await signal(call.peer, { type: "answer", call_id: call.id, sdp: pc.localDescription.sdp });
        await tuneVoice(pc);
      }
    } catch (_) { /* a newer offer follows */ }
  }

  async function flushIce() {
    const queued = call.pendingIce.splice(0);
    for (const c of queued) {
      try { await call.pc.addIceCandidate(c); } catch (_) { /* ignore stale */ }
    }
  }

  /* ── Outgoing ── */
  async function startCall(peer, peerName, video, { screen = false } = {}) {
    if (!peer) return;
    if (call.state !== "idle") {
      app().toast?.("Already in a call", "error");
      return;
    }
    const { rtc, narrow, radio } = splitIceConfig(await iceConfig(peer));
    if (narrow && tooSlow(radio)) {
      sayTooSlow(radio);
      return;
    }
    if (narrow && video && !radio?.video) {
      // Under what a picture needs: voice only (and no screen).
      video = false;
      screen = false;
      sayVoiceOnly(radio);
    }
    Object.assign(call, {
      id: newCallId(), peer, peerName, video, role: "caller", state: "outgoing",
      speaker: video, host: me(), roster: new Map(), kicked: {}, group: null,
    });
    setLink(narrow, radio);
    showOverlay("outgoing");
    setStatus("Starting…");
    try {
      call.pc = createPeerConnection(rtc);
      if (screen && video) {
        // Screen share: the microphone plus the screen as the video.
        let shown = null;
        try {
          shown = await openScreen();
        } catch (err) {
          if (err?.name === "NotAllowedError" || err?.name === "AbortError") {
            reset();  // (picker closed: no call)
            return;
          }
          // The screen couldn't be captured: call with the camera instead of
          // giving up on the call.
          app().toast?.(`Could not share the screen (${err?.message || err?.name || "error"}): `
            + "calling with the camera", "error");
        }
        if (!shown) {
          attachLocal(await getMedia(video));
          await localDescription(call.pc, await call.pc.createOffer());
          setStatus("Calling…");
          const sentCam = await signal(peer, {
            type: "offer", call_id: call.id, video, sdp: call.pc.localDescription.sdp,
          });
          if (!sentCam) {
            app().toast?.(`${peerName || "Contact"} is not reachable right now`, "error");
            reset();
            return;
          }
          call.ringTimer = setTimeout(() => {
            if (call.state === "outgoing") {
              app().toast?.("No answer");
              hangup("timeout");
            }
          }, RING_TIMEOUT_MS);
          return;
        }
        let voice;
        try {
          voice = await getMedia(false);
        } catch (err) {
          shown.stop();
          throw err;
        }
        voice.addTrack(shown);
        attachLocal(voice);
        call.sharing = true;
        stopWhenEnded(shown);
        showSharing();
      } else {
        attachLocal(await getMedia(video));
      }
      await localDescription(call.pc, await call.pc.createOffer());
      setStatus("Calling…");
      const sent = await signal(peer, {
        type: "offer", call_id: call.id, video, sdp: call.pc.localDescription.sdp,
      });
      if (!sent) {
        app().toast?.(`${peerName || "Contact"} is not reachable right now`, "error");
        reset();
        return;
      }
      call.ringTimer = setTimeout(() => {
        if (call.state === "outgoing") {
          app().toast?.("No answer");
          hangup("timeout");
        }
      }, RING_TIMEOUT_MS);
    } catch (err) {
      app().toast?.(err?.message || "Could not start the call (microphone/camera permission?)", "error");
      if (call.peer) signal(call.peer, { type: "hangup", call_id: call.id, reason: "no_media" });
      reset();
    }
  }

  /* ── Incoming ── */
  function onOffer(from, sig) {
    // The same offer again (page reopened from the ringing notification).
    if (call.id && call.id === sig.call_id && call.peer === from) return;
    if (call.state !== "idle") {
      signal(from, { type: "busy", call_id: sig.call_id });
      return;
    }
    const out = kickedFrom.get(sig.call_id);
    if (out !== undefined && (out === -1 || out > Date.now())) {
      signal(from, { type: "hangup", call_id: sig.call_id, reason: "kicked" });  // (removed from it)
      return;
    }
    const peer = app().peerByHash?.(from);
    Object.assign(call, {
      id: sig.call_id, peer: from, peerName: peer?.name || from.slice(0, 8),
      video: !!sig.video, role: "callee", state: "incoming", pendingOffer: sig.sdp,
    });
    // A group call: who's in it already (you connect to them once you answer).
    const group = sig.group && typeof sig.group === "object" ? sig.group : null;
    call.host = group && /^[0-9a-f]{32}$/.test(String(group.host)) ? String(group.host) : from;
    call.group = group ? {
      members: (Array.isArray(group.members) ? group.members : []).slice(0, MAX_PEOPLE)
        .filter((m) => m && /^[0-9a-f]{32}$/.test(String(m.hash)) && String(m.hash) !== me()),
    } : null;
    call.roster = new Map((call.group?.members || []).map((m) => [String(m.hash), String(m.name || "").slice(0, 64)]));
    const key = `${from}:${sig.call_id}`;
    call.pendingIce.push(...(earlyIce.get(key) || []));
    earlyIce.delete(key);
    showOverlay("incoming");
    const others = call.group?.members?.length || 0;
    setStatus(others
      ? `Group call · with ${call.group.members.slice(0, 3).map((m) => m.name || nameOf(m.hash)).join(", ")}${others > 3 ? ` and ${others - 3} more` : ""}`
      : call.video ? "Incoming video call" : "Incoming voice call");
    if (window.AirgapAndroid) {
      callScreen(true);  // the phone rings by itself (call notification)
    } else {
      ringHere(true);
      if (!window.airgapDesktop?.incomingCall) {  // (a browser: its own notification)
        app().notifyUser?.(
          call.peerName,
          call.video ? "Incoming video call" : "Incoming voice call",
          { tag: `call-${from}` }
        );
      }
      if (navigator.vibrate) navigator.vibrate([400, 200, 400, 200, 400]);
    }
    call.ringTimer = setTimeout(() => {
      if (call.state === "incoming") decline("timeout");
    }, RING_TIMEOUT_MS);
    if (answerWanted && Date.now() - answerWanted < RING_TIMEOUT_MS) {
      answerWanted = 0;
      accept(call.video);
    }
  }

  // Android: "Hang up" on the call notification or the floating window.
  window.onAndroidHangUp = () => {
    if (call.state !== "idle") hangup();
  };

  // Android: "Answer" on the ringing notification.
  window.onAndroidAnswerCall = () => {
    if (call.state === "incoming") accept(call.video);
    else if (call.state === "idle") answerWanted = Date.now();
  };

  async function accept(withVideo) {
    if (call.state !== "incoming") return;
    clearTimeout(call.ringTimer);
    stopRinging();
    call.state = "connecting";
    const { rtc, narrow, radio } = splitIceConfig(await iceConfig(call.peer));
    if (call.state !== "connecting") return;  // hung up meanwhile
    if (narrow && tooSlow(radio)) {
      sayTooSlow(radio);
      decline("failed");
      return;
    }
    setLink(narrow, radio);
    if (withVideo && call.video && !videoAllowed()) sayVoiceOnly(radio, "Answering with voice only");
    call.video = !!withVideo && call.video && videoAllowed();  // (no video over a slow radio)
    call.speaker = call.video;
    showOverlay("active");
    setStatus("Connecting…");
    startConnectTimer();
    try {
      call.pc = createPeerConnection(rtc);
      await remoteDescription(call.pc, "offer", call.pendingOffer);
      await flushIce();
      attachLocal(await getMedia(call.video));
      await localDescription(call.pc, await call.pc.createAnswer());
      if (narrow) await tuneVoice(call.pc);
      await signal(call.peer, { type: "answer", call_id: call.id, sdp: call.pc.localDescription.sdp });
      if (call.group) joinGroup();
    } catch (err) {
      app().toast?.(err?.message || "Could not answer (microphone/camera permission?)", "error");
      hangup("no_media");
    }
  }

  function decline(reason = "declined") {
    if (call.peer) signal(call.peer, { type: "hangup", call_id: call.id, reason });
    reset();
  }

  function hangup(reason = "hangup") {
    if (call.id) leaveGroup(reason);
    if (call.peer && call.id) signal(call.peer, { type: "hangup", call_id: call.id, reason });
    reset();
  }

  async function onSignal(evt) {
    const from = evt?.hash_id;
    const sig = evt?.signal || {};
    if (!from || typeof sig !== "object") return;
    if (await onGroupSignal(from, sig)) return;
    if (sig.type === "offer") {
      onOffer(from, sig);
      return;
    }
    if (from !== call.peer || sig.call_id !== call.id) {
      if (sig.type === "ice" && sig.candidate && sig.call_id) stashEarlyIce(from, sig);
      return;
    }
    switch (sig.type) {
      case "answer":
        if (call.role !== "caller" || !call.pc) return;
        clearTimeout(call.ringTimer);
        if (call.state === "outgoing") {
          call.state = "connecting";
          setStatus("Connecting…");
          startConnectTimer();
        }
        try {
          await remoteDescription(call.pc, "answer", sig.sdp);
        } catch (_) {
          return;  // answer to an older restart offer
        }
        await tuneVoice(call.pc);
        if (call.sharing) await tuneVideoSender(videoSender(), true);
        await flushIce();
        call.sentSharing = undefined;
        announceSharing();  // (a call started as a screen share)
        break;
      case "reoffer":
        await onReoffer(sig.sdp);
        break;
      case "screen":
        setRemoteScreen(!!sig.on);
        break;
      case "restart":
        restartIce();
        break;
      case "ice":
        if (!sig.candidate) return;
        if (call.pc?.remoteDescription) {
          try { await call.pc.addIceCandidate(sig.candidate); } catch (_) { /* ignore */ }
        } else {
          call.pendingIce.push(sig.candidate);
        }
        break;
      case "busy":
        app().toast?.(`${call.peerName} is on another call`);
        reset();
        break;
      case "hangup":
        if ((call.state === "incoming" || call.state === "outgoing")
            && sig.reason !== "no_media" && sig.reason !== "not_verified") {
          app().toast?.(sig.reason === "declined" ? "Call declined" : "Call ended");
        }
        if (sig.reason === "not_verified") {
          app().toast?.(`${call.peerName} only takes calls from verified contacts: verify each other `
            + "(the shield next to the name), then call again", "error");
        }
        if (sig.reason === "no_media") {
          app().toast?.(`${call.peerName}'s device couldn't open its microphone — the call was`
            + " ended there. Check the camera/microphone permissions on that device.", "error");
        }
        if (legs.size && inCall()) {
          call.roster?.delete(from);
          promoteOrEnd(`${call.peerName} left the call`);
          if (isHost()) sendRoster();
          break;
        }
        reset();
        break;
      default:
        break;
    }
  }

  function toggleMute() {
    call.muted = !call.muted;
    call.local?.getAudioTracks().forEach((t) => { t.enabled = !call.muted; });
    updateButtons();
  }

  function toggleCamera() {
    call.cameraOff = !call.cameraOff;
    call.local?.getVideoTracks().forEach((t) => { t.enabled = !call.cameraOff; });
    updateButtons();
  }

  function toggleSpeaker() {
    call.speaker = !call.speaker;
    // Not only once "active": older WebViews never report connectionState.
    if (inCall()) routeAudio(true);
    updateButtons();
  }

  /* ── Group calls ──
   * More than two people: everyone connects to everyone. The call's main
   * connection (call.pc, the person shown big) is joined by a "leg" per extra
   * person, each its own RTCPeerConnection sharing this device's microphone,
   * camera or screen. Whoever started the call (the host) adds people (their
   * phone rings with the list of who's in it; once they answer, they connect
   * to each of the others) and can remove someone for a while. Only contacts
   * who verified each other can connect, as for any call. */
  const MAX_PEOPLE = 6;  // you included
  const legs = new Map();  // contact hash -> { peer, name, pc, remote, state }
  const kickedFrom = new Map();  // call id -> until (ms; -1: until that call ends)
  const KICK_CHOICES = [[60_000, "1 minute"], [300_000, "5 minutes"], [900_000, "15 minutes"],
    [-1, "Until the call ends"]];

  const me = () => app().myHash?.() || "";
  const isHost = () => !!call.host && call.host === me();
  const nameOf = (hash) => app().peerByHash?.(hash)?.name
    || call.roster?.get(hash) || String(hash || "").slice(0, 8);
  /** Who's in the call besides you: hash -> name. */
  function people() {
    const out = new Map();
    if (call.peer) out.set(call.peer, call.peerName || nameOf(call.peer));
    for (const [h, l] of legs) out.set(h, l.name);
    for (const [h, n] of call.roster || []) if (h !== me() && !out.has(h)) out.set(h, n);
    return out;
  }
  function kickedUntil(hash) {
    const until = call.kicked?.[hash];
    if (until === undefined) return 0;
    if (until !== -1 && until < Date.now()) {
      delete call.kicked[hash];
      return 0;
    }
    return until;
  }

  function allPcs() {
    return [call.pc, ...[...legs.values()].map((l) => l.pc)].filter(Boolean);
  }

  /** The video sender of any of the call's connections. */
  function videoSenderOf(pc) {
    const viaTrack = pc.getSenders().find((s) => s.track?.kind === "video");
    if (viaTrack) return viaTrack;
    return pc.getTransceivers?.().find((t) => t.receiver?.track?.kind === "video" && !t.stopped)?.sender
      || null;
  }

  /** This device's microphone/camera/screen into a new leg, with a voice and
   *  a video slot both ways even if this device has no microphone or camera. */
  function addLocalTo(pc, answering) {
    call.local?.getTracks().forEach((t) => pc.addTrack(t, call.local));
    call.local?.getVideoTracks().forEach((t) => { if (!call.sharing) tuning.prepareCameraTransceiver(pc, t); });
    const trs = pc.getTransceivers?.() || [];
    for (const kind of ["audio", "video"]) {
      const mine = trs.filter((t) => t.receiver?.track?.kind === kind);
      if (!mine.length && !answering) {
        try { pc.addTransceiver(kind, { direction: "sendrecv" }); } catch (_) { /* old WebView */ }
      }
      for (const t of mine) {
        if (t.direction === "recvonly" || t.direction === "inactive") {
          try { t.direction = "sendrecv"; } catch (_) { /* old WebView */ }
        }
      }
    }
  }

  async function newLeg(peer, name) {
    const { rtc } = splitIceConfig(await iceConfig(peer));
    const pc = new RTCPeerConnection({ ...rtc, bundlePolicy: "max-bundle" });
    tuneWhenConnected(pc);
    const leg = { peer, name: name || nameOf(peer), pc, remote: new MediaStream(), state: "connecting" };
    legs.set(peer, leg);
    pc.onicecandidate = (ev) => {
      if (ev.candidate && legs.get(peer) === leg) {
        signal(peer, { type: "ice", call_id: call.id, leg: true, candidate: ev.candidate.toJSON() });
      }
    };
    pc.ontrack = (ev) => {
      if (!leg.remote.getTracks().includes(ev.track)) leg.remote.addTrack(ev.track);
      ev.track.onunmute = () => renderTiles();
      renderTiles();
    };
    pc.onconnectionstatechange = () => {
      if (legs.get(peer) !== leg) return;
      leg.state = pc.connectionState;
      if (pc.connectionState === "failed") dropLeg(peer, `Lost the connection to ${leg.name}`);
      renderTiles();
      renderPeople();
    };
    renderTiles();
    renderPeople();
    return leg;
  }

  function dropLeg(peer, note = "") {
    const leg = legs.get(peer);
    if (!leg) return;
    legs.delete(peer);
    try { leg.pc.close(); } catch (_) { /* gone */ }
    if (note) app().toast?.(note);
    renderTiles();
    renderPeople();
  }

  async function flushLegIce(leg) {
    const key = `${leg.peer}:${call.id}`;
    for (const c of earlyIce.get(key) || []) {
      try { await leg.pc.addIceCandidate(c); } catch (_) { /* stale */ }
    }
    earlyIce.delete(key);
  }

  /** Connect to someone already in the call (after you joined it). */
  async function joinLeg(peer, name) {
    if (legs.has(peer) || peer === call.peer || peer === me() || kickedUntil(peer)) return;
    try {
      const leg = await newLeg(peer, name);
      addLocalTo(leg.pc, false);
      await localDescription(leg.pc, await leg.pc.createOffer());
      const ok = await signal(peer, {
        type: "offer", call_id: call.id, leg: true, video: true, sdp: leg.pc.localDescription.sdp,
      });
      if (!ok) dropLeg(peer, `Couldn't reach ${leg.name} (not your contact, or offline)`);
    } catch (_) {
      dropLeg(peer);
    }
  }

  // A newcomer connects to everyone as soon as they answer, which can be a
  // moment before the host's updated list reaches you: their offer waits
  // for it (a few seconds), then is refused if they aren't on it.
  const heldLegs = new Map();  // contact hash -> { sig, timer }
  const LEG_WAIT_MS = 8000;

  /** Is ``hash`` someone the call's host put in the call? */
  function onRoster(hash) {
    return !!call.roster?.has(hash) || hash === call.host;
  }

  function releaseHeldLegs() {
    for (const [from, held] of [...heldLegs]) {
      if (!onRoster(from)) continue;
      clearTimeout(held.timer);
      heldLegs.delete(from);
      acceptLeg(from, held.sig);
    }
  }

  /** Someone who joined the call connects to you (only people the host added). */
  async function acceptLeg(from, sig) {
    if (inCall() && sig.call_id === call.id && !onRoster(from) && !kickedUntil(from)) {
      const old = heldLegs.get(from);
      if (old) clearTimeout(old.timer);
      heldLegs.set(from, {
        sig,
        timer: setTimeout(() => {
          if (heldLegs.get(from)?.sig !== sig) return;
          heldLegs.delete(from);
          signal(from, { type: "hangup", call_id: sig.call_id, leg: true, reason: "not_in_call" });
        }, LEG_WAIT_MS),
      });
      return;
    }
    if (!inCall() || sig.call_id !== call.id || kickedUntil(from)
        || people().size + 1 > MAX_PEOPLE || legs.has(from) || from === call.peer) {
      if (!legs.has(from) && from !== call.peer) {
        signal(from, { type: "hangup", call_id: sig.call_id, leg: true, reason: "busy" });
      }
      return;
    }
    try {
      const leg = await newLeg(from, nameOf(from));
      await remoteDescription(leg.pc, "offer", sig.sdp);
      addLocalTo(leg.pc, true);
      await flushLegIce(leg);
      await localDescription(leg.pc, await leg.pc.createAnswer());
      await signal(from, { type: "answer", call_id: call.id, leg: true, sdp: leg.pc.localDescription.sdp });
      if (call.sharing) await tuneVideoSender(videoSenderOf(leg.pc), true);
      app().toast?.(`${leg.name} joined the call`);
    } catch (_) {
      dropLeg(from);
    }
  }

  /** Host: ring a contact into the call. */
  async function invite(peer) {
    if (!isHost() || !inCall() || legs.has(peer) || peer === call.peer || kickedUntil(peer)) return;
    if (people().size + 1 >= MAX_PEOPLE) {
      app().toast?.(`A call can have up to ${MAX_PEOPLE} people`, "error");
      return;
    }
    const name = nameOf(peer);
    try {
      const leg = await newLeg(peer, name);
      leg.state = "ringing";
      addLocalTo(leg.pc, false);
      await localDescription(leg.pc, await leg.pc.createOffer());
      const members = [...people()].filter(([h]) => h !== peer).map(([hash, n]) => ({ hash, name: n }));
      const ok = await signal(peer, {
        type: "offer", call_id: call.id, video: true, sdp: leg.pc.localDescription.sdp,
        group: { host: me(), members },
      });
      if (!ok) {
        dropLeg(peer, `${name} isn't reachable right now`);
        return;
      }
      app().toast?.(`Calling ${name}…`);
      leg.ringTimer = setTimeout(() => {
        if (legs.get(peer) === leg && leg.state === "ringing") {
          signal(peer, { type: "hangup", call_id: call.id, reason: "timeout" });
          dropLeg(peer, `${name} didn't answer`);
        }
      }, RING_TIMEOUT_MS);
    } catch (_) {
      dropLeg(peer);
    }
    renderPeople();
  }

  /** Host: tell everyone who's in the call and who was removed. */
  function sendRoster() {
    if (!isHost()) return;
    const members = [[me(), "host"], ...people()].map(([hash, name]) => ({
      hash, name: hash === me() ? (app().getSettings?.()?.display_name || "Host") : name,
    }));
    for (const h of people().keys()) {
      signal(h, { type: "roster", call_id: call.id, host: me(), members, kicked: call.kicked || {} });
    }
  }

  /** Host: remove someone from the call for a while (-1: until it ends). */
  async function kick(peer, ms) {
    if (!isHost()) return;
    const name = nameOf(peer);
    call.kicked = call.kicked || {};
    call.kicked[peer] = ms === -1 ? -1 : Date.now() + ms;
    signal(peer, { type: "kick", call_id: call.id, until: call.kicked[peer], ms });
    if (legs.has(peer)) dropLeg(peer);
    else if (peer === call.peer) promoteOrEnd(`${name} was removed`);
    call.roster?.delete(peer);
    sendRoster();
    app().toast?.(`${name} removed from the call${ms === -1 ? "" : ` for ${KICK_CHOICES.find((c) => c[0] === ms)?.[1] || "a while"}`}`);
    renderPeople();
  }

  /** The person shown big left: show someone else big, or end the call. */
  function promoteOrEnd(note) {
    const next = legs.values().next().value;
    if (!next) {
      if (note) app().toast?.(note);
      reset();
      return;
    }
    legs.delete(next.peer);
    try { call.pc?.close(); } catch (_) { /* gone */ }
    call.pc = next.pc;
    call.peer = next.peer;
    call.peerName = next.name;
    call.remote = next.remote;
    wirePrimary(call.pc);
    const rv = $("#call-remote-video");
    const ra = $("#call-remote-audio");
    if (rv) { rv.srcObject = call.remote; rv.play?.().catch(() => {}); }
    if (ra) { ra.srcObject = call.remote; ra.play?.().catch(() => {}); }
    $("#call-peer-name").textContent = call.peerName;
    if (note) app().toast?.(note);
    renderTiles();
    renderPeople();
  }

  /** Signals that belong to the group part of a call. True if handled. */
  async function onGroupSignal(from, sig) {
    if (sig.type === "offer" && sig.leg) {
      await acceptLeg(from, sig);
      return true;
    }
    if (!call.id || sig.call_id !== call.id) {
      if (sig.type === "ice" && sig.leg && sig.candidate && sig.call_id) stashEarlyIce(from, sig);
      return false;
    }
    if (sig.type === "roster") {
      if (from !== call.host) return true;
      call.roster = new Map((sig.members || []).filter((m) => m?.hash)
        .map((m) => [String(m.hash), String(m.name || "").slice(0, 64)]));
      call.kicked = sig.kicked && typeof sig.kicked === "object" ? { ...sig.kicked } : {};
      for (const h of [...legs.keys()]) if (kickedUntil(h)) dropLeg(h);
      releaseHeldLegs();
      renderPeople();
      return true;
    }
    if (sig.type === "kick") {
      if (from !== call.host) return true;
      const until = Number(sig.until) || -1;
      kickedFrom.set(call.id, until);
      const ms = Number(sig.ms) || 0;
      const how = until === -1 ? "" : ` for ${KICK_CHOICES.find((c) => c[0] === ms)?.[1] || "a while"}`;
      for (const h of legs.keys()) signal(h, { type: "hangup", call_id: call.id, reason: "kicked" });
      app().toast?.(`${nameOf(from)} removed you from the call${how}`, "error");
      reset();
      return true;
    }
    const leg = legs.get(from);
    if (!leg) return false;
    switch (sig.type) {
      case "answer":
        clearTimeout(leg.ringTimer);
        leg.state = "connecting";
        try { await remoteDescription(leg.pc, "answer", sig.sdp); } catch (_) { return true; }
        await flushLegIce(leg);
        if (call.sharing) await tuneVideoSender(videoSenderOf(leg.pc), true);
        if (isHost()) {
          call.roster = call.roster || new Map();
          call.roster.set(from, leg.name);
          sendRoster();
        }
        break;
      case "ice":
        if (sig.candidate) {
          if (leg.pc.remoteDescription) {
            try { await leg.pc.addIceCandidate(sig.candidate); } catch (_) { /* stale */ }
          } else {
            stashEarlyIce(from, sig);
          }
        }
        break;
      case "busy":
        dropLeg(from, `${leg.name} is on another call`);
        break;
      case "screen":
        leg.screen = !!sig.on;
        break;
      case "hangup":
        call.roster?.delete(from);
        dropLeg(from, sig.reason === "declined" ? `${leg.name} declined`
          : sig.reason === "busy" ? "" : `${leg.name} left the call`);
        if (isHost()) sendRoster();
        break;
      default:
        break;
    }
    return true;
  }

  /** Just joined a group call: connect to everyone already in it. */
  function joinGroup() {
    for (const m of call.group?.members || []) {
      const hash = String(m?.hash || "");
      if (/^[0-9a-f]{32}$/.test(hash)) joinLeg(hash, String(m.name || "").slice(0, 64));
    }
  }

  function leaveGroup(reason) {
    for (const [h, leg] of legs) {
      signal(h, { type: "hangup", call_id: call.id, reason });
      try { leg.pc.close(); } catch (_) { /* gone */ }
    }
    legs.clear();
    renderTiles();
  }

  /* The other people (besides the one shown big): a small tile each. */
  function renderTiles() {
    const box = $("#call-tiles");
    if (!box) return;
    const want = new Set(legs.keys());
    for (const el of [...box.children]) if (!want.has(el.dataset.peer)) el.remove();
    for (const leg of legs.values()) {
      let el = box.querySelector(`[data-peer="${leg.peer}"]`);
      if (!el) {
        el = document.createElement("div");
        el.className = "call-tile";
        el.dataset.peer = leg.peer;
        el.innerHTML = '<video autoplay playsinline muted></video><audio autoplay></audio>'
          + '<span class="call-tile-name"></span>';
        box.appendChild(el);
      }
      const v = el.querySelector("video");
      const a = el.querySelector("audio");
      if (v.srcObject !== leg.remote) v.srcObject = leg.remote;
      if (a.srcObject !== leg.remote) a.srcObject = leg.remote;
      v.play?.().catch(() => {});
      a.play?.().catch(() => {});
      const live = leg.remote.getVideoTracks().some((t) => !t.muted && t.readyState === "live");
      el.classList.toggle("has-video", live);
      el.querySelector(".call-tile-name").textContent = leg.state === "ringing"
        ? `${leg.name} · ringing…` : leg.state === "connected" ? leg.name : `${leg.name} · connecting…`;
    }
    box.classList.toggle("hidden", !legs.size);
    const count = $("#call-people-count");
    if (count) count.textContent = String(people().size + 1);
  }

  /* The People panel (top left, next to Chat): who's in the call; the host
     adds contacts and removes people for a while. */
  function renderPeople() {
    renderTilesCountOnly();
    const panel = $("#call-people");
    if (!panel || panel.classList.contains("hidden")) return;
    const host = isHost();
    const rows = [`<li class="call-person you"><span>You${host ? " · started the call" : ""}</span></li>`];
    for (const [hash, name] of people()) {
      const leg = legs.get(hash);
      const status = hash === call.peer ? "connected"
        : leg ? (leg.state === "ringing" ? "ringing…" : leg.state === "connected" ? "connected" : "connecting…")
          : "not connected to you (not your contact?)";
      const tag = hash === call.host ? " · started the call" : "";
      rows.push(`<li class="call-person"><span>${esc(name)}<small>${esc(status + tag)}</small></span>
        ${host ? `<button type="button" class="call-person-remove" data-kick-open="${hash}">Remove</button>` : ""}
        ${host && ui.kickOpen === hash ? `<div class="call-kick-choices">${KICK_CHOICES.map(([ms, label]) =>
          `<button type="button" data-kick="${hash}" data-ms="${ms}">${label}</button>`).join("")}</div>` : ""}
      </li>`);
    }
    let add = "";
    if (host) {
      const inCallNow = new Set([...people().keys(), me()]);
      const can = (app().callableContacts?.() || []).filter((c) => !inCallNow.has(c.hash));
      add = `<h4>Add people</h4>${can.length ? `<ul class="call-add-list">${can.map((c) => {
        const until = kickedUntil(c.hash);
        const note = until ? (until === -1 ? "removed for this call" : `removed · back in ${Math.ceil((until - Date.now()) / 60000)} min`)
          : c.online ? "online" : "offline";
        return `<li><span>${esc(c.name)}<small>${esc(note)}</small></span>
          <button type="button" data-invite="${c.hash}" ${until ? "disabled" : ""}>Add</button></li>`;
      }).join("")}</ul>` : '<p class="call-people-hint">Everyone you\'ve verified is in the call already.</p>'}
        <p class="call-people-hint">Everyone in a call connects to everyone: people who aren't each other's verified contacts won't see or hear each other.</p>`;
    } else {
      add = '<p class="call-people-hint">Only the person who started the call can add or remove people.</p>';
    }
    panel.querySelector(".call-people-body").innerHTML = `<ul class="call-people-list">${rows.join("")}</ul>${add}`;
  }
  const ui = { kickOpen: null };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
  function renderTilesCountOnly() {
    const count = $("#call-people-count");
    if (count) count.textContent = String(people().size + 1);
  }

  function togglePeople(open) {
    const panel = $("#call-people");
    if (!panel) return;
    const show = open ?? panel.classList.contains("hidden");
    panel.classList.toggle("hidden", !show);
    ui.kickOpen = null;
    renderPeople();
  }

  window.airgapOnCallSignal = onSignal;
  window.airgapCalls = {
    startCall, hangup, minimize, expand, isMini, state: () => call.state, canShareScreen,
  };

  // (Declared first: as a module this runs after the page is parsed, so
  // bind() is called right away.)
  let bound = false;
  document.addEventListener("DOMContentLoaded", bind);
  if (document.readyState !== "loading") bind();
  function bind() {
    if (bound) return;
    bound = true;
    const selected = () => app().getSelected?.();
    $("#btn-call-voice")?.addEventListener("click", () => {
      const s = selected();
      if (s) startCall(s.hash, s.name, false);
    });
    $("#btn-call-video")?.addEventListener("click", () => {
      const s = selected();
      if (s) startCall(s.hash, s.name, true);
    });
    $("#btn-call-screen")?.addEventListener("click", () => {
      const s = selected();
      if (s) startCall(s.hash, s.name, true, { screen: true });
    });
    $("#call-share-screen")?.addEventListener("click", toggleScreen);
    setupPinchZoom();
    // Your own picture (top right; grey with no camera): click it to share a
    // screen or a window instead, and again to go back.
    $("#call-local-video")?.addEventListener("click", (e) => {
      if (isMini() || !canShareScreen() || !videoAllowed() || !inCall()) return;
      e.stopPropagation();
      toggleScreen();
    });
    $("#call-remote-video")?.addEventListener("leavepictureinpicture", () => {
      if (!pipActive) return;  // (closed by us)
      pipActive = false;
      if (call.state !== "idle") {
        expand();  // ("back to Airgap" in the floating window)
        window.focus?.();
      }
    });
    $("#call-people-btn")?.addEventListener("click", (e) => { e.stopPropagation(); togglePeople(); });
    $("#call-people")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.invite) invite(b.dataset.invite);
      else if (b.dataset.kickOpen) {
        ui.kickOpen = ui.kickOpen === b.dataset.kickOpen ? null : b.dataset.kickOpen;
        renderPeople();
      } else if (b.dataset.kick) {
        ui.kickOpen = null;
        kick(b.dataset.kick, Number(b.dataset.ms));
      } else if (b.classList.contains("call-people-close")) togglePeople(false);
    });
    $("#btn-call-screen")?.classList.toggle("hidden", !canShareScreen());
    $("#call-accept-audio")?.addEventListener("click", () => accept(false));
    $("#call-accept-video")?.addEventListener("click", () => accept(true));
    $("#call-decline")?.addEventListener("click", () => decline());
    $("#call-hangup")?.addEventListener("click", () => hangup());
    $("#call-mute")?.addEventListener("click", toggleMute);
    $("#call-toggle-camera")?.addEventListener("click", toggleCamera);
    $("#call-speaker")?.addEventListener("click", toggleSpeaker);
    $("#call-switch-camera")?.addEventListener("click", switchCamera);
    // Phone at your ear (earpiece, not speaker): an ear or cheek touches with a
    // big contact area or several points at once; such touches press nothing.
    // (The Android app also turns the screen off by the proximity sensor.)
    const ov = $("#call-overlay");
    let earUntil = 0;
    const earLike = (e) => e.pointerType === "touch"
      && ((e.width || 0) > EAR_TOUCH_PX || (e.height || 0) > EAR_TOUCH_PX || !e.isPrimary);
    ov?.addEventListener("pointerdown", (e) => {
      if (inCall() && !call.speaker && earLike(e)) earUntil = Date.now() + 800;
    }, true);
    ov?.addEventListener("click", (e) => {
      if (Date.now() < earUntil) {
        e.preventDefault();
        e.stopPropagation();
      }
    }, true);
    $("#call-minimize")?.addEventListener("click", (e) => {
      e.stopPropagation();
      minimize();
    });
    $("#call-mini-hangup")?.addEventListener("click", (e) => {
      e.stopPropagation();
      hangup();
    });
    // The small window: drag it; a tap (no drag) brings the call back.
    let drag = null;
    ov?.addEventListener("pointerdown", (e) => {
      if (!isMini() || e.target.closest("#call-mini-hangup")) return;
      const r = ov.getBoundingClientRect();
      e.preventDefault();  // (dragging the window never selects the chat's text)
      drag = { id: e.pointerId, dx: e.clientX - r.left, dy: e.clientY - r.top, x: e.clientX, y: e.clientY, moved: false };
      ov.setPointerCapture?.(e.pointerId);
    });
    ov?.addEventListener("pointermove", (e) => {
      if (!drag || e.pointerId !== drag.id) return;
      if (!drag.moved && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 8) return;
      drag.moved = true;
      const r = ov.getBoundingClientRect();
      const left = Math.max(4, Math.min(window.innerWidth - r.width - 4, e.clientX - drag.dx));
      const top = Math.max(4, Math.min(window.innerHeight - r.height - 4, e.clientY - drag.dy));
      Object.assign(ov.style, { left: `${left}px`, top: `${top}px`, right: "auto", bottom: "auto" });
    });
    const endDrag = (e) => {
      if (!drag || e.pointerId !== drag.id) return;
      const tapped = !drag.moved && e.type === "pointerup";
      drag = null;
      if (tapped && isMini() && Date.now() >= earUntil) expand();
    };
    ov?.addEventListener("pointerup", endDrag);
    ov?.addEventListener("pointercancel", endDrag);
    navigator.mediaDevices?.addEventListener?.("devicechange", () => {
      if (call.local && call.video) showSwitchIfTwoCameras();
    });
    // Show the remote picture only once frames arrive (no empty player / play icon).
    const rv = $("#call-remote-video");
    const markPlaying = () => {
      if (rv.videoWidth > 0) $("#call-overlay")?.classList.add("remote-playing");
    };
    rv?.addEventListener("playing", markPlaying);
    rv?.addEventListener("resize", markPlaying);
    rv?.addEventListener("loadeddata", markPlaying);
    window.addEventListener("beforeunload", () => {
      if (call.state !== "idle") hangup();
    });
  }
})();
