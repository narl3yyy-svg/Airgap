<div align="center">

<img src="desktop/assets/icon-256.png" alt="Airgap" width="112" />

# Airgap

**Private, direct, end-to-end encrypted communication: no servers, no relays, no accounts.**

Chat · Voice & video calls · Files & folders · Synced folders · Group chats

[![Latest release](https://img.shields.io/github/v/release/narl3yyy-svg/Airgap?style=flat-square&label=release&color=38BDF8)](https://github.com/narl3yyy-svg/Airgap/releases/latest)
[![Release build](https://img.shields.io/github/actions/workflow/status/narl3yyy-svg/Airgap/release.yml?style=flat-square&label=release%20build)](https://github.com/narl3yyy-svg/Airgap/actions/workflows/release.yml)
[![License: GPL v3](https://img.shields.io/badge/license-GPL--3.0-blue?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12+-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Encryption](https://img.shields.io/badge/encryption-post--quantum-8A2BE2?style=flat-square)](#security-at-a-glance)

[**Download**](#download) &nbsp;•&nbsp; [**Quick start**](#quick-start) &nbsp;•&nbsp; [**How it works**](#how-it-works) &nbsp;•&nbsp; [**Security**](#security-at-a-glance) &nbsp;•&nbsp; [**Networking guide**](docs/NETWORKING.md) &nbsp;•&nbsp; [**Release notes**](airgap/RELEASE_NOTES.md)

</div>

<br />

Airgap connects your devices **straight to each other**: on the same Wi-Fi or
VPN, across the internet, or over USB serial radios with no network at all.
Only contacts you have added and trusted can reach you. Every session is
end-to-end encrypted with **post-quantum** cryptography, and everything stored
on the device is encrypted too.

<table>
<tr>
<td width="25%" align="center"><b>🔒 Private</b><br /><sub>Only trusted contacts can connect. Nothing goes through anyone's server.</sub></td>
<td width="25%" align="center"><b>⚡ Direct</b><br /><sub>Device to device at full speed, picking the best route by itself.</sub></td>
<td width="25%" align="center"><b>🛡️ Quantum-safe</b><br /><sub>Hybrid X25519 + ML-KEM-768 and Ed25519 + ML-DSA-65 on every session.</sub></td>
<td width="25%" align="center"><b>🧩 Zero setup</b><br /><sub>No accounts, no port forwarding, no router changes.</sub></td>
</tr>
</table>

> [!NOTE]
> **Version 0.18.7.** Profile pictures (only your contacts see them), *All media*
> in each chat, pinch to zoom into a shared screen on the phone, search that
> jumps as you type. Since 0.18.6: **group calls**: add verified contacts to a call (up to
> 6 people), and whoever started it can remove someone for a while. On the
> desktop the call floats outside Airgap (drag and resize it), and clicking
> your own picture shares a screen. Calls and screen sharing work on a
> computer with no microphone or camera. **Synced folders** have their own button at the top
> of the sidebar, and the window lists your folders first. *Share folder* is
> gone: send a file or a folder in the chat, or sync a folder to work on it
> together. Screen sharing on KDE Plasma / GNOME (Wayland) no longer closes
> after you pick a screen. Also since 0.18.3: verify each other in one tap,
> folders update everyone within seconds with every change timestamped, and
> big folders go as Lode archives. See the [release notes](airgap/RELEASE_NOTES.md).

## Contents

- [Download](#download)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Features](#features)
- [Security at a glance](#security-at-a-glance)
- [Architecture](#architecture)
- [Documentation](#documentation): installation, usage, security model, development
- [Roadmap](#roadmap)

## Download

Get the latest version from **[GitHub Releases](https://github.com/narl3yyy-svg/Airgap/releases/latest)**.

| Platform | Download | Requirements |
|:--|:--|:--|
| <img src="https://img.shields.io/badge/-Windows-0078D6?style=flat-square&logo=windows&logoColor=white" alt="Windows" /> | `Airgap-0.18.7-windows-x64-setup.exe` | Windows 10/11, x64 |
| <img src="https://img.shields.io/badge/-macOS-000000?style=flat-square&logo=apple&logoColor=white" alt="macOS" /> | `Airgap-0.18.7-macos-arm64.dmg` | macOS 12+, Apple silicon (M1 and newer) |
| <img src="https://img.shields.io/badge/-Android-3DDC84?style=flat-square&logo=android&logoColor=white" alt="Android" /> | `Airgap-0.18.7.apk` | Android 8+ |
| <img src="https://img.shields.io/badge/-Linux-FCC624?style=flat-square&logo=linux&logoColor=black" alt="Linux" /> | `Airgap-0.18.7-linux-amd64.deb` | Ubuntu 22.04+ / Kubuntu / Debian 12+, x64 ([install](docs/INSTALL.md#desktop-app-linux-ubuntu--kubuntu--debian-x64)) |
| <img src="https://img.shields.io/badge/-Linux-FCC624?style=flat-square&logo=linux&logoColor=black" alt="Linux" /> | `Airgap-0.18.7-source.zip` | Python 3.12+ ([from source](docs/INSTALL.md)) |

Python and Tor are built into the Windows, macOS, Linux (.deb) and Android apps: nothing else to install.

<details>
<summary><b>First launch: unsigned app warnings</b></summary>

The apps are not code-signed yet, so the first launch shows a warning:

- **Windows:** SmartScreen → **More info → Run anyway**. When Windows Firewall
  asks, allow **Private networks**.
- **macOS:** in Terminal, `curl -fsSL https://raw.githubusercontent.com/narl3yyy-svg/Airgap/main/install-mac.sh | bash`
  (downloads, checks and installs it; no security warning). Or open the disk
  image, drag **Airgap** to *Applications*, then *System Settings → Privacy &
  Security* → **Open Anyway**.
- **Linux (.deb):** run `./install.sh`, or install with `sudo apt install ./Airgap-X.Y.Z-linux-amd64.deb`
  (see [below](docs/INSTALL.md#desktop-app-linux-ubuntu--kubuntu--debian-x64)).
- **Android:** allow installing apps from your browser or file manager. The
  APK itself is signed with the Airgap release key (see
  [checking the APK](docs/INSTALL.md#android-gradle--chaquopy)), so later versions install as updates.

</details>

## Quick start

1. **Install** Airgap on both devices (see [Download](#download)).
2. **Pair once.** Tap **Pair** on one device and scan the QR code with the
   other. A link or an NFC tap works too. Both become trusted contacts and are
   verified automatically.
3. **Talk.** Chat, call, send files and folders, sync folders, at home or anywhere.
   The devices find each other again by themselves on any network.

## How it works

```mermaid
flowchart LR
    A["📱 Your device"] <==>|"Direct, end-to-end encrypted<br/>(same Wi-Fi / VPN, or UDP through both NATs)"| B["💻 Your contact"]
    A -. "Tor: find each other and<br/>swap addresses only" .-> T(("🧅 Tor"))
    T -.-> B
```

1. **Same Wi-Fi or VPN:** the devices connect directly.
2. **Different networks** (mobile data ↔ home, two carriers, two homes):
   - The devices meet over **Tor**, used only as a doorbell. Each device has a
     private onion address that only its contacts know.
   - Inside the encrypted session they swap their current addresses.
   - Then they punch a **direct UDP connection** through both NATs, over IPv4
     and IPv6, the way video calls do. This usually takes a few seconds.
3. **No network at all:** USB **serial radio** modems (SiK, LoRa, ESP32).

Messages, files and calls **never** go over Tor. While a contact shows
**CONNECTING**, anything you send waits, then goes out over the direct
connection. No port is ever forwarded or opened on your router, and strangers
on the internet are turned away before anything is read.

➡️ Every setting, common setups and troubleshooting: **[docs/NETWORKING.md](docs/NETWORKING.md)**

## Features

| | |
|:--|:--|
| 🔒 **Post-quantum E2EE** | X25519 + ML-KEM-768 key exchange, Ed25519 + ML-DSA-65 signatures, AES-256-GCM with replay protection, forward secrecy on every session |
| 🛰️ **Direct across networks** | Encrypted UDP hole punching through both NATs (IPv4 and IPv6). Reliable and ordered for chat and files, with separate datagrams for call media. Follows a phone to a new network |
| 📹 **Smooth calls on Wi-Fi** | On the same Wi-Fi or a VPN, call video goes over its own encrypted UDP lane instead of the TCP session, so a lost packet never freezes the picture ([benchmark](docs/VIDEO_BENCHMARK.md)) |
| 🧅 **Tor as the doorbell** | Find trusted contacts on any network without a server; built into the Android and desktop apps |
| 📡 **Serial radios** | Chat, files and voice with no network: private contact beacons and a reliable link built for lossy half-duplex radios |
| 📞 **Calls & screen sharing** | Voice, video and screen sharing over WebRTC inside the encrypted session, with no third-party servers; voice even works over a serial radio |
| 📁 **Files, folders & sync** | Fast, resumable streaming (zstd, verified SHA-256), folders (big ones as Lode archives), and two-way synced folders with conflict copies, a 30-day trash and a log of who changed what |
| 🔎 **Search in chats** | Find any word in a conversation, highlighted, with a match count; on the device only |
| 👥 **Group chats** | Up to 32 members, end-to-end encrypted, each message signed by its author; files and folders too |
| ✅ **Verified contacts** | 60-digit safety numbers; automatic when you pair in person (QR, link or NFC tap). Only verified contacts can call you or send files |
| 🕶️ **Private by default** | Contact requests instead of an open inbox; discovery only by hand, on your own networks; quiet until a message goes out or comes in; app lock and private notifications |
| 💾 **Encrypted at rest** | Keys, contacts, chats, groups and settings sealed (Android Keystore / Windows DPAPI); encrypted backup and restore |
| 🖥️ **Cross-platform** | Windows and macOS tray apps, Android, and Linux, macOS or Windows from source |

<details>
<summary><b>All features</b></summary>

| Feature | Description |
|---------|-------------|
| **Dual transports** | TCP/IP networking + USB serial (pyserial on a PC, the USB host API on Android) |
| **Serial radios** | Only contacts connect (private beacons, nobody is discovered). Chat and call audio go ahead of file data. With serial on in Settings, contacts are reached over the serial device only; with it off, over Wi-Fi first and the internet second |
| **Fast file transfer** | Windowed streaming (1 MiB chunks direct, 256 KiB over UDP, 2–24 KiB over a serial radio, sized by its measured speed), zstd, verified while streaming. Shows speed and time left on every path. Survives dropped connections and app restarts. Several files at once, optional photo shrinking |
| **Drag, drop and paste** | Drop files anywhere in a chat (or onto a contact), or paste an image with Ctrl+V / ⌘V |
| **Local web UI** | **HTTPS-only** on localhost (default port **9876**), protected by a private access token |
| **Pairing** | QR code, shareable link, or **NFC tap** (Android): one scan pairs both sides |
| **Offline delivery** | Messages queue while a contact is offline and are delivered on reconnect, with ✓/✓✓ receipts |
| **Works over WireGuard** | Find by IP over the VPN, automatic address updates |
| **Signed LAN discovery** | Only when you press **Announce**. Announces are Ed25519-signed and never sent on mobile data or across the internet |
| **Chat history** | Stored locally and encrypted, pruned by your retention setting; message and chat actions like in Signal |
| **Albums** | Photos and videos sent together show as one grid |
| **Tap to download** | Files above a size you choose wait for a tap |
| **Ping / RTT** | Latency in ms, the same figure on both devices; serial link quality % |
| **System stats** | CPU usage and temperature in the status bar |
| **Desktop apps** | Run in the system tray / menu bar so messages and calls keep coming in; optional start at login |

</details>

## Security at a glance

| | |
|:--|:--|
| **Who can reach you** | Only contacts you have trusted. Anyone else becomes a contact request, at most |
| **What crosses the network** | Only sealed, authenticated packets. Even the local UI is HTTPS with a private token |
| **What servers see** | Nothing you send. Tor relays carry only the sealed setup messages; a STUN server sees your IP address (turn off *Direct internet connections* to avoid it) |
| **Your router** | Never asked to open anything: no port forwarding, no UPnP |
| **On the device** | Identity, contacts, chats and settings are encrypted at rest |
| **Audits** | [SECURITY.md](SECURITY.md) (threat model, reporting) · [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md) (latest penetration test) |

---

## Architecture

Airgap uses a modular package layout inspired by [chatx5](https://github.com/narl3yyy-svg/chatx5):

```
airgap/
  app.py                    # CLI entry point (web, send, identity, url)
  core/
    identity.py             # Per-transport identities (Ed25519 + ML-DSA-65)
    trusted.py              # Contacts: pinned keys, verification, pair secrets
    verify.py               # Safety numbers
    backup.py               # Encrypted backup / restore
    settings.py             # Settings (encrypted at rest)
    discovery.py            # UDP/TCP peer discovery registry
    node.py                 # Top-level node (messaging + call ringing)
    protocol/
      framing.py            # Length + CRC32 frames
      messages.py           # Binary message types
      crypto.py             # Hybrid handshake, session keys, AES-GCM, replay window
      pq.py                 # ML-KEM-768 / ML-DSA-65 (cryptography, native/airgap_pq on Android, or pure Python)
      signed.py             # Signed payload helpers
    messaging/              # Mixin-composed backend
      backend.py            # Orchestrator
      links.py              # Peer link map
      connect.py            # Handshake + session keys
      announce.py, ping.py  # Discovery broadcasts, RTT / dead-link detection
      pairing.py            # Contact cards (QR / link / NFC), pairing, verification
      store.py              # On-disk chat history
      transfer.py           # Windowed, resumable file transfer
      sync.py               # Two-way folder sync, who-changed-what log
      groups.py             # Group chats
      paths.py, punch.py    # Tor → direct path switching, hole punching (UDP, IPv6)
      tor.py                # Onion service, Tor dialing (the doorbell)
      turn.py               # On-phone call media forwarder (media through the session)
      media_lane.py         # UDP lane for call media next to a LAN/VPN (TCP) session
  transports/
    tcp.py                  # TCP listener + UDP discovery
    serial.py               # USB serial (pyserial)
  web/                      # Local UI (aiohttp + WebSocket, access token); static/js/ ES modules, calls.js
  routes/                   # REST + WS routes
  utils/                    # Vault (encryption at rest), files, network, platform helpers
android/                    # Gradle + Chaquopy Android app (see android/README.md)
desktop/                    # Windows / macOS desktop app (Electron tray app; see desktop/README.md)
tests/                      # pytest suite
scripts/                    # check.sh, build-android.sh, build_desktop.sh, simulate*.py, tor_testnet.sh, pentest/
```

## Documentation

| | |
|---|---|
| [Installation](docs/INSTALL.md) | Desktop apps, Linux `.deb` and `./install.sh`, from source, Android, first-run settings |
| [Using Airgap](docs/USAGE.md) | Pairing, contacts, calls, groups, files, synced folders, serial radio, CLI and REST API |
| [Security model](docs/SECURITY_MODEL.md) | Identity, encryption, what is and isn't encrypted, web UI hardening |
| [Security audit](docs/SECURITY_AUDIT.md) | Threat model, penetration test results, what deserves an outside review |
| [Code signing](docs/CODE_SIGNING.md) | Signed releases and how to check them |
| [Networking](docs/NETWORKING.md) | Direct connections, NAT, VPNs, routers |
| [Development](docs/DEVELOPMENT.md) | Building, testing, releasing, performance notes |
| [History](docs/HISTORY.md) | What earlier versions brought |

## Changelog

See [airgap/RELEASE_NOTES.md](airgap/RELEASE_NOTES.md) (0.18) and [docs/RELEASE_NOTES_0.1-0.17.md](docs/RELEASE_NOTES_0.1-0.17.md) (older). The version badge in the app shows the current notes.

## Roadmap

**Done (v0.18)**

- [x] New name and icon: Airgap (0.18.0)
- [x] Shared folders: several people per folder, and a log of who changed what, and when (0.18.0)
- [x] Only verified contacts can call or send files; quiet by default (no STUN until a contact needs it) (0.18.0)
- [x] `./install.sh` for Linux; releases built and published by GitHub Actions, Android APK included (0.18.0–0.18.1)
- [x] Screen sharing in calls; files, folders and shared folders in group chats (0.18.1)
- [x] Shared folders sync folders too, empty ones included; Manage from *My shares* (0.18.2)
- [x] Verify each other in one tap; Synced folders window, updates within seconds, every change timestamped; New folder in the folder picker; Lode archives for big folders (0.18.3)
- [x] Synced folders button at the top; *Share folder* removed (send or sync instead); screen sharing on Wayland (0.18.4)
- [x] Calls and screen sharing without a microphone or camera (0.18.5)
- [x] Group calls (add people, remove for a while), floating call window on the desktop, click your picture to share a screen (0.18.6)
- [x] Profile pictures for contacts only, All media per chat, pinch to zoom shared screens, Mac screen-recording permission, minimize to tray (0.18.7)
- [x] Constant-time post-quantum crypto on Android: native ML-DSA / ML-KEM (0.18.8)
- [x] Smoother video calls (UDP lane on Wi-Fi/VPN, 720p VP9), check for updates, Android self-update (0.19.0)
- [x] Desktop app updates itself (signed, checked twice); tray icon number clears when you open Airgap (0.19.4)
- [x] Contacts on the same Wi-Fi reconnect in under a second, even at a new address; serial radio connects ~35% faster, reconnects ~2x faster (0.19.5)
- [x] Calls planned for the serial line's measured speed: voice fits a 2 KB/s radio (half the bytes per packet, 0.4–0.55 s delay), video only from 30 KB/s; the serial setting alone decides between serial and the network, no automatic switching (0.19.7)
- [x] Calls connect on serial radios that send one way at a time (connection checks thinned and kept apart); file pieces share turns on a lossy radio; a ping figure that stays current; an address on the same network is retried after 20 s; the chat header shows the ping alone (0.19.8)
- [x] Serial on both devices → the radio, off on one → Wi-Fi/mobile data (each tells the other); Settings no longer undoes unsaved changes; Save all as one .lode/.zip; no flicker while sending photos; radio code rewritten around one rule (0.20.0)
- [x] Voice over a lossy radio: loss reports riding along, a spare copy of the previous packet from 8 % loss; a damaged packet or a lost answer no longer stalls the link; Settings → Serial redesigned with live status per contact (0.20.1)
- [x] In-app updates on Linux install again (the app restarts itself as an ordinary process, so the password prompt can open) (0.20.3)
- [x] Smooth screen sharing up to 120 fps; bitrate and frame rate follow the connection (up to 30 Mbit/s on the same Wi-Fi, 8 over the internet) (0.20.4)
- [x] Incoming calls ring on a computer (chime, window up, notification); a CPU-limited screen share moves to VP8; screen-share figures in the log (0.20.5)
- [x] A native Wayland window on KDE/GNOME: shared screens at the screen's full frame rate (57 instead of 33 fps on 60 Hz) (0.20.6)

**Next**

- [ ] Groups that keep working without their owner ([design](docs/design/GROUPS_WITHOUT_OWNER.md))
- [ ] One identity on a phone and a laptop ([design](docs/design/MULTI_DEVICE.md))
- [ ] An opt-in mailbox on your own always-on device ([design](docs/design/OWN_MAILBOX.md))
- [ ] Code-signed Windows and notarized macOS apps ([how](docs/CODE_SIGNING.md))
- [ ] Voice/video calls in group chats
- [ ] Wi-Fi Direct / Bluetooth transport for phone-to-phone without a router
- [ ] Per-contact "always use Tor" (hide who talks to whom even when a direct path exists)
- [ ] Faster direct UDP: native packet processing (batching, GSO) for >30 MB/s per phone
- [ ] Reconnect directly after both apps restart without waiting for Tor (remember the last UDP addresses)
- [ ] Bandwidth limiting and QoS per transfer

Earlier versions: [docs/HISTORY.md](docs/HISTORY.md).

---

## License

GPL v3 — see [LICENSE](LICENSE). Bundled third-party components: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Acknowledgments

Airgap continues the [SRLTCP](https://github.com/narl3yyy-svg/SRLTCP) project. Architecture patterns adapted from [chatx5](https://github.com/narl3yyy-svg/chatx5). Identity hashing inspired by [Reticulum](https://reticulum.network/).