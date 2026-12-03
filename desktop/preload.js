// What the desktop app adds to Airgap's page, and nothing else (the page
// stays sandboxed, without Node.js):
// - where on disk a file you picked or dropped is, so Airgap sends it from
//   there instead of first copying it (a 4 GB file starts at once);
// - the system's own notifications (Windows, macOS, Linux), and which one
//   you clicked, so the page opens that chat.
"use strict";

const { contextBridge, ipcRenderer, webUtils } = require("electron");

// Whether the window is in front of you (shown, not minimized, focused):
// told by the app itself when the page loads and whenever it changes (a
// page can't tell a window behind others).
let inFront = true;
ipcRenderer.on("airgap:window-state", (_event, front) => { inFront = !!front; });

contextBridge.exposeInMainWorld("airgapDesktop", {
  pathForFile(file) {
    try {
      return webUtils.getPathForFile(file) || "";
    } catch (_) {
      return ""; // (not a file from this computer: the page copies it as before)
    }
  },
  windowInFront() {
    return inFront;
  },
  notify(title, body, tag) {
    ipcRenderer.send("airgap:notify", String(title ?? ""), String(body ?? ""), String(tag ?? ""));
  },
  onNotificationClick(callback) {
    if (typeof callback !== "function") return;
    ipcRenderer.removeAllListeners("airgap:notification-click"); // (one page, one handler)
    ipcRenderer.on("airgap:notification-click", (_event, tag) => callback(String(tag || "")));
  },
});
