# Security Policy

## Supported Versions

| Version | Supported |
| ------- | --------- |
| 0.3.x | :white_check_mark: |
| 0.2.x | :white_check_mark: (upgrade recommended) |
| < 0.2.0 | :x: (impersonation and Noise-mode key derivation flaws; upgrade) |

Security fixes are released on `main` and tagged as `v*`. Use the latest release when possible.

## Reporting a Vulnerability

If you discover a security issue in Airgap, please report it responsibly.

1. **Do not** open a public GitHub issue for undisclosed vulnerabilities.
2. Open a **private security advisory** on GitHub (preferred) or contact the maintainer with:
   - A clear description of the issue
   - Steps to reproduce
   - Impact assessment (confidentiality, integrity, availability)
   - Suggested fix if you have one
3. Allow up to **72 hours** for an initial response.

We will acknowledge valid reports, work on a fix, and coordinate disclosure once a patched release is available.

## Security Model

Airgap is designed for **peer-to-peer, end-to-end encrypted** communication over TCP and UDP (LAN, VPN, directly across the internet) and USB serial, with **no relays and no servers** carrying anything; Tor is used only to find contacts on other networks.

### What is protected

- **Peer authentication** — every handshake proves possession of the Ed25519 key whose SHA-256 prefix is the peer's hash ID **and** of the contact's ML-DSA-65 (post-quantum) key, pinned at the first handshake; pinned keys must match. Handshake signatures (v6) cover the ephemeral keys, the ML-KEM key/ciphertext, a timestamp, the sender **and the intended recipient**, and are checked against a replay cache — a handshake can't be replayed to another node.
- **Quantum-safe key exchange** — each session combines X25519 with ML-KEM-768 (FIPS 203); the session key needs both secrets, so recorded traffic stays safe even against a future quantum computer, and a flaw in either algorithm alone isn't enough.
- **Message and file payloads** are encrypted with AES-256-GCM under fresh per-session keys (forward secret).
- **Session keys** are derived via HKDF-SHA256 from both shared secrets, salted with both ephemeral keys and the ML-KEM transcript, with direction-specific labels.
- **Replay / reordering** — 64-bit counter nonces with a sliding replay window; the message type and flags are authenticated as AAD. Unencrypted application messages are dropped.
- **Trust gate** — only trusted contacts' messages, files and sync invitations are processed; others become contact requests.
- **Calls** — WebRTC DTLS-SRTP; SDP (with DTLS fingerprints) is exchanged inside the authenticated session, and the media packets are carried inside the session too (a per-device media forwarder bound to the device itself, with per-call credentials, accepting traffic only for the contact being called). No outside STUN/TURN servers.
- **Address updates** — a contact's stored address is only changed by a fresh (≤ 5 min old) announce signed by that contact's key and newer than any announce seen from it; replayed announces are ignored.
- **App updates** — the apps install an update only if `SHA256SUMS` carries the Airgap release key's signature and the downloaded file matches it; the desktop app checks both again itself just before it runs the installer. Automatic update checks (to GitHub Releases) can be turned off in Settings → General.
- **Group chats** — no group key or server: every group message is signed by its author (Ed25519) and sent over the pairwise sessions; the creator's phone passes messages on to members who aren't each other's contacts but cannot alter or forge them. Member lists are versioned and only accepted from the creator; invites only from trusted contacts; group traffic only from current members. The creator (and every member) sees all group messages and the member list, including members' public keys and names.
- **Pairing codes** — signed contact cards; a one-time token (15 min) lets the scanner be trusted back automatically.
- **Contacts** live in `trusted.json` (encrypted at rest, owner-only, written atomically).
- **Data at rest** — identity keys, contacts, chats, groups, settings, synced folders and transfer state are sealed with AES-256-GCM under a random data key (file name bound as associated data). Android: the data key is wrapped by a non-exportable Android Keystore key. Windows: DPAPI (your Windows account). Linux/macOS: an owner-only key file in the data folder (use full-disk encryption). If the data key can't be loaded, or your identity or contacts can't be decrypted, the app stops with an error instead of starting empty (it never creates a new identity over the old one); another damaged file (say, chat history) is moved aside, never overwritten.
- **Backups** — *Settings → Privacy → Backup*: one file sealed with your password (scrypt N=2¹⁶, r=8 → AES-256-GCM, header authenticated). It holds your identity, contacts, chats, groups and settings; keep it and its password safe, since together they let someone use your identity. Restoring stops the app, replaces those files and restarts.
- **Folder sync** — a sync exists only between you and one contact, set up by an invitation you accept; sync messages from anyone else are ignored. (A folder shared with several people is one sync per contact on the owner's device, which passes changes on.) Each version says who made it and when, for the *Recent changes* log: a member's device can only report its own changes (the owner's device overwrites the author with the contact it came from, and clamps times to the present), and only the owner's device can pass on someone else's; names from other devices are shown as plain text. Every path a contact sends is checked (no `..`, absolute paths, drive letters or the internal `.airgap-sync` folder), a file is only sent if it's in our index with exactly the requested hash, an incoming file is only accepted if we asked for that exact version, and it's verified by SHA-256 before it replaces anything. Deletes from the contact move files to a 30-day trash instead of erasing them.
- **Verified contacts only** — always on: calls, files and folder sync are refused from a contact whose safety number you haven't verified (chat still works), and they're told why.
- **Direct UDP connections** — keys and connection ids come from a punch exchange inside the authenticated E2EE session (a random 32-byte share from each side, HKDF-SHA256 with both identities into one AES-256-GCM key per direction). Every packet is encrypted and authenticated with its header (connection id, packet number) as AAD; packet numbers are the nonce and never repeat; replays and packets older than the window are dropped before decryption. Packets that don't decrypt get no answer at all, so the UDP port can't be used to inject data, close a connection, probe for the app or amplify traffic; the phone only sends probes to public addresses a contact gave it (no LAN, loopback or carrier-internal ranges). Your onion address goes to contacts inside the session, or wherever you paste it after copying it (for a contact you add by hand); it reveals when the device is online, never its IP address, and a session through it is refused for anyone who isn't a contact. A Tor address typed in for a contact is checked (v3 checksum) and still needs the contact's signed handshake, so a wrong one can't impersonate anyone. *New Tor address* publishes a fresh onion service, tells connected contacts, then removes the old one. There is no port scanning: probes go only to the addresses a contact gave, a few at a time (the 0.13.9–0.14.9 "birthday punch", which probed thousands of random ports, was removed in 0.15). The signed handshake still runs inside before the connection replaces a session, and call-media datagrams are accepted only on a connection that carries a contact's established session. A contact (who has the keys) can at most end its own connection: frames are bounds-checked, flow control caps what it can make us buffer, and acknowledgements for packets we never sent are ignored.
- **Handshake order** — a handshake's Ed25519 signature (addressed to us) and freshness are checked before any post-quantum work is done or any decision about existing sessions is taken; each connection may open at most 12 handshakes a minute, and a connection carries one handshake at a time. Installing the same session keys again never restarts the nonce counter.
- **Keep-alives** — pings and their answers travel inside the encrypted session (with a random nonce the answer must repeat), so nobody can fake that a connection is alive or what its latency is. Liveness decisions on the radio use only authenticated traffic.
- **Call audio on a serial radio (0.19.7)** — between two devices on 0.19.7 or later, a voice packet on the radio is sealed in a short form: the same AES-256-GCM session key and the same never-repeating counter as every other message, but only the counter's low 16 bits are sent (the receiver knows the rest from what came before) and the tag is cut to 8 bytes: 10 bytes around a packet instead of 38, which a 2 KB/s radio needs to carry a voice at all. Replays and stale packets are refused as everywhere else. An 8-byte tag means a forged packet passes this layer once in 2^64 tries; what's inside is the browsers' own DTLS-SRTP media, encrypted and authenticated a second time end to end, so a forgery would still be dropped by the browser. The short form is used for call media only, never for messages, files or call setup. The fixed part of a voice packet's header (stream id, payload type, relay ports) is sent a few times a second and rebuilt in between; the rebuilt header is covered by the browser's SRTP check. Call setup messages are compressed (zlib, capped at 256 KiB when unpacked) only for a contact that has said, inside the encrypted session, that it reads them.
- **Serial on both sides (0.20.0)** — each device tells each contact, inside the encrypted session (a `ROUTE` message), whether its *Settings → Serial* is on. When both are on, the contact is reached over the serial device and nothing else: neither dials it over Wi-Fi, the internet or Tor, names it in network beacons, or lets a network session replace a working radio session. When either is off, the network is used as usual. The setting is a routing hint between two authenticated contacts, nothing more: a contact can only choose the path to itself, never grant anything. A network session is no longer refused merely because serial is on (a contact whose serial is off must be able to reach you); it moves to the radio once both sides have said they're on. A contact that has never connected has no key the radio could recognise it by: pairing and that first connection use the network.
- **Radio link layer** — acknowledgements must match the message's part count, and a packet counts as a resend of a delivered message only if its content matches, so forged packets with a visible message number can't make real messages count as delivered. The speed the receiver reports in each acknowledgement only sets how fast the sender paces; a forged one can at worst slow a transfer or make the sender overrun its radio, which jamming does anyway. (The radio link itself is not authenticated: anyone in range can still jam it.)
- **Who may connect** — TCP 7825 accepts connections only from private (LAN/VPN), carrier-NAT (100.64.0.0/10), loopback and link-local addresses and from contacts' known addresses (an IPv6 contact's /64); anything else is closed before a byte is read.
- **Unauthenticated connections** — until a connection's signed handshake is verified it may send frames of at most 64 KiB (a bigger one closes it), each address may hold 4 such connections and all of them together 64, the handshake must finish within 15 s, strangers get at most 20 handshakes a minute between them (on top of 12 per connection), and a session with someone who isn't a contact is closed after 5 minutes. Frame parsing is linear in the input, so junk traffic can't stall the node or fill its memory.
- **What the app sends by itself** — only to your contacts, Tor and STUN, and STUN only while connecting to a contact (never at start or on a network change). Nothing is announced or scanned automatically: discovery runs only when you press *Announce* or *Find by IP*, and you answer others' announces only for 10 minutes after that. A contact that can't be reached for 2 minutes isn't dialed again until you open their chat, send them something, your network changes or the app restarts (they can still reach you). Router port mapping (UPnP / NAT-PMP) was removed in 0.17.1.
- **Discovery stays on your networks** — when you press Announce, announces go only to the Wi-Fi/LAN you're on and your VPN (never broadcast on mobile data); announces, *Find by IP* and contact requests from any other network (a mobile carrier, the internet, IPv6 outside your LAN prefix) are ignored, so nobody outside your own networks can find this device or ask to be added. Contacts you already have reach you from anywhere (inside encrypted sessions); new people elsewhere use a pairing code or link.
- **LAN UDP announces** (port 7826) are signed with the sender's Ed25519 identity key. Receiving peers verify the signature and `hash_id` ↔ `public_key` binding before displaying or trusting a discovered peer. Unsigned or invalid announces are dropped.
- **One handshake protocol** — the identity handshake above. The experimental Noise XX option was removed in 0.6.1 (a device set to it couldn't connect to devices using the default); a saved `noise_xx` setting is ignored.
- **Web UI** is served over **HTTPS on localhost only** (self-signed cert generated locally) and every request needs the per-install access token (`~/.airgap/web_token`, mode 600) — so other apps/users on the device cannot use the API. Requests that change something from a browser must come from exactly this page (https, localhost, this port; a page on another local port is refused), the token never appears in the access log, and received files are served with a sandboxing CSP (an SVG or HTML file can't run script).
- **Deleting received files** (long-press → Delete, *Delete chat* with its option) only ever removes a file the app itself finished receiving and placed, never a name a cancelled or failed transfer would have used; deletes are limited to the chat they're made in, and a disappearing message removes only itself (ids of received messages are chosen by their sender, so removal never goes by id alone).
- **Received file names** — folders, device names (`CON`, `COM1`…), trailing dots and spaces, control characters and right-to-left/invisible characters (which can make `photo‮gpj.exe` look like `photoexe.jpg`) are removed from names before a file is saved.
- **Folder sync paths** — a synced file is never written, trashed or copied through a symbolic link or junction inside the folder, and a folder can be synced with only one contact (not inside or around another sync).
- **Android** — the call notification's *Answer* and full-screen intents carry a secret only this app process knows, so another app can't open the call screen or answer a call; text you copy from a chat is marked sensitive (Android 13+: hidden from the clipboard preview).
- **Desktop app** — runs its own bundled Python (`-I`: no outside packages or `PYTHON*` variables) and Tor (no pluggable transports), checked at build time against pinned (Python) and published (Tor) SHA-256s, and never writes into its own folder. Electron's files are kept apart from Airgap's data folder; the log file never contains the access token.
- **Tor program (PC)** — Tor is only looked for in your user folders, Program Files, the Airgap folder and PATH (not in folders any user can write to, like `C:\` or `C:\Tor`), and a downloaded Tor Expert Bundle is checked against the Tor Project's SHA-256.
- Path traversal is blocked on file APIs; the web UI token is compared in constant time.

### What is not protected

| Data | Visibility |
|------|------------|
| LAN UDP discovery (7826) | Plaintext names, IPs, ports on the local network — **signed** (Ed25519) since v0.1.57; spoofing without the private key is rejected |
| Direct internet connections | Your contacts learn your public IP address (shared inside the encrypted session, only with trusted contacts, only while the setting is on), and the STUN server (Google/Cloudflare by default, or yours) learns that your IP uses it — nothing about contacts or content. Network observers see a direct UDP connection between two addresses. Turn it off to connect only on the same Wi-Fi/VPN |
| Direct internet traffic | Observers see connection endpoints, timing, and volume — not decrypted payloads |
| Local disk | Encrypted at rest (see above). Not encrypted: received files in your incoming folder (other apps must open them), the Tor onion key (Tor reads it), the localhost certificate and web token, logs |
| Android WebView | Pins the app's own localhost certificate (SHA-256); user-installed CAs are not trusted for it; the JavaScript bridge only answers the app's own page |
| Desktop app (Windows / macOS) | Trusts only the localhost certificate whose SHA-256 the Airgap process reported, on 127.0.0.1; the page runs sandboxed without Node.js, can't navigate elsewhere, and only it gets camera, microphone and notifications. Not code-signed (Windows) / not notarized (macOS): get it from the project's Releases page |
| NFC pairing | Contact cards (public data) are exchanged in the clear over a few centimetres |
| VPN discovery | VPNs carry no broadcast: use *Find by IP* with the other device's VPN address. Your signed announce (name, hash ID, public key, addresses) goes only to that address, and for 10 minutes you answer announces from your own networks. (Before 0.15 an announce was sent to every address in the VPN subnet; removed as scan-like.) |

### Connection modes

| Mode | When it's used | Port-forward? |
|------|----------------|---------------|
| **LAN / VPN direct** | Whenever it works (always tried first) | No |
| **Direct across networks (hole punching)** | Two networks whose NATs allow it (most home routers and many carriers), with *Try direct internet connections* on: UDP (encrypted per packet) or TCP; addresses exchanged only inside the E2EE session (over Tor), so contacts (never strangers) learn your public IP; connection authenticated by the signed handshake | No (sends out only) |
| **Tor onion service (doorbell)** | Only to find a contact on another network and set up the direct connection: handshake, keep-alives, address swap and hole punching; messages, files, calls, groups, shares and sync are refused over it (they wait for a direct path). Between mutually trusted contacts only (onion address shared inside the E2EE session; Tor connections from non-contacts refused) | No |
| **Direct WAN** | Advanced: you forward TCP 7825 | Yes, on the reachable peer |

### Verified contacts

Each contact has a **safety number**: 60 digits computed from both phones' identity keys (Ed25519 and the post-quantum ML-DSA-65 key), the same on both phones. If the numbers match, nobody swapped keys between you, not even when you first connected over Tor or a network someone else controls.

- **Automatic when you pair in person.** A pairing QR code (or NFC card) carries a fingerprint of both keys. The phone that scans it marks the contact verified, and the first session must then present exactly that post-quantum key or it is refused. The phone that *showed* the code marks the scanner verified too, because only someone who saw its screen (or touched it, for NFC) had the one-time secret; if you pressed *Copy link* or *Share…* for that code, it doesn't, since the link could have gone anywhere.
- **Otherwise:** tap the shield next to the contact's name. Scan the code on their phone (they open *Verify* in their chat with you), or compare the numbers in person or on a call and tap *The numbers match*. A code meant for another contact, or one that doesn't match, is refused with a warning.
- A verification stays valid only while both sides' keys stay the same. Keys can't change silently: a different post-quantum key from a known contact is refused outright.
- **Telling each other.** Inside the encrypted session each phone tells the contact whether it has verified them (and again when that changes). This is only a hint for the app: it never marks anyone verified. The other phone uses it to ask its user to compare the numbers too, and to warn before sending a file that would be refused. A contact who lies about it gains nothing: the receiving phone still checks its own verification.

### Threat assumptions

- Peers on the same LAN, and anyone in range of a serial radio, may observe traffic patterns (when and how much is sent), never the content: everything on the radio is sealed with the session keys, including call audio.
- A contact is only as trustworthy as the way you added them. Pairing **in person** (scanning their QR code, or an NFC tap) verifies their keys at once; for anyone added another way (pasted link, *Discovered*), compare the **safety number** (see *Verified contacts* below) before relying on the contact.
- LAN announce signatures authenticate discovery metadata but do **not** encrypt it — anyone on the LAN can still observe that you exist and read names/endpoints.
- On a serial radio, beacons identify nobody: their tags only the named contact can compute (HMAC with a static X25519 key derived from both identity keys), padded with random filler. Someone in radio range can tell that *a* device is transmitting, not who. **But the handshake that follows when two contacts connect is not hidden:** like any first connection, it carries both names, hash IDs and public keys in the clear, so someone listening at that moment learns who is talking (never what). Only contacts may open a session on the radio; a handshake from anyone else is ignored and never replaces a contact's session. The beacon key is classical (not post-quantum); it only hides presence, while sessions use the quantum-safe handshake. Next to a contact's tag a beacon may carry a second one saying "I have your post-quantum key", so that contact can leave it out of its handshake; it is computed the same way and tells nobody else anything. The compact (binary) handshake carries exactly the same signed values as the JSON one.
- On a Wi-Fi/LAN, while a contact isn't connected, Airgap broadcasts the same kind of private beacon (UDP to the discovery port, with the TCP port it listens on inside the authenticated part). Others on the network can tell that an Airgap device is there, not who, and beacons can't be linked to each other. A contact that recognises its tag dials the address the beacon came from with the normal signed handshake, so a beacon copied and re-sent from elsewhere gets nowhere. Beacons stop once every contact is connected directly, never go out on mobile data, and can be turned off in Settings → Network.
- The direct-connection UDP port (7828) drops every packet that isn't authenticated with keys from a contact it's connecting to. Airgap never asks a router to open a port.
- Blocked peers are rejected at the application layer but may still appear in discovery until the entry expires.

## Hardening Guidelines for Operators

### All platforms

- Verify your contacts: the shield next to a contact's name is filled once you did.
- Keep Airgap updated; crypto and handshake behavior may change between minor versions.
- Run the web UI on localhost; **do not** expose port **9876** to the internet.
- File chunks use the same session keys as chat — larger TCP chunks do not reduce encryption strength.

### Direct WAN (advanced)

- Forward only **TCP 7825** on the machine that receives inbound connections.
- Verify peer hash IDs before trusting manual WAN endpoints.

### Android

- Build APKs locally from a trusted source checkout; verify `scripts/sync-android-python.sh` ran before Gradle build.
- During a call only, the Android app runs its background service as a microphone (and, for video, camera) foreground service so a call keeps working when you switch apps; Android shows it as the *Call in progress* notification and the green/orange in-use dots, and it goes back to a plain background service when the call ends. Grant **USB permissions** only to the serial adapters you use: Android asks once per adapter, and Airgap only ever opens USB serial devices (the bridge's driver list never claims keyboards, storage or headsets).
- Grant **notification permission** on Android 13+ so the foreground service can keep the node alive.
- The embedded WebView trusts only `127.0.0.1` / `localhost` self-signed TLS.
- App data (identities, contacts, chats, settings) lives in the app files directory, encrypted with a key wrapped by the Android Keystore; uninstall clears it. Android cloud backup is off for the app (`allowBackup=false`): use *Settings → Privacy → Backup* instead.
- **App lock** (*Settings → Privacy*, off by default): the app asks for the fingerprint, face or screen lock when opened and after 30 s in the background, and the app switcher shows a blank card (Android 13+). It hides the app's screens, not its data from someone who unlocks the phone itself. It can only be turned on once the phone has a screen lock.
- **Private notifications** (*Settings → Privacy*, off by default): on a locked phone, message notifications read "Airgap — New message"; calls ring as a notification without the caller's name instead of opening the call screen over the lock screen.

## Builds & releases

- **No GitHub Actions CI** — run `bash scripts/check.sh` locally before tagging (`ruff`, `mypy`, `pytest`).
- **APK builds are local** — Gradle + Chaquopy on your machine (see `android/README.md`). Release APKs are uploaded to GitHub Releases manually.
- Report supply-chain concerns through the vulnerability channel above.

## Dependency Security

Runtime dependencies are declared in `pyproject.toml` with minimum versions (`aiohttp`, `cryptography`, `pyserial`, `zstandard`). Dev tools: `ruff`, `mypy`, `pytest`. Android adds Chaquopy-managed pip packages at APK build time.

Report dependency or supply-chain issues through the same vulnerability channel.