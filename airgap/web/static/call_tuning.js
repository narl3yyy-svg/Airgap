/* How a call's camera video is encoded and played back.
 *
 * Shared by calls.js and the call benchmark (scripts/bench_call), so the
 * benchmark measures exactly what the app ships. The numbers here were
 * chosen with that benchmark: docs/VIDEO_BENCHMARK.md has the runs.
 */

export const CAMERA = Object.freeze({
  contentHint: "motion",            // a moving face, not a slide: smoothness first
  // VP9 with temporal layers held up best under loss (H.264 and AV1 froze
  // far more at 3 % loss); VP8 next. See docs/VIDEO_BENCHMARK.md.
  codecs: ["video/VP9", "video/VP8", "video/H264", "video/AV1"],
  maxBitrate: 2_500_000,            // bit/s: sharp 720p; more only queued frames (+37 ms)
  maxFramerate: 30,
  scalabilityMode: "L1T3",          // 3 temporal layers: a lost packet costs fewer frames
  degradation: "maintain-framerate",
  jitterBufferTarget: 0,            // ms: as little playback delay as the network allows
  startBitrate: 1500,               // kbit/s: start sharp (the browser starts at 300 and climbs)
  width: 1280, height: 720, frameRate: 30,
});

export function cameraOptions(overrides = {}) {
  return { ...CAMERA, ...overrides };
}

/* The camera settings in use: CAMERA, or a smaller picture while a call goes
 * over a serial line fast enough for video (useCamera(radioCamera(plan))). */
let current = CAMERA;
export function useCamera(options) {
  current = options || CAMERA;
}
export function camera() {
  return current;
}

/** getUserMedia video constraints for the camera. */
export function cameraConstraints(facing, o = current) {
  return {
    facingMode: facing,
    width: { ideal: o.width },
    height: { ideal: o.height },
    frameRate: { ideal: o.frameRate, max: o.frameRate },
  };
}

/* A phone that can't encode VP9 smoothly (no VP9 in its video chip and a
 * slow CPU) puts the codecs it encodes in hardware first instead: smoother
 * and far less battery. Asked once (Media Capabilities); until the answer is
 * in, the order above. */
let hardwareFirst = null;
export const codecsReady = (async () => {
  const mc = typeof navigator !== "undefined" ? navigator.mediaCapabilities : null;
  if (!mc?.encodingInfo) return;
  const efficient = new Set();
  const smooth = new Set();
  for (const mime of CAMERA.codecs) {
    try {
      const info = await mc.encodingInfo({
        type: "webrtc",
        video: { contentType: mime, width: CAMERA.width, height: CAMERA.height, bitrate: 2_000_000, framerate: CAMERA.frameRate },
      });
      if (info.supported && info.smooth) smooth.add(mime);
      if (info.supported && info.powerEfficient && info.smooth) efficient.add(mime);
    } catch (_) { /* unknown to this browser */ }
  }
  if (smooth.has(CAMERA.codecs[0]) || !efficient.size) return;
  hardwareFirst = [...CAMERA.codecs].sort((a, b) => Number(efficient.has(b)) - Number(efficient.has(a)));
})();

export function codecOrder(o = current) {
  return o === CAMERA && hardwareFirst ? hardwareFirst : o.codecs;
}

/** Before the offer or answer: the camera's content hint and codec order. */
export function prepareCameraTransceiver(pc, track, o = current) {
  if (!track || track.kind !== "video") return;
  try { track.contentHint = o.contentHint; } catch (_) { /* old WebView */ }
  const tr = pc.getTransceivers?.().find((t) => t.sender?.track === track);
  if (tr) preferVideoCodecs(tr, codecOrder(o));
}

/** Codec order for a transceiver: ours first, the rest (and RTX/RED/FEC)
 *  after, so the other side always finds one it has. */
export function preferVideoCodecs(transceiver, order = CAMERA.codecs) {
  if (!transceiver?.setCodecPreferences || !window.RTCRtpReceiver?.getCapabilities) return;
  try {
    const all = RTCRtpReceiver.getCapabilities("video")?.codecs || [];
    const rank = (c) => {
      const i = order.indexOf(c.mimeType);
      return i < 0 ? order.length : i;
    };
    const sorted = [...all].sort((a, b) => rank(a) - rank(b));
    if (sorted.length) transceiver.setCodecPreferences(sorted);
  } catch (_) { /* older WebView: its own order */ }
}

/** Once negotiated: the bitrate cap, frame rate and what gives way first
 *  when the link is short (resolution, so the motion stays smooth). */
export async function tuneCameraSender(sender, o = current) {
  if (!sender?.getParameters) return;
  try {
    const params = sender.getParameters();
    params.encodings = params.encodings?.length ? params.encodings : [{}];
    params.encodings.forEach((e) => {
      e.maxBitrate = o.maxBitrate;
      e.maxFramerate = o.maxFramerate;
    });
    params.degradationPreference = o.degradation;
    await sender.setParameters(params);
  } catch (_) { /* older WebView: the browser's own limits */ }
  if (!o.scalabilityMode) return;
  try {  // (separately: a browser that can't do it keeps the rest)
    const params = sender.getParameters();
    params.encodings.forEach((e) => { e.scalabilityMode = o.scalabilityMode; });
    await sender.setParameters(params);
  } catch (_) { /* this codec or browser: one layer */ }
}

/** Play frames as soon as the network allows (the browser still grows the
 *  buffer by itself on a jittery link). */
export function tuneReceiver(receiver, o = current) {
  if (!receiver) return;
  try {
    if ("jitterBufferTarget" in receiver) receiver.jitterBufferTarget = o.jitterBufferTarget;
  } catch (_) { /* not supported */ }
}

/** SDP for a call: video starts at startBitrate instead of climbing from
 *  300 kbit/s (seconds of a blurry picture). The browser still backs off at
 *  once if the link can't carry it. Chrome/WebView read it; others ignore it. */
export function mungeVideoSdp(sdp, o = current) {
  if (!sdp || !o.startBitrate) return sdp;
  const video = /^m=video[^\r\n]*$/m.exec(sdp);
  if (!video) return sdp;
  const pts = new Set();
  for (const m of sdp.matchAll(/^a=rtpmap:(\d+) (VP8|VP9|H264|AV1)\/90000/gim)) pts.add(m[1]);
  const param = `x-google-start-bitrate=${Math.round(o.startBitrate)}`;
  let out = sdp.replace(/^a=fmtp:(\d+) ([^\r\n]*)$/gm, (line, pt, params) => {
    if (!pts.has(pt) || params.includes("x-google-start-bitrate")) return line;
    pts.delete(pt);
    return `a=fmtp:${pt} ${params};${param}`;
  });
  for (const pt of pts) {  // (codecs without an fmtp line, e.g. VP8)
    out = out.replace(new RegExp(`^(a=rtpmap:${pt} [^\\r\\n]*)$`, "m"), `$1\r\na=fmtp:${pt} ${param}`);
  }
  return out;
}

/* ── Calls over a serial radio ──
 *
 * The node measures what the line carries and plans the call for it
 * (airgap/core/radio/calls.py, call_plan): `voice` is
 * { ptime, bitrate, playback, fec }, `video` (only on a fast line) is
 * { bitrate, width, height, fps }. Every byte counts: a radio that gets
 * 2 KB/s across carries 6 kbit/s Opus in 120 ms packets and nothing else.
 */
export const RADIO_VOICE = Object.freeze({ ptime: 60, bitrate: 8000, playback: 16000, fec: true });

/** The local SDP of a call over a radio:
 *  - Opus only (no RED, which sends every packet twice, no G.711/G.722), at
 *    the planned bitrate and packet length, mono, nothing sent during silence;
 *  - no RTP header extensions on the voice (8 to 12 bytes a packet). */
export function radioVoiceSdp(sdp, voice = RADIO_VOICE) {
  if (!sdp) return sdp;
  const parts = sdp.split(/(?=^m=)/m);
  return parts.map((part) => (part.startsWith("m=audio") ? radioAudioSection(part, voice) : part)).join("");
}

function radioAudioSection(section, voice) {
  const pt = /^a=rtpmap:(\d+) opus\/48000/im.exec(section)?.[1];
  if (!pt) return section;
  const eol = section.includes("\r\n") ? "\r\n" : "\n";
  const ours = /^(maxaveragebitrate|maxplaybackrate|stereo|sprop-stereo|useinbandfec|usedtx|cbr)=/i;
  const params = `maxaveragebitrate=${voice.bitrate};maxplaybackrate=${voice.playback};stereo=0;`
    + `sprop-stereo=0;useinbandfec=${voice.fec ? 1 : 0};usedtx=1`;
  let fmtp = params;
  const out = [];
  for (const line of section.split(/\r?\n/)) {
    if (!line) continue;
    if (line.startsWith("m=audio")) {
      const head = line.split(" ").slice(0, 3).join(" ");
      out.push(`${head} ${pt}`);
      continue;
    }
    const codec = /^a=(rtpmap|fmtp|rtcp-fb):(\d+)[ ]?(.*)$/.exec(line);
    if (codec) {
      if (codec[2] !== pt) continue;                      // another codec: not offered
      if (codec[1] === "rtcp-fb") continue;               // (transport-cc: with its extension)
      if (codec[1] === "fmtp") {
        fmtp = [...codec[3].split(";").map((p) => p.trim()).filter((p) => p && !ours.test(p)), params].join(";");
        continue;
      }
      out.push(line);
      continue;
    }
    if (/^a=(extmap:|extmap-allow-mixed|ptime:|maxptime:)/.test(line)) continue;
    out.push(line);
  }
  const at = out.findIndex((l) => l.startsWith(`a=rtpmap:${pt} `));
  out.splice(at + 1, 0, `a=fmtp:${pt} ${fmtp}`, `a=ptime:${voice.ptime}`, `a=maxptime:${voice.ptime}`);
  return out.join(eol) + eol;
}

/** Cap our own voice encoder too (the SDP tells the other side); `voice`
 *  null takes the cap off again (the call left the radio). */
export async function limitVoiceSender(pc, voice = RADIO_VOICE) {
  for (const sender of pc?.getSenders?.() || []) {
    if (sender.track?.kind !== "audio") continue;
    try {
      const params = sender.getParameters();
      params.encodings = params.encodings?.length ? params.encodings : [{}];
      params.encodings.forEach((e) => {
        if (voice) e.maxBitrate = voice.bitrate;
        else delete e.maxBitrate;
      });
      await sender.setParameters(params);
    } catch (_) { /* older WebView: the SDP limit still applies */ }
  }
}

/** Voice as soon as it arrives: the browser keeps only the buffer the
 *  radio's own jitter needs. */
export function tuneVoiceReceivers(pc) {
  for (const receiver of pc?.getReceivers?.() || []) {
    if (receiver.track?.kind !== "audio") continue;
    try {
      if ("jitterBufferTarget" in receiver) receiver.jitterBufferTarget = 0;
    } catch (_) { /* not supported */ }
  }
}

/** The camera on a serial line fast enough for video: a small picture at
 *  the bitrate the line has room for. */
export function radioCamera(video) {
  return cameraOptions({
    maxBitrate: video.bitrate,
    startBitrate: Math.round(video.bitrate * 0.6 / 1000),
    width: video.width, height: video.height,
    frameRate: video.fps, maxFramerate: video.fps,
    scalabilityMode: "L1T2",
  });
}

/** "5.6 KB/s", for messages about what a radio carries. */
export function kbs(bytesPerSecond) {
  const v = bytesPerSecond / 1000;
  return `${v >= 10 ? Math.round(v) : v.toFixed(1)} KB/s`;
}

/* ── Screen sharing ──
 *
 * Smooth first: a game or a video on the shared screen at up to 120 frames a
 * second, not the 15 a second of a slide show. How much the encoder may send
 * follows the connection:
 * - a ceiling by the kind of path the call takes (`path` from the node): the
 *   same Wi-Fi or LAN carries tens of Mbit/s, the internet a few, a serial
 *   line only what its plan says;
 * - while sharing, the frame rate follows what WebRTC measures the
 *   connection carries right now (its bandwidth estimate), so that every
 *   frame keeps enough bits to stay clean (`bitsPerFrame`): a faster
 *   connection gets more frames, a slower one fewer but not blurrier;
 * - on a connection too slow for motion (`sharpBelow`) the screen goes as
 *   sharp text at a low frame rate instead, as before.
 */
export const SCREEN = Object.freeze({
  maxFps: 120,
  minFps: 10,
  width: 1920, height: 1080,
  ceilings: { lan: 30_000_000, internet: 8_000_000 },  // bit/s
  bitsPerFrame: 110_000,  // a 1080p frame that stays clean with VP9
  sharpBelow: 1_500_000,  // bit/s: under this, sharp text at sharpFps instead of motion
  sharpFps: 15,
  share: 0.9,  // of the measured estimate the picture may use (voice needs the rest)
  scalabilityMode: "L1T3",
});

/** getDisplayMedia constraints for a shared screen. */
export function screenCaptureConstraints(s = SCREEN) {
  return {
    width: { max: s.width }, height: { max: s.height },
    frameRate: { ideal: s.maxFps, max: s.maxFps },
  };
}

/** How the screen is sent on ``path`` ("lan", "internet", "serial") with
 *  ``available`` bit/s measured (0: not known yet). ``radioVideo``: the
 *  serial line's video plan. */
export function screenPlan(path, available = 0, radioVideo = null, s = SCREEN) {
  const ceiling = path === "serial"
    ? (radioVideo?.bitrate || 0)
    : (s.ceilings[path] || s.ceilings.internet);
  const budget = available > 0 ? Math.min(ceiling, available * s.share) : ceiling;
  if (budget < s.sharpBelow) {
    return {
      maxBitrate: Math.max(ceiling, 1), maxFramerate: Math.min(s.sharpFps, radioVideo?.fps || s.sharpFps),
      degradation: "maintain-resolution", contentHint: "detail", smooth: false,
    };
  }
  const fps = Math.max(s.minFps, Math.min(s.maxFps, Math.floor(budget / s.bitsPerFrame)));
  return { maxBitrate: ceiling, maxFramerate: fps, degradation: "maintain-framerate",
    contentHint: "motion", smooth: true };
}

/** Apply a screen plan to a video sender (and its track's content hint). */
export async function tuneScreenSender(sender, plan, s = SCREEN) {
  if (!sender?.getParameters) return;
  try {
    if (sender.track && sender.track.contentHint !== plan.contentHint) {
      sender.track.contentHint = plan.contentHint;
    }
  } catch (_) { /* old WebView */ }
  try {
    const params = sender.getParameters();
    params.encodings = params.encodings?.length ? params.encodings : [{}];
    params.encodings.forEach((e) => {
      e.maxBitrate = plan.maxBitrate;
      e.maxFramerate = plan.maxFramerate;
    });
    params.degradationPreference = plan.degradation;
    await sender.setParameters(params);
  } catch (_) { /* older WebView: the browser's own limits apply */ }
  if (!plan.smooth || !s.scalabilityMode) return;
  try {  // (a lost packet costs fewer frames)
    const params = sender.getParameters();
    params.encodings.forEach((e) => { e.scalabilityMode = s.scalabilityMode; });
    await sender.setParameters(params);
  } catch (_) { /* this codec or browser: one layer */ }
}

/** What WebRTC measures the connection carries out (bit/s), 0 if not known. */
export async function availableOutgoing(pc) {
  try {
    const stats = await pc.getStats();
    let best = 0;
    stats.forEach((r) => {
      if (r.type === "candidate-pair" && (r.nominated || r.state === "succeeded")
          && r.availableOutgoingBitrate > best) best = r.availableOutgoingBitrate;
    });
    return best;
  } catch (_) {
    return 0;
  }
}
