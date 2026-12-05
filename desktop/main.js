// Airgap desktop app (Windows, macOS, Linux): runs the Airgap node (bundled Python
// and Tor) in the background, shows its page in a window, and keeps it
// running in the system tray / menu bar when the window is closed.
//
// The node is the same program as `run.bat web` / `./run.sh web` (same data
// folder, same identity and contacts). It is started with `--desktop`: it
// prints one line with its port, access token and the SHA-256 of its
// localhost certificate, and stops cleanly when this app closes its stdin.
"use strict";

const { app, BrowserWindow, Menu, Notification, Tray, desktopCapturer, dialog, ipcMain,
  nativeImage, session, shell, systemPreferences } = require("electron");
const { spawn } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const path = require("path");
const { badgeLabel, drawBadge } = require("./badge");
const updater = require("./updater");

// Linux on Wayland (KDE Plasma, GNOME): a native Wayland window. Screen
// sharing then hands frames over on the graphics card: as an X11 window
// (XWayland, before 0.20.6) a shared screen reached about 33 frames a second
// on a 60 Hz screen, as a Wayland window 57. The cost: the desktop doesn't
// tell a Wayland window it was minimized, so minimizing leaves Airgap on the
// taskbar (closing the window still puts it in the tray). AIRGAP_X11=1 runs
// it as an X11 window again (minimizing then puts it in the tray): Electron
// reads that switch only from the command line, so the app starts itself
// again with it, once, in a split second.
if (process.platform === "linux"
    && (process.env.XDG_SESSION_TYPE === "wayland" || !!process.env.WAYLAND_DISPLAY)
    && !!process.env.DISPLAY  // (XWayland is there)
    && process.env.AIRGAP_X11 === "1"
    && process.env.AIRGAP_X11_RELAUNCH !== "1"
    && !process.argv.some((a) => a.startsWith("--ozone-platform"))) {
  process.env.AIRGAP_X11_RELAUNCH = "1";
  relaunchSelf(["--ozone-platform=x11"]);
  app.exit(0);
  return;  // (nothing else in this copy: not even the single-instance lock)
}

const APP_ID = "com.airgap.desktop";
const READY_PREFIX = "AIRGAP-DESKTOP ";
const START_TIMEOUT_MS = 90_000; // (first start: keys, certificate, Tor)
const STOP_TIMEOUT_MS = 12_000;
const LOG_KEEP = 400; // lines kept for the "couldn't start" dialog
const RESTART_CODE = 75; // (airgap/routes/api.py: DESKTOP_RESTART_CODE)
const RELAUNCH_CODE = 76; // (DESKTOP_RELAUNCH_CODE: an update was installed, start the new app)

const STARTING_PAGE = `<!doctype html><html><head><meta charset="utf-8"><title>Airgap</title>
<style>html,body{height:100%;margin:0;background:#06080C;color:#9fb3c8;font:15px system-ui,sans-serif}
body{display:flex;align-items:center;justify-content:center}</style></head>
<body><div>Starting Airgap…</div></body></html>`;

let win = null;
let tray = null;
let backend = null;
let info = null; // { port, token, cert_sha256, version }
let quitting = false;
let stopped = false;
let restarts = [];
const logLines = [];
let logStream = null;
const startHidden = process.argv.includes("--hidden");

// Electron's own files (caches, page storage, logs) in their own folder. By
// default they'd go to %APPDATA%\Airgap on Windows: the node's data folder,
// with your identity and chats, which run.bat uses too.
app.setPath("userData", path.join(app.getPath("appData"), "Airgap Desktop"));
app.setAppLogsPath(path.join(app.getPath("userData"), "logs"));

// The second copy tells the running one its version: after an update was
// installed (while the old one kept running in the tray), opening Airgap
// restarts it as the new version instead of showing the old window.
if (!app.requestSingleInstanceLock({ version: app.getVersion() })) {
  app.quit();
} else {
  app.on("second-instance", (_event, _argv, _cwd, data) => {
    const theirs = data && typeof data.version === "string" ? data.version : "";
    if (theirs && theirs !== app.getVersion()) {
      log(`Airgap ${theirs} was opened while ${app.getVersion()} runs: restarting into it`);
      quitting = true;
      stopBackend().then(() => {
        relaunchSelf();
        app.exit(0);
      });
      return;
    }
    showWindow();
  });
}
if (process.platform === "win32") app.setAppUserModelId(APP_ID);

// ── The node ──

function backendRoot() {
  if (process.env.AIRGAP_DESKTOP_BACKEND) return process.env.AIRGAP_DESKTOP_BACKEND;
  if (app.isPackaged) return path.join(process.resourcesPath, "backend");
  const arch = process.arch === "arm64" ? "arm64" : "x64";
  const os = { win32: "win", darwin: "mac" }[process.platform] || "linux";
  return path.join(__dirname, "backend", `${os}-${arch}`);
}

function backendPaths() {
  const root = backendRoot();
  const exe = process.platform === "win32" ? ".exe" : "";
  const python = process.platform === "win32"
    ? path.join(root, "python", "python.exe")
    : path.join(root, "python", "bin", "python3");
  const tor = path.join(root, "tor", "tor", `tor${exe}`);
  return { root, python, tor };
}

function log(line) {
  const text = String(line).replace(/\?token=[A-Za-z0-9_-]+/g, "?token=…");
  logLines.push(text);
  if (logLines.length > LOG_KEEP) logLines.splice(0, logLines.length - LOG_KEEP);
  try {
    logStream?.write(`${new Date().toISOString()} ${text}\n`);
  } catch (_) { /* (log file gone) */ }
  if (process.env.AIRGAP_DESKTOP_DEBUG) console.log(text);
}

function openLog() {
  const dir = app.getPath("logs");
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, "airgap.log");
  try {
    if (fs.existsSync(file) && fs.statSync(file).size > 5 * 1024 * 1024) {
      fs.renameSync(file, `${file}.1`);
    }
  } catch (_) { /* keep appending */ }
  logStream = fs.createWriteStream(file, { flags: "a" });
  return file;
}

function startBackend() {
  const { python, tor, root } = backendPaths();
  if (!fs.existsSync(python)) {
    fatal(`Airgap's Python wasn't found at\n${python}\n\nReinstall Airgap.`);
    return;
  }
  info = null;
  stopped = false;
  const env = {
    ...process.env,
    AIRGAP_DESKTOP: "1",
    // Updates: how this copy installs one, and where the node downloads it.
    AIRGAP_DESKTOP_INSTALL: installKind,
    AIRGAP_UPDATE_DIR: updateDir(),
  };
  if (fs.existsSync(tor)) env.AIRGAP_TOR_BINARY = tor;
  // -I: ignore PYTHON* variables and user packages; -B: write nothing into
  // the app (it's signed on macOS; the bytecode is compiled at build time).
  // -X utf8: UTF-8 output on Windows too (-I ignores PYTHONUTF8).
  const args = ["-I", "-B", "-X", "utf8", "-m", "airgap", "web", "--desktop"];
  log(`Starting the Airgap node (${app.getVersion()}) from ${root}`);
  backend = spawn(python, args, {
    cwd: root, env, windowsHide: true, stdio: ["pipe", "pipe", "pipe"],
  });
  const timer = setTimeout(() => {
    if (!info) fatal("The Airgap node didn't start in time.", true);
  }, START_TIMEOUT_MS);
  let buffer = "";
  const onData = (chunk) => {
    buffer += chunk.toString("utf8");
    let nl;
    while ((nl = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, nl).replace(/\r$/, "");
      buffer = buffer.slice(nl + 1);
      if (line.startsWith(READY_PREFIX)) {
        try {
          info = JSON.parse(line.slice(READY_PREFIX.length));
        } catch (e) {
          log(`Bad ready line: ${e}`);
          continue;
        }
        clearTimeout(timer);
        log(`Node ready on port ${info.port}`);
        onReady();
      } else if (line.trim()) {
        log(line);
      }
    }
  };
  backend.stdout.on("data", onData);
  backend.stderr.on("data", (c) => c.toString("utf8").split(/\r?\n/).forEach((l) => l && log(l)));
  backend.stdin.on("error", () => {}); // (it may already be gone)
  backend.on("error", (err) => {
    clearTimeout(timer);
    fatal(`Couldn't start the Airgap node: ${err.message}`, true);
  });
  backend.on("exit", (code, signal) => {
    clearTimeout(timer);
    log(`Node stopped (code ${code}${signal ? `, ${signal}` : ""})`);
    backend = null;
    stopped = true;
    if (quitting) return;
    const wasReady = !!info;
    info = null;
    if (code === RELAUNCH_CODE) {
      // A newer Airgap was installed while this one ran (it stays in the
      // tray): start the new app, main process included.
      log("Restarting into the installed update");
      quitting = true;
      relaunchSelf();
      app.exit(0);
      return;
    }
    if (code === RESTART_CODE) {
      // It asked to be started again (a restored backup, a setting that needs it).
      setTimeout(startBackend, 300);
      return;
    }
    if (!wasReady) {
      fatal("The Airgap node stopped while starting.", true);
      return;
    }
    // It ran and stopped by itself (e.g. after restoring a backup, or a
    // crash): start it again, but not in a loop.
    const now = Date.now();
    restarts = restarts.filter((t) => now - t < 60_000);
    if (restarts.length < 3) {
      restarts.push(now);
      setTimeout(startBackend, 1000);
    } else {
      fatal("The Airgap node keeps stopping.", true);
    }
  });
}

function stopBackend() {
  return new Promise((resolve) => {
    if (!backend || stopped) return resolve();
    const proc = backend;
    const done = () => resolve();
    proc.once("exit", done);
    try {
      proc.stdin.end(); // the node stops cleanly (closes its ports, saves)
    } catch (_) { /* gone */ }
    setTimeout(() => {
      if (!stopped) {
        log("Node didn't stop in time: ending it");
        try { proc.kill(); } catch (_) { /* gone */ }
      }
      setTimeout(done, 1500);
    }, STOP_TIMEOUT_MS);
  });
}

function fatal(message, withLog = false) {
  log(message);
  if (quitting) return;
  const tail = logLines.slice(-14).join("\n");
  const already = /another airgap instance|could not bind|address already in use|only one usage of each socket address|errno 98|errno 48|10048/i.test(tail);
  const detail = already
    ? "Another copy of Airgap seems to be running (run.bat / run.sh, or the app for another user). Close it and start Airgap again."
    : (withLog ? `Last lines of the log (${app.getPath("logs")}):\n\n${tail}` : "");
  dialog.showMessageBoxSync({
    type: "error", title: "Airgap", message, detail, buttons: ["Quit"],
  });
  quitting = true;
  stopBackend().then(() => app.exit(1));
}

// ── The window ──

function origin() {
  return info ? `https://127.0.0.1:${info.port}` : "";
}

function sameOrigin(url) {
  try {
    return !!info && new URL(url).origin === origin();
  } catch (_) {
    return false;
  }
}

function certMatches(cert) {
  // Electron gives "sha256/<base64 of the DER's SHA-256>"; the node gives hex.
  if (!info || !cert) return false;
  try {
    const der = cert.data
      ? Buffer.from(cert.data.replace(/-----[^-]+-----/g, "").replace(/\s+/g, ""), "base64")
      : null;
    const hex = der ? crypto.createHash("sha256").update(der).digest("hex") : "";
    const fromFp = cert.fingerprint?.startsWith("sha256/")
      ? Buffer.from(cert.fingerprint.slice(7), "base64").toString("hex") : "";
    const want = String(info.cert_sha256 || "").toLowerCase();
    return !!want && (hex === want || fromFp === want);
  } catch (_) {
    return false;
  }
}

function setUpSession() {
  const ses = session.defaultSession;
  ses.setUserAgent(`${ses.getUserAgent()} AirgapDesktop/${app.getVersion()}`);
  // The page's certificate is self-made by the node: trust exactly that one
  // (its SHA-256 came from the node itself), on 127.0.0.1 only.
  ses.setCertificateVerifyProc((req, callback) => {
    if (req.hostname === "127.0.0.1" || req.hostname === "localhost") {
      callback(certMatches(req.certificate) ? 0 : -2);
    } else {
      callback(-3); // (anything else: Chromium's normal checks)
    }
  });
  const allowed = new Set([
    "media", "notifications", "clipboard-sanitized-write", "clipboard-read", "fullscreen",
    "speaker-selection", "fileSystem", "display-capture",
  ]);
  ses.setPermissionRequestHandler((wc, permission, callback, details) => {
    const ok = allowed.has(permission) && sameOrigin(details.requestingUrl || wc.getURL());
    if (ok && permission === "media" && process.platform === "darwin") {
      // macOS asks once per app for the camera and microphone.
      const kinds = details.mediaTypes?.length ? details.mediaTypes : ["audio"];
      Promise.all(kinds.map((k) => systemPreferences.askForMediaAccess(
        k === "video" ? "camera" : "microphone")))
        .then((answers) => callback(answers.every(Boolean)))
        .catch(() => callback(false));
      return;
    }
    callback(ok);
  });
  ses.setPermissionCheckHandler((_wc, permission, requestingOrigin) =>
    allowed.has(permission) && sameOrigin(requestingOrigin));
  ses.setDevicePermissionHandler(() => false);
  // Screen sharing in a call: only for Airgap's own page, and only what you
  // pick (macOS shows its own picker; elsewhere a screen or window list).
  ses.setDisplayMediaRequestHandler((request, callback) => {
    if (!sameOrigin(request.securityOrigin || request.frame?.url || "")) {
      callback({});
      return;
    }
    pickScreen().then((source) => callback(source ? { video: source } : {}))
      .catch(() => callback({}));
  });
  // (No useSystemPicker: on macOS 15+ the system's picker replaced this
  // handler, so Airgap never checked Screen Recording permission, and without
  // it macOS lets an app see only its own windows: sharing showed just Airgap.)
}

/** Linux on Wayland (KDE Plasma, GNOME): the system's own picker (the
 * screen-cast portal) chooses; every getSources call opens it again. */
function onWayland() {
  return process.platform === "linux"
    && (process.env.XDG_SESSION_TYPE === "wayland" || !!process.env.WAYLAND_DISPLAY);
}

/** macOS: sharing the screen needs Screen Recording permission. Without it
 * macOS only lets an app capture its own windows (you'd only see Airgap,
 * even sharing the entire screen). Asks before the first share. */
async function macScreenAllowed() {
  if (process.platform !== "darwin") return true;
  const status = systemPreferences.getMediaAccessStatus("screen");
  if (status === "granted") return true;
  const parent = win && !win.isDestroyed() ? win : undefined;
  const firstTime = status === "not-determined";
  const { response } = await dialog.showMessageBox(parent, {
    type: "question",
    title: "Allow screen sharing",
    message: "Allow Airgap to see your screen and other apps' windows?",
    detail: "macOS needs your permission before Airgap can share your screen or another "
      + "app's window in a call. Until then it only shows Airgap's own window.\n\n"
      + (firstTime
        ? "Click Allow, then turn on Airgap in the list macOS shows "
        : "Click Allow to open System Settings, then turn on Airgap ")
      + "(Privacy & Security → Screen & System Audio Recording). macOS then asks to quit "
      + "and reopen Airgap: do that, and share again.\n\n"
      + "After an Airgap update you may need to turn it off and on again there.",
    buttons: ["Allow…", "Not now"],
    defaultId: 0,
    cancelId: 1,
    noLink: true,
  });
  if (response !== 0) return false;
  // Asking for sources makes macOS show its own permission prompt (the first
  // time) and puts Airgap in the Screen Recording list.
  try {
    await desktopCapturer.getSources({ types: ["screen"], thumbnailSize: { width: 1, height: 1 } });
  } catch (_) { /* ignore */ }
  if (systemPreferences.getMediaAccessStatus("screen") === "granted") return true;
  shell.openExternal("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture");
  return false;
}

async function pickScreen() {
  if (!(await macScreenAllowed())) return null;
  if (onWayland()) {
    // One request: the portal shows its own list (screens and windows) and
    // returns what was picked. Asking for screens and windows separately
    // opened the picker twice, and the second one ended the share.
    const picked = await desktopCapturer.getSources({ types: ["screen"] });
    return picked[0] || null;
  }
  const sources = await desktopCapturer.getSources({ types: ["screen", "window"] });
  const screens = sources.filter((s) => s.id.startsWith("screen:"));
  const windows = sources.filter((s) => s.id.startsWith("window:") && s.name && !/^Airgap/.test(s.name));
  const choices = [...screens, ...windows].slice(0, 12);
  if (choices.length <= 1) return choices[0] || null;
  const labels = choices.map((s, i) => (s.id.startsWith("screen:")
    ? (screens.length > 1 ? `Screen ${i + 1}` : "Entire screen")
    : `Window: ${s.name.slice(0, 40)}`));
  const { response } = await dialog.showMessageBox(win && !win.isDestroyed() ? win : undefined, {
    type: "question",
    title: "Share your screen",
    message: "What should your contact see?",
    buttons: [...labels, "Cancel"],
    cancelId: labels.length,
    defaultId: 0,
    noLink: true,
  });
  return response < choices.length ? choices[response] : null;
}

function createWindow() {
  win = new BrowserWindow({
    width: 1200,
    height: 820,
    minWidth: 380,
    minHeight: 520,
    show: false,
    title: "Airgap",
    backgroundColor: "#06080C",
    icon: path.join(__dirname, "assets", "icon-256.png"),
    autoHideMenuBar: true,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: true,
      preload: path.join(__dirname, "preload.js"), // (window.airgapDesktop: file paths, notifications)
    },
  });
  win.removeMenu?.();
  const wc = win.webContents;
  win.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(STARTING_PAGE)}`);
  // Only the node's own page in this window; links elsewhere open in the browser.
  wc.on("will-navigate", (event, url) => {
    if (!sameOrigin(url)) {
      event.preventDefault();
      openExternal(url);
    }
  });
  wc.setWindowOpenHandler(({ url }) => {
    if (sameOrigin(url)) {
      return {
        action: "allow",
        overrideBrowserWindowOptions: {
          autoHideMenuBar: true,
          webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
        },
      };
    }
    openExternal(url);
    return { action: "deny" };
  });
  wc.on("render-process-gone", (_e, details) => {
    log(`Page process gone: ${details.reason}`);
    if (!quitting && info) setTimeout(() => loadPage(), 1000);
  });
  // The page asks for notifications only while you aren't looking at it;
  // the count on the tray icon goes when you are again.
  for (const what of ["focus", "blur", "show", "hide", "minimize", "restore"]) {
    win.on(what, () => setImmediate(onWindowState));
  }
  wc.on("did-finish-load", onWindowState);
  win.on("close", (event) => {
    if (quitting) return;
    event.preventDefault(); // keep running in the tray / menu bar
    win.hide();
    remindTray();
  });
  // Minimizing goes to the tray too (like closing): not to the taskbar.
  // (macOS keeps its Dock behaviour: there the window minimizes as usual.)
  win.on("minimize", (event) => {
    if (process.platform === "darwin" || quitting) return;
    event.preventDefault?.();
    win.hide();
  });
  win.once("ready-to-show", () => {
    if (!startHidden) win.show();
  });
}

function loadPage() {
  if (!win || !info) return;
  // Drop the HTTP cache first: the window only shows the node's own local
  // page, and a copy cached by an older version (before the page was sent
  // as no-store) would show the old layout with the new code after an
  // update. (Only the HTTP cache: unread counts and other page storage stay.)
  session.defaultSession.clearCache()
    .catch((e) => log(`Couldn't clear the page cache: ${e.message}`))
    .finally(() => {
      if (!win || win.isDestroyed() || !info) return;
      win.loadURL(`${origin()}/?token=${encodeURIComponent(info.token)}`).catch((e) => {
        log(`Page didn't load: ${e.message}`);
      });
    });
}

function openExternal(url) {
  try {
    const u = new URL(url);
    if (["https:", "http:", "mailto:"].includes(u.protocol)) shell.openExternal(url);
  } catch (_) { /* not a URL */ }
}

function showWindow() {
  if (!win) return;
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
  if (process.platform === "darwin") app.dock?.show();
}

function onReady() {
  if (!win) createWindow();
  loadPage();
  updateTray();
}

// ── Notifications (messages, calls, contact requests) ──
//
// The page asks for one when Airgap isn't in front of you (window hidden in
// the tray, minimized, or behind other windows). Shown by the system:
// Windows' Action Center, macOS Notification Center, Linux's notification
// daemon (libnotify). Clicking one brings the window up and opens the chat.

const NOTIFY_MAX_SHOWN = 20;
const shownNotes = new Map(); // tag -> Notification (kept: Windows drops click events of collected ones)
let noteIcon = null;

function notificationIcon() {
  if (process.platform === "darwin") return undefined; // (macOS shows the app's own icon)
  if (!noteIcon) noteIcon = nativeImage.createFromPath(path.join(__dirname, "assets", "icon-256.png"));
  return noteIcon.isEmpty() ? undefined : noteIcon;
}

function forgetNote(tag, note) {
  if (shownNotes.get(tag) === note) shownNotes.delete(tag);
}

function windowInFront() {
  return !!win && !win.isDestroyed() && win.isVisible() && !win.isMinimized() && win.isFocused();
}

function onWindowState() {
  if (!win || win.isDestroyed()) return;
  const front = windowInFront();
  if (front && unseen) {
    unseen = 0; // (you opened Airgap: the count on the tray icon goes)
    showUnseen();
  }
  try {
    win.webContents.send("airgap:window-state", front);
  } catch (_) { /* (page reloading) */ }
}

function showNotification(title, body, tag) {
  if (!Notification.isSupported()) return;
  if (windowInFront()) return; // (you're looking at Airgap: the page shows it already)
  const key = tag || `note-${Date.now()}`;
  const old = shownNotes.get(key);
  if (old) { // (a newer message from the same chat replaces the older one)
    shownNotes.delete(key);
    try { old.close(); } catch (_) { /* already gone */ }
  }
  while (shownNotes.size >= NOTIFY_MAX_SHOWN) {
    const [oldestTag, oldest] = shownNotes.entries().next().value;
    shownNotes.delete(oldestTag);
    try { oldest.close(); } catch (_) { /* already gone */ }
  }
  const note = new Notification({
    title: title || "Airgap",
    body,
    icon: notificationIcon(),
    silent: false,
    urgency: tag.startsWith("call-") ? "critical" : "normal", // (Linux)
  });
  note.on("click", () => {
    forgetNote(key, note);
    showWindow();
    if (win && !win.isDestroyed()) win.webContents.send("airgap:notification-click", tag);
  });
  note.on("close", () => forgetNote(key, note));
  note.on("failed", (_e, error) => {
    forgetNote(key, note);
    log(`Notification failed: ${error}`);
  });
  shownNotes.set(key, note);
  note.show();
}

ipcMain.on("airgap:notify", (event, title, body, tag) => {
  // Only Airgap's own page (in its window) may notify.
  if (!win || win.isDestroyed() || event.sender !== win.webContents) return;
  if (!sameOrigin(event.senderFrame?.url || "")) return;
  if (windowInFront()) return; // (you're looking at Airgap: the page shows it already)
  const text = (v, max) => (typeof v === "string" ? v : "").replace(/\s+/g, " ").trim().slice(0, max);
  unseen = Math.min(unseen + 1, 999);
  showUnseen();
  showNotification(text(title, 120), text(body, 300), text(tag, 160));
});

// A call rings: the window comes up (without taking the keyboard from what
// you're doing) and flashes on the taskbar, and a notification says who
// calls; the page rings. All of it stops once the call is answered,
// declined or no longer rings.
ipcMain.on("airgap:incoming-call", (event, on, name, what) => {
  if (!win || win.isDestroyed() || event.sender !== win.webContents) return;
  if (!sameOrigin(event.senderFrame?.url || "")) return;
  const text = (v, max) => (typeof v === "string" ? v : "").replace(/\s+/g, " ").trim().slice(0, max);
  if (on) {
    if (!win.isVisible() || win.isMinimized()) win.showInactive();
    if (!win.isFocused()) win.flashFrame(true);
    showNotification(text(name, 120) || "Airgap", text(what, 120) || "Incoming call", "call-ring");
  } else {
    win.flashFrame(false);
    const note = shownNotes.get("call-ring");
    if (note) {
      shownNotes.delete("call-ring");
      try { note.close(); } catch (_) { /* already gone */ }
    }
  }
});

// ── Updates ──
//
// The page finds a newer release (Settings → General, or now and then by
// itself, like other messengers) and the node downloads this computer's
// installer, signed by the Airgap release key. Here it's checked again and
// installed (updater.js), and Airgap starts again as the new version.

const installKind = updater.installKind({ packaged: app.isPackaged });
let installing = false;

function updateDir() {
  return path.join(app.getPath("userData"), "updates");
}

/** Installers left from an earlier update (it's installed now: this runs). */
function clearOldUpdates() {
  try {
    fs.rmSync(updateDir(), { recursive: true, force: true });
  } catch (e) {
    log(`Couldn't remove old update files: ${e.message}`);
  }
}

/** Stop the node and quit; `then` runs once it's stopped (starts the
 * installer). If that fails, Airgap starts again as it was. */
async function quitFor(then) {
  quitting = true;
  await stopBackend();
  try {
    await then();
  } catch (e) {
    log(`Couldn't start the update: ${e.message}`);
    relaunchSelf();
  }
  app.exit(0);
}

/** Start this app again once this copy has quit, with ``extra`` arguments.
 * On Linux as an ordinary process (updater.relaunchCommand says why). */
function relaunchSelf(extra = []) {
  const args = [...process.argv.slice(1), ...extra];
  if (process.platform === "linux") {
    const { cmd, args: cmdArgs } = updater.relaunchCommand(process.pid, process.execPath, args);
    try {
      spawn(cmd, cmdArgs, { detached: true, stdio: "ignore" }).unref();
      return;
    } catch (_) { /* (no /bin/sh?) Electron's own way, then */ }
  }
  app.relaunch({ args });
}

/** Start a program on its own (it outlives Airgap); resolves once it runs. */
function launchDetached(cmd, args) {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { detached: true, stdio: "ignore", windowsHide: false });
    child.once("error", reject);
    child.once("spawn", () => {
      child.unref();
      resolve();
    });
  });
}

async function installUpdate(version) {
  if (!installKind) return { ok: false, message: "This copy of Airgap is updated by installing the new version." };
  if (installing) return { ok: false, message: "The update is already being installed." };
  installing = true;
  try {
    const file = await updater.verifiedInstaller(updateDir(), installKind, version);
    log(`Installing Airgap ${version} (${path.basename(file)}, signature and checksum checked)`);
    if (installKind === "nsis") {
      // The installer runs over this copy, silently (same folder), then
      // starts Airgap again. The node is stopped first: its files are replaced.
      await quitFor(() => launchDetached(file, ["--updated", "/S", "--force-run"]));
      return { ok: true };
    }
    if (installKind === "dmg") {
      let swap;
      try {
        swap = await updater.stageMacUpdate(spawn, file, updater.macAppBundle(), process.pid);
      } catch (e) {
        log(`Couldn't replace Airgap.app: ${e.message}`);
        shell.openPath(file);
        return {
          ok: false,
          message: "The new version is open in Finder: drag Airgap to Applications (replace the old one), "
            + "then quit and reopen Airgap.",
        };
      }
      await quitFor(() => launchDetached(swap.cmd, swap.args));
      return { ok: true };
    }
    // Linux (.deb): the system asks for your password, apt installs it.
    const result = await updater.installDeb(spawn, file);
    if (!result.ok) {
      log(`Update not installed: ${result.message}`);
      return { ok: false, message: result.message };
    }
    log("Update installed: starting the new version");
    await quitFor(() => relaunchSelf());
    return { ok: true };
  } catch (e) {
    log(`Update failed: ${e.message}`);
    return { ok: false, message: `The update couldn't be installed: ${e.message}` };
  } finally {
    installing = false;
  }
}

ipcMain.handle("airgap:install-update", (event, version) => {
  if (!win || win.isDestroyed() || event.sender !== win.webContents) return { ok: false, message: "" };
  if (!sameOrigin(event.senderFrame?.url || "")) return { ok: false, message: "" };
  return installUpdate(typeof version === "string" ? version.slice(0, 20) : "");
});

// ── Tray / menu bar ──

let reminded = false;
function remindTray() {
  if (reminded || !Notification.isSupported()) return;
  reminded = true;
  new Notification({
    title: "Airgap is still running",
    body: process.platform === "darwin"
      ? "Messages and calls still come in. Quit from the menu bar icon."
      : "Messages and calls still come in. Quit from the tray icon (next to the clock).",
    silent: true,
  }).show();
}

// The number on the tray icon (Windows, Linux), beside the menu bar icon
// and on the Dock (macOS), on the taskbar button (Windows): notifications
// that came while Airgap wasn't in front of you. Opening it clears it.
let unseen = 0;
let shownBadge = null;
function showUnseen() {
  const count = unseen;
  const label = badgeLabel(count);
  tray?.setToolTip(count ? `Airgap — ${count} new` : "Airgap");
  if (label === shownBadge) return;
  shownBadge = label;
  if (process.platform === "darwin") {
    app.dock?.setBadge(label);
    tray?.setTitle(label ? ` ${label}` : ""); // (the number beside the menu bar icon)
    return;
  }
  if (win && !win.isDestroyed()) win.flashFrame(!!count);
  if (process.platform === "linux") {
    try {
      app.setBadgeCount(count); // (the taskbar's launcher count, where the desktop shows one)
    } catch (_) { /* not supported here */ }
  }
  tray?.setImage(trayImage(label));
  if (process.platform === "win32" && win && !win.isDestroyed()) {
    win.setOverlayIcon(label ? badgeOnly(label) : null, label ? `${count} new` : "");
  }
}

/** A PNG asset with the badge drawn in (size × size pixels). The plain
 * icon's pixels are read once and kept (a few KB). */
const iconPixels = new Map();
function badgedAsset(file, size, label) {
  const key = `${file}@${size}`;
  if (!iconPixels.has(key)) {
    const img = nativeImage.createFromPath(path.join(__dirname, "assets", file));
    const s = img.getSize();
    const base = s.width === size && s.height === size ? img : img.resize({ width: size, height: size });
    const pixels = base.toBitmap();
    if (pixels.length !== size * size * 4) throw new Error(`${file} didn't load`);
    iconPixels.set(key, pixels);
  }
  const buf = Buffer.from(iconPixels.get(key)); // (a copy: the badge is drawn into it)
  drawBadge(buf, size, label);
  return nativeImage.createFromBitmap(buf, { width: size, height: size });
}

/** Windows taskbar overlay: just the badge (16 × 16). */
function badgeOnly(label) {
  const buf = Buffer.alloc(16 * 16 * 4);
  drawBadge(buf, 16, label, { full: true });
  return nativeImage.createFromBitmap(buf, { width: 16, height: 16 });
}

function trayImage(label = "") {
  if (process.platform === "darwin") {
    const img = nativeImage.createFromPath(path.join(__dirname, "assets", "trayTemplate.png"));
    img.setTemplateImage(true);
    return img;
  }
  if (!label) {
    return nativeImage.createFromPath(path.join(__dirname, "assets", "tray@2x.png"))
      .resize({ width: 16, height: 16 });
  }
  try {
    if (process.platform === "linux") {
      // (The panel scales the icon to its own size: 32 px keeps the digits sharp.)
      return badgedAsset("tray@2x.png", 32, label);
    }
    const img = badgedAsset("tray.png", 16, label);
    img.addRepresentation({ scaleFactor: 2, buffer: badgedAsset("tray@2x.png", 32, label).toPNG() });
    return img;
  } catch (e) {
    log(`Couldn't draw the unread badge: ${e.message}`);
    return trayImage("");
  }
}

function loginItemOpen() {
  try {
    return app.getLoginItemSettings({ args: ["--hidden"] }).openAtLogin;
  } catch (_) {
    return false;
  }
}

function updateTray() {
  if (!tray) {
    tray = new Tray(trayImage(shownBadge || ""));
    tray.setToolTip("Airgap");
    tray.on("click", () => showWindow()); // (Windows: a click opens the window)
  }
  const status = info ? `Airgap ${info.version} — running` : "Airgap — starting…";
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: status, enabled: false },
    { type: "separator" },
    { label: "Open Airgap", click: () => showWindow(), enabled: !!info },
    {
      label: process.platform === "darwin" ? "Open at Login" : "Start when I sign in",
      type: "checkbox",
      checked: loginItemOpen(),
      click: (item) => {
        app.setLoginItemSettings({ openAtLogin: item.checked, args: ["--hidden"] });
        updateTray();
      },
    },
    { label: "Show log file", click: () => shell.showItemInFolder(path.join(app.getPath("logs"), "airgap.log")) },
    { type: "separator" },
    { label: "Quit Airgap", click: () => quit() },
  ]));
}

function quit() {
  if (quitting) return;
  quitting = true;
  log("Quitting");
  stopBackend().then(() => app.exit(0));
}

// ── App lifecycle ──

app.on("before-quit", (event) => {
  // Cmd+Q, logging out, the installer closing the app: stop the node first.
  if (!stopped && backend) {
    event.preventDefault();
    quit();
  } else {
    quitting = true;
  }
});
app.on("window-all-closed", () => { /* stays in the tray */ });
app.on("activate", () => showWindow()); // (macOS: Dock icon clicked)

app.whenReady().then(() => {
  if (process.platform === "darwin") {
    Menu.setApplicationMenu(Menu.buildFromTemplate([
      { role: "appMenu" }, { role: "editMenu" }, { role: "viewMenu" }, { role: "windowMenu" },
    ]));
    if (startHidden) app.dock?.hide();
  } else {
    Menu.setApplicationMenu(null);
  }
  log(`Log: ${openLog()}`);
  clearOldUpdates();
  setUpSession();
  createWindow();
  updateTray();
  startBackend();
});

