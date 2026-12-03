// Electron (the desktop app's own engine) opens the benchmark page and quits
// when the page has posted its result. Usage: electron runner.js URL
"use strict";
const { app, BrowserWindow } = require("electron");

app.commandLine.appendSwitch("autoplay-policy", "no-user-gesture-required");
// (direct mode: real host addresses instead of mDNS names)
app.commandLine.appendSwitch("disable-features", "WebRtcHideLocalIpsWithMdns");

app.whenReady().then(() => {
  const win = new BrowserWindow({
    width: 700, height: 460, title: "Airgap call benchmark", show: true,
    webPreferences: { backgroundThrottling: false },
  });
  win.webContents.on("console-message", (_e, _level, message) => console.log("[page]", message));
  win.loadURL(process.argv[process.argv.length - 1]);
});
