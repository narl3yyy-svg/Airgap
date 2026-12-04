> Part of the [Airgap](../README.md) documentation.

# History

What each version up to 0.17 brought, from the roadmap. The current version is in the [README](../README.md#roadmap); every change is in the [release notes](../airgap/RELEASE_NOTES.md) and the [archive of older notes](RELEASE_NOTES_0.1-0.17.md).

**Done (v0.17)**

- [x] Phone on mobile data ↔ computer at home: direct in seconds, whatever Tor's delay (0.17.1)
- [x] Simpler network settings: always the exact ports, no port forwarding or router port mapping at all (0.17.1)
- [x] Android APKs signed with one release key: updates install over the installed app (0.17.2)
- [x] Settings next to the clock on every device (0.17.2)

**Done (v0.14–0.16)**

- [x] Desktop apps: Windows 11 x64 installer and macOS Apple-silicon app, system tray / menu bar, Python and Tor built in (0.16.0)
- [x] Nothing automatic or scan-like on the network: manual discovery, no random-port probing, router port mapping off by default, quiet networks for work and school (0.15.0)
- [x] Security hardening: strangers refused before the handshake, small frames until authenticated, safer file names and folder sync (0.15.0)
- [x] `run.bat` / `run.sh` offer to download Tor (Windows, macOS Apple silicon, Linux); built-in Tor on Android binds reliably (0.14.9–0.15.1)
- [x] Video calls show the whole picture, with a Fit / Fill switch (0.15.1)

**Done (v0.11–0.13)**

- [x] Direct UDP between networks (QUIC-style reliable, encrypted transport in pure Python; STUN + hole punching; BBR; Tor only as the meeting point)
- [x] No relays and no servers at all (0.13.0); group chats over direct links
- [x] USB serial adapters on Android (USB host API), Automatic adapter choice
- [x] Serial radios: reliable link for lossy half-duplex radios, private contact beacons (nobody discovered over the air), radio before the internet (until 0.19.7: the serial setting decides)
- [x] Voice calls over a serial radio (low-bitrate Opus as unacknowledged radio datagrams); file speed and time left on every path

**Done (v0.10.0)**

- [x] Folder sync with a contact: two-way, incremental, conflict copies, 30-day trash for deletes

**Done (v0.9.0)**

- [x] Quantum-safe sessions: X25519 + ML-KEM-768 key exchange, Ed25519 + ML-DSA-65 signatures
- [x] Direct IPv6 connections set up from a Tor session (no relay or server)
- [x] Verified contacts: safety numbers, automatic when pairing in person
- [x] Encryption at rest (Android Keystore), encrypted backup / restore
- [x] Disappearing messages, app lock, private lock-screen notifications
- [x] Transfers survive restarts; several files at once; optional photo shrinking

**Done (v0.8.0–0.8.3)**

- [x] Transfer engine v2 (windowed, verified while streaming, cancel both ways)
- [x] Calls ring like phone calls (default ringtone, lock screen); ✓✓ for delivered files

**Done (v0.6.0–0.7.0)**

- [x] Direct connections across networks without port forwarding (hole punching)
- [x] Reach contacts over Tor: no server, no port forwarding (built into the Android app)
- [x] Calls through the encrypted session on every path (on-phone media forwarder)

**Done (v0.1.50–0.1.57)**

- [x] Headless hub server (E2EE tunneling, no port-forward for clients)
- [x] Android Gradle + Chaquopy rebuild (local `./gradlew` builds)
- [x] Android mobile UI (slide-out sidebar, full-screen settings) (v0.1.51)
- [x] Downloads folder defaults for incoming/shared files on Android
- [x] Local APK releases (no GitHub Actions CI)
- [x] Android file attach via WebView file picker (v0.1.52)
- [x] Settings folder delete on Android (v0.1.52)
- [x] Android chat layout above status bar (v0.1.51; padding tuned v0.1.53)
- [x] Android status bar shows temperature only (CPU hidden) (v0.1.52)
- [x] APK named `Airgap-X.Y.Z.apk` (no `-debug` suffix) (v0.1.53)
- [x] No connection-refused flash when swiping app closed (v0.1.53)
- [x] Android background notifications + session restore (v0.1.54)
- [x] Hub LAN address for same-network clients (v0.1.55)
- [x] Android stack navigation — sidebar home, chat overlay, back gesture (v0.1.56)
- [x] Signed LAN announces — Ed25519 signatures on UDP discovery; reject unsigned/spoofed peers (v0.1.57)
- [x] Noise XX handshake option (v0.1.57; removed again in 0.6.1)

**Done (v0.5.0)**

- [x] Handshake v4 (signature names the recipient), penetration test with automated harnesses (`scripts/pentest/`)

**Done (v0.4.1)**

- [x] Swipe the background notification away to stop Airgap completely

**Done (v0.4.0)**

- [x] Group chats (signed messages, the creator's phone passes messages on to members who aren't contacts)
- [x] Call audio/video on Android, phone-style audio routing, speaker button
- [x] Security and reliability fixes from a full review (network flood, hub replay, transfer resume)

**Done (v0.3.1)**

- [x] Calls connect everywhere chat works (media through the encrypted session)
- [x] Two-way pairing prompt, Save-as for downloads, Android back gesture

**Done (v0.3.0)**

- [x] Discovery over WireGuard/VPN (unicast sweep — removed in 0.15 —, announce replies, Find by IP)
- [x] Edit contact; automatic contact address updates; dead-link detection
- [x] NFC pairing works by just holding phones together
- [x] Background operation on Android with notifications

**Done (v0.2.0)**

- [x] Pairing by QR code / link / NFC tap, contact requests
- [x] Voice & video calls (WebRTC, E2EE signalling)
- [x] Offline message queue with delivery receipts; chat history on disk
- [x] Authenticated handshake (hash ↔ key binding), replay protection, Noise key fix
- [x] Access token for the local web UI/API; Android certificate pinning
