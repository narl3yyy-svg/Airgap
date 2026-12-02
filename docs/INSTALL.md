> Part of the [Airgap](../README.md) documentation.

# Installation

## Desktop app: Windows 11 (x64) and macOS (Apple silicon)

The easiest way on a computer: download from [Releases](https://github.com/narl3yyy-svg/Airgap/releases). Nothing else to install: Python, Airgap and Tor are inside.

| | File | Install |
|---|---|---|
| **Windows 10/11, x64** | `Airgap-X.Y.Z-windows-x64-setup.exe` | Run it and follow the steps (no admin rights needed; installs for your user). The first time, Windows SmartScreen may say *Windows protected your PC* because the installer isn't code-signed: **More info → Run anyway**. When Windows Firewall asks about *python.exe*, allow **Private networks** (contacts on your Wi-Fi/VPN connect to it). |
| **macOS 12+, Apple silicon (M1 and later)** | `Airgap-X.Y.Z-macos-arm64.dmg` | **Easiest:** in Terminal, `curl -fsSL https://raw.githubusercontent.com/narl3yyy-svg/Airgap/main/install-mac.sh \| bash`. It downloads the latest release, checks its SHA-256, puts Airgap in *Applications* and opens it, with no warning (run it again to update). **Or** open the disk image and drag **Airgap** into *Applications*: Airgap is signed with its own certificate (*narl3yyy-svg*), not Apple's paid Developer ID, so the first time macOS says it can't check it. Open *System Settings → Privacy & Security*, scroll down and click **Open Anyway**. Allow the camera and microphone when you start your first call. The signature is the same on every version, so macOS keeps those permissions (and Screen Recording) when you update. |

How it works:

- **One window, one tray icon.** Airgap opens in its own window. Closing the window keeps Airgap running in the **system tray** (Windows, next to the clock) or the **menu bar** (macOS), so messages and calls still come in; click the icon to open it again. *Quit Airgap* in the icon's menu stops it.
- **Start when I sign in** (*Open at Login* on a Mac), in the icon's menu: Airgap starts in the background when you log in.
- **Same data as run.bat / run.sh.** The app uses the same data folder (`%APPDATA%\Airgap` on Windows, `~/.airgap` on a Mac): moving from `run.bat` keeps your identity, contacts and chats. Don't run both at once (they'd want the same ports); the app says so if you try.
- **Big files start at once:** a file you pick or drop is sent straight from where it is on your disk (no copy first, as a browser needs). Keep it there until it's sent.
- **Unread messages** show as a badge on the Dock icon (Mac) or a flashing taskbar button (Windows).
- **Log file:** the icon's menu → *Show log file* (no access token is ever written to it).
- **Private and pinned:** the window only shows Airgap's own page. It trusts exactly the certificate the Airgap process made (its SHA-256), only on 127.0.0.1. Links to other sites open in your browser. Camera, microphone and notifications are allowed for Airgap's page only.

Building the apps yourself: [desktop/README.md](../desktop/README.md).

## Desktop app: Linux (Ubuntu / Kubuntu / Debian, x64)

The same desktop app as a `.deb` package for 64-bit (x86_64 / amd64) Ubuntu 22.04 or newer, Kubuntu, Linux Mint, Debian 12 or newer and other Debian-based systems. Python 3.12, Airgap and Tor are inside the package: nothing else to install from source.

**Quickest:** from a clone of this repository, run

```bash
./install.sh
```

It downloads the latest `.deb` from Releases, checks it against its published SHA-256 and installs it with `apt` (a `.deb` next to the script is used instead, if there is one). On other Linux systems (not Debian-based, or not x64) it installs from source instead: a Python environment, an `airgap` command and an **Airgap** entry in the app menu; `./install.sh --source` does that anywhere. `./uninstall.sh` removes your data and what the source install added.

Or by hand:

1. Download `Airgap-X.Y.Z-linux-amd64.deb` from [Releases](https://github.com/narl3yyy-svg/Airgap/releases/latest).
2. Install it from a terminal in the folder you downloaded it to (`apt` also installs the few system libraries the app needs):

   ```bash
   cd ~/Downloads
   sudo apt install ./Airgap-*-linux-amd64.deb
   ```

   (Keep the `./`: it tells `apt` it's a file, not a package name.) On Kubuntu you can instead double-click the file and install it with **Discover**; `apt` gives clearer messages if something goes wrong.
3. Start **Airgap** from the application menu (*Internet* / *Network*), or run `airgap-desktop` in a terminal.

Like on Windows and macOS, closing the window keeps Airgap running in the **system tray** (on Kubuntu/KDE Plasma, next to the clock; on GNOME/Ubuntu the tray needs the *AppIndicator* extension, which Ubuntu has on by default). *Quit Airgap* in the tray icon's menu stops it. The app uses the same data folder as `./run.sh` (`~/.airgap`), so your identity, contacts and chats carry over; don't run both at once.

**USB serial** links need your user in the `dialout` group (once, then log out and back in):

```bash
sudo usermod -aG dialout $USER
```

**Updating:** install the newer `.deb` the same way; your data is kept.

**Uninstalling:**

```bash
sudo apt remove airgap
```

This removes the app but keeps your data in `~/.airgap` (and the app's window settings in `~/.config/Airgap Desktop`). To delete those too: `rm -rf ~/.airgap "$HOME/.config/Airgap Desktop"` — that deletes your identity and chats for good, so make a backup first if you might want them.

**Checking the download (optional):** `sha256sum Airgap-*-linux-amd64.deb` and compare with the checksum on the release page.

## From source: macOS (Apple silicon) and Linux

One launcher, `run.sh`, for both:

```bash
git clone https://github.com/narl3yyy-svg/Airgap.git
cd Airgap
./run.sh web
# Verbose backend logs:
./run.sh web --debug
```

Requires Python 3.12+. macOS's own `python3` is older: install Python from [python.org](https://www.python.org/downloads/macos/) or with Homebrew (`brew install python@3.12`). On Linux: e.g. `sudo apt install python3.12 python3.12-venv`.

**Tor on the first start.** If Tor isn't installed, `./run.sh web` asks in the terminal whether to download the **Tor Expert Bundle** for this computer from torproject.org (~20 MB, checksum-verified, into `Airgap/tor-expert-bundle`): the Apple-silicon (arm64) build on an M-series Mac, x86_64 or arm64 on Linux. Tor is only used to find contacts on other networks; answer **n** to skip (you won't be asked again; `./run.sh tor-setup` downloads it later). Tor you installed yourself (`brew install tor`, `sudo apt install tor`, Tor Browser) is found and used instead, and you're not asked.

**Apple silicon (M1 and later).** `run.sh` runs everything natively as arm64, even from a Terminal opened with Rosetta: it picks a Python that runs as arm64 (python.org's and Homebrew's in `/opt/homebrew` do), rebuilds a `.venv` that an Intel (x86_64) Python made, and downloads the arm64 Tor. An Intel Mac gets the x86_64 builds. There's no separate Mac script: `run.sh` checks which system it's on.

Open the link printed in the terminal — `https://127.0.0.1:9876/?token=…` (self-signed cert — accept once for localhost). The token keeps other programs on your machine out of your chats; run `airgap url` to print the link again.

Press **Ctrl+C** in the terminal to shut down cleanly.

For USB serial on Linux, add your user to the `dialout` group:

```bash
sudo usermod -aG dialout $USER
# log out and back in
./run.sh web --serial
```

## From source: Windows

```cmd
git clone https://github.com/narl3yyy-svg/Airgap.git
cd Airgap
run.bat web
```

Requires [Python 3.12+](https://www.python.org/downloads/) with **Add to PATH** checked.

The first time, if Tor isn't installed, `run.bat web` asks whether to download the **Tor Expert Bundle** from torproject.org (~20 MB, checksum-verified, into `Airgap\tor-expert-bundle`). Tor is only used to find contacts on other networks; answer **n** to skip (you won't be asked again; `run.bat tor-setup` downloads it later).

## pip install

```bash
pip install -e .
airgap web
```

## Android (Gradle + Chaquopy)

See [android/README.md](../android/README.md). The APK embeds the same `airgap/` Python code via **Chaquopy** — built **locally** with Gradle (no cloud CI).

**Prerequisites**

| Tool | Notes |
|------|--------|
| **JDK 17+** | Any JDK 17 or newer (tested with 21); set `JAVA_HOME` if `java` is not on PATH |
| **Android SDK API 34** | Platform + build-tools 34.x |
| **Python 3.12** | Used by Chaquopy at build time. If `python3` is another version, set `AIRGAP_BUILD_PYTHON=/usr/bin/python3.12` |
| **adb** | USB debugging enabled on the phone |

```bash
export ANDROID_HOME="$HOME/Android/Sdk"
export PATH="$PATH:$ANDROID_HOME/platform-tools"
```

**Clean rebuild (recommended after Python or Android changes)**

```bash
cd /path/to/Airgap
bash scripts/sync-android-python.sh          # copy airgap/ into the APK tree
cd android
rm -rf app/build .gradle build               # remove old build artifacts
./gradlew clean
./gradlew assembleDebug renameDebugApk        # development build
```

Output: `android/app/build/outputs/apk/debug/Airgap-<version>.apk` (one APK for phones, arm64; add `-PairgapAbis=arm64-v8a,x86_64` for an emulator or Chromebook)

**Release APK (installs as an update).** Every released APK is signed with the
same Airgap release key, so a new version installs over the old one with your
data kept. The key is never in this repository: GitHub Actions signs with it
from the repository's secrets ([Android APK workflow](../.github/workflows/android-apk.yml)),
or locally:

```bash
AIRGAP_KEYSTORE=/path/to/airgap-release.jks AIRGAP_KEYSTORE_PASSWORD='…' bash scripts/build-android.sh
# -> android/app/build/outputs/apk/release/Airgap-<version>.apk
```

A debug build (`bash scripts/build-android.sh debug`) is signed with a
throwaway key and can't update a released app.

**Checking a downloaded APK.** Released APKs are signed with the Airgap release
key, whose certificate SHA-256 is
`84686553789fdd9a5e77563f846dd31a951accd68e0b0175f2a428c829d24d9d`.
`apksigner verify --print-certs Airgap-X.Y.Z.apk` (Android SDK build tools)
prints it; `sha256sum -c Airgap-X.Y.Z.apk.sha256` checks the download itself.

**Install on a connected device**

```bash
adb uninstall com.airgap.app                 # optional — fresh install
adb install -r android/app/build/outputs/apk/release/Airgap-<version>.apk
adb shell am start -n com.airgap.app/.MainActivity
```

**Live logs (device attached via USB)**

```bash
adb logcat -c                               # clear old logs
adb logcat -s Airgap:* python.stderr:*      # follow Airgap + Python output
```

**On the phone:** tap **☰** for contacts, **⚙** for Settings (full-screen). Received files go to `Downloads/Airgap/Incoming` (grant storage access when prompted). TCP works over Wi‑Fi, mobile data and VPN; direct UDP/IPv6 (found via the built-in Tor) covers the rest; a USB serial radio (*Settings → Serial*) works with no network at all.

| Symptom | What to do |
|---------|------------|
| `SDK location not found` | Set `ANDROID_HOME` or `android/local.properties` with `sdk.dir=...` |
| Gradle / Java errors | Use JDK 17 or newer |
| White screen | Wait ~30s for Python; check logcat |
| File attach fails | Rebuild with v0.1.52+ (WebView file picker) |

---

## First-run setup and settings

On first launch, the web UI shows a setup wizard (or *Restore a backup* when moving from another device). Settings persist, encrypted, in `~/.airgap/settings.json`:

| Setting | Description |
|---------|-------------|
| Display name | Shown to peers on the network |
| Web port | HTTPS port (default **9876**); restart to apply |
| Keep messages | 1 day, 1 month (default), 1 year, forever, or until restart |
| Incoming files folder | Where received files are saved |
| LAN IP | Pinned interface for discovery & announce |
| Tor | *Find contacts on other networks (Tor)*, on by default: only to set up direct connections |
| Direct internet connections | Phone-to-phone over UDP (IPv4 and IPv6), on by default |
| Privacy | App lock, private notifications, backup / restore |
| Timezone | Region for the status clock (time shown at top of sidebar) |
| Show clock | Toggle live clock in the UI |

Change port from CLI: `./run.sh web --port 9999`

---
