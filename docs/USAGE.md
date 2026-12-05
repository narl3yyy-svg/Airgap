> Part of the [Airgap](../README.md) documentation.

# Usage

## P2P mode (default)

Start the web UI on two machines on the same LAN:

```bash
# Machine A
./run.sh web --name "alice"

# Machine B
./run.sh web --name "bob"
```

1. Click **Pair** on one machine and let the other scan the QR code (or paste the link) — both become trusted contacts
   - Or press **Announce** on both devices and **Trust** the other under *Discovered*
2. Select the contact and chat, send files, or start a voice/video call

## Finding each other (LAN, WireGuard / VPN)

| Network | What to do |
|---------|------------|
| **Same Wi-Fi / LAN** | Press **Announce** on both devices (within 10 minutes of each other). Devices appear under *Discovered*. Airgap never announces or scans by itself. |
| **WireGuard / any VPN** | VPNs carry no broadcast: use **Find by IP** with the other device's VPN address (after it pressed Announce). |
| **You know the IP** | *Add Contact → Find a device by IP*, e.g. `10.0.100.5`. |

After that, addresses look after themselves: when a contact's IP changes (new Wi-Fi, mobile data, VPN reconnect) it tells you its new addresses inside the encrypted session (or the two of you meet again over Tor) and the app reconnects; nobody has to press Announce again.

**WireGuard checklist** (only if devices don't find each other):

- Each phone's peer config must route the VPN subnet: `AllowedIPs = 10.0.100.0/24` (not just the server's address).
- The server must forward traffic **between** peers: `net.ipv4.ip_forward=1` and allow `wg0 → wg0` in the firewall (e.g. `iptables -A FORWARD -i wg0 -o wg0 -j ACCEPT`).
- Allow TCP **7825** (connections) between peers, and UDP **7826** if you use Announce. Port 9876 is local-only and never needs opening.
- Test from phone A's browser: `https://10.0.100.5:9876` should show a certificate warning or "Airgap is locked" — that proves the phones can reach each other.

## Phones on different mobile carriers / without the VPN

Mobile carriers put phones behind carrier-grade NAT: a phone on mobile data usually has **no IPv4 address another phone can connect to**. Airgap still connects them **directly over UDP** in most cases (below): they meet over **Tor** (built in, no setup), swap addresses inside the encrypted session and punch through both NATs, and Tor never carries your messages, files or calls: they wait for the direct connection. There are no relays and no servers in between.

**Direct without port forwarding (UDP).** With *Settings → Network → Direct internet connections* on (default), two phones on different networks (two mobile carriers, mobile data and a home Wi-Fi, two homes) connect straight to each other: each learns its public address from a STUN server, they swap addresses and key shares inside the session they already have over Tor, and both send UDP packets to each other at once, which opens both NATs (hole punching). The connection is encrypted per packet with keys only the two of you have, the signed quantum-safe handshake runs inside it, and it carries chat, files and calls at the full speed of both connections (the header shows **DIRECT**). In our simulation (two carrier NATs, TCP between them blocked, packet loss) the phones were direct after about 10 s. Speed follows BBR (like YouTube/QUIC on mobile), so random radio losses don't slow it down: on an emulated LTE path with a 140 ms round trip and 1 % loss a file moves at about 2.1 of the link's 2.5 MB/s (before 0.12.1: 0.1 MB/s), and chat goes out ahead of file data. "Symmetric" carrier NAT (a new port for every destination) on *both* sides can't be crossed by any direct technique: messages wait until one phone is on Wi-Fi or both have IPv6, and *Check connection* (with its copyable report) says so. Airgap never scans: it only sends to addresses a contact gave it, and never asks a router to open a port. Phones on a VPN and the home Wi-Fi also connect directly (LAN/VPN addresses are shared inside the session). This shares your public IP address with your contacts (and the STUN server); turn it off to connect only on the same Wi-Fi or VPN. Details: [docs/NETWORKING.md](NETWORKING.md#direct-connections-across-networks-hole-punching).

**No server, no port forwarding: Tor as the doorbell.** With *Settings → Network → Find contacts on other networks (Tor)* on (default) on both devices, they find each other from any network through the Tor network: phone on mobile data, PC on a VPN, a friend's Wi-Fi. Each device publishes a private onion service; its address goes only to trusted contacts (inside the encrypted connection), and only trusted contacts can connect through it. Tor is **only the doorbell**: over it the two devices swap their current addresses and keys and set up a direct UDP or IPv6 connection (the badge shows CONNECTING, then DIRECT, usually within seconds). Messages, files and calls never go over Tor; they wait and go out at full speed the moment the direct connection is up. Tor is built into the Android app and the desktop apps; from source, `run.bat web` / `./run.sh web` offer to download it the first time (or install [Tor Browser](https://www.torproject.org/download/): Airgap starts its own copy of Tor by itself). Tested on a private Tor network (`scripts/tor_testnet.sh` + `scripts/simulate_tor.py`).

Every setting explained, plus common setups and troubleshooting: **[docs/NETWORKING.md](NETWORKING.md)**.

## Pairing

| Method | How |
|--------|-----|
| **QR code** | *Pair* → the other device taps *Scan their QR code* (Android camera: keeps focusing, tap to focus, pinch to zoom, flashlight; or a browser with BarcodeDetector) |
| **Link** | *Pair* → *Copy link* / *Share…*, send it over a channel you trust; the other side pastes it into *Pair* |
| **NFC (Android)** | Open *Pair* on **both** phones and hold them back to back (NFC on, screens unlocked). The phones take turns reading each other and exchange contact cards automatically; you feel a short vibration when it worked |

Pairing is always two-way. With QR, link and NFC both phones add each other: the device that showed the code adds whoever scanned it automatically (the scan carries a one-time secret from that code) and opens the new chat — even if the two only reach each other later, or an app restarts in between. If you add someone from *Discovered* (or with an old code), their phone pops up **Contact request — Add them back?**; tapping *Accept* makes you contacts on both sides.

**Contacts on another network you've never met:** add each other with *Add contact* → the hash ID and the **Tor address** (each copies theirs by tapping the `Tor: …onion` line under their hash ID at the top of the contact list, shown once Tor is connected). Both of you add each other; then you find each other over Tor and connect directly, as if you had paired. Anyone with your Tor address can tell when you're online, so share it like a phone number; *Settings → Network → New Tor address* replaces it.

A pairing code is a signed contact card (hash ID, public keys, name, and every address the device has — VPN first). It works once and expires after 15 minutes.

**Verified contacts.** The shield next to a contact's name shows whether you checked their keys: filled with a tick when verified. Pairing **in person** (QR scan or NFC tap) verifies both phones automatically. For a contact added another way, tap the shield: scan the code on their phone, or compare the 60-digit **safety number** in person or on a call and tap *The numbers match*. **Both of you** verify: files, calls, shares and synced folders need the receiving side to have verified the sender. When you verify someone, their Airgap tells them and offers to verify you back in one tap; before you send a file to someone who hasn't verified you yet, Airgap says so and offers to compare numbers now, and a refused file shows why in the chat with a *Verify now* button. The number covers both identity keys, including the post-quantum one, and is the same on both phones. Details in [SECURITY.md](../SECURITY.md#verified-contacts).

## Profile picture and media

**Profile picture:** click your circle at the top of the sidebar (or *Settings → General → Profile picture*). The app crops it to a square, makes it small and saves a fresh copy without the photo's metadata. Only your trusted contacts get it, inside the encrypted connection, and they see it instead of your initials. It's never sent over a serial radio, and *Remove* takes it back.

**All media:** the picture button at the top of a chat lists every photo and video sent in it (a grid: tap to view) and every file (with *Save*).

**Search:** the magnifier (or Ctrl+F) finds text in the chat and jumps to it as you type; Enter goes to older matches, Shift+Enter to newer ones.

## Editing contacts

Tap the contact's name at the top of a chat, the **⋮** next to a contact, or long-press it → *Edit contact*. You can rename them (only you see the name), set their LAN/VPN address and port, verify them, block/unblock and delete.

**Check connection** (in *Edit contact*) tries every address the app knows for that contact (and Tor) and says in plain words what works and what to change — e.g. "the VPN must include the home network". It also names what the network itself is doing: a Wi-Fi that keeps devices apart (plane, hotel, café, guest Wi-Fi), both phones behind the same public address (the same Wi-Fi, a satellite link like Starlink, or a carrier), or UDP blocked. It shows whether this device's NAT is *easy* (keeps its port: direct connections work) or *hard* (a new port for every destination), measured again each time you press it, so a router change shows at once; on a home PC behind OPNsense / pfSense it names the router fix ([docs/NETWORKING.md](NETWORKING.md#home-router-opnsense--pfsense)).

**Wi-Fi with a sign-in page** (planes, hotels, cafés): until you sign in, nothing reaches the internet. On Android the app shows a bar at the top, *This Wi-Fi needs you to sign in*, with a button to the Wi-Fi settings (tap the network there to open its sign-in page). It uses what Android already knows about the network; the app sends nothing to find out. Airgap doesn't try to get around a network's sign-in or its rules: on a plane, both phones usually can't reach each other directly (the Wi-Fi keeps passengers apart), so messages wait and go out once you're on another network.

**Deleting a contact** keeps your chat with them for 24 hours: add them back within that time and the conversation carries on. After 24 hours it is deleted for good, and adding them again starts fresh. Group chats are not affected.

## Privacy: backup and restore

*Settings → Privacy*:

- **App lock** (Android, off by default): Airgap asks for your fingerprint, face or screen lock when it's opened and after 30 seconds in the background. Messages and calls still arrive while it's locked; a call can be declined from its notification. Turning it on asks you to unlock once, to be sure you can.
- **Hide message content on the lock screen** (Android, off by default): a locked phone shows "Airgap — New message", and calls ring without the caller's name (the call screen opens when you unlock or answer); unlocked, notifications show everything.
- **Only verified contacts** can call you, send you files or sync a folder with you (always on). Others can chat with you until you verify them.
- **How long chats stay** is *Settings → General → Keep messages* (1 day to forever, or until restart). (Disappearing messages were removed in 0.18.)
- **Backup**: enter a password (8+ characters, a passphrase is better) and tap *Create backup*. Android asks where to save the file (Downloads, a USB stick, Drive…); a PC downloads it. The file holds your identity, contacts, chats, groups and settings, encrypted with that password. Received files, synced folders and paused transfers are not in it.
- **Restore**: on the new device tap *Restore from backup…* (also offered on the first-run screen), pick the file, enter the password. Airgap replaces its identity, contacts and chats with the backup's and restarts; your contacts see the same you. Use a restored identity on one device only.

## Calls

**Pinch to zoom (phone).** When someone shares their screen, pinch with two fingers to zoom in (up to 5×), move with one finger, double tap to see the whole screen again. Camera pictures don't zoom.

**Mac.** Sharing your screen needs *System Settings → Privacy & Security → Screen & System Audio Recording → Airgap* turned on (Airgap opens that page the first time); then quit and reopen Airgap. Until then macOS only lets Airgap show its own window.

**Group calls.** In a call, *People* (top left, next to *Chat*) lists who's in it. Whoever started the call can **Add** verified contacts, up to 6 people. Their phone rings showing who's in the call, and once they answer they connect to everyone else. They can also **Remove** someone for 1, 5 or 15 minutes, or until the call ends; that person can't be added back or rejoin until then. Everyone connects to everyone (each pair end-to-end encrypted), so people who aren't each other's verified contacts won't see or hear each other.

**Floating call window (desktop app).** *Chat* during a video call or screen share opens the system's picture-in-picture window: drag it anywhere on the screen, resize it, mute or hang up from it, and use its *back* button to return to the full call.

**Screen sharing.** Click your own picture in a call (top right; grey on a computer with no camera) to share a screen or a window instead, and again to go back. The screen button next to the call buttons (desktop app and desktop browsers) starts a call that shows your screen instead of your camera; during any video call the screen button in the call switches between camera and screen. In the desktop app you pick a screen or a window (macOS shows its own picker). The screen travels like the camera picture: inside the encrypted session, never through a server. It's **smooth first** (0.20.4): up to 1080p at up to 120 frames a second, so a game or a video plays smoothly on the other side. How much is sent follows the connection: up to 30 Mbit/s on the same Wi-Fi, LAN or VPN, up to 8 Mbit/s over the internet, and while you share, the frame rate follows what the connection measurably carries (fewer frames rather than a blurry picture). On a connection too slow for motion the screen goes as sharp text at up to 15 frames a second instead. If your computer's processor can't encode fast enough, the share moves from VP9 to the lighter VP8. A share can send at most as many frames as the screen shows (60 a second on a 60 Hz monitor). On KDE Plasma and GNOME (Wayland) Airgap opens as a native Wayland window, which lets the system hand it nearly every frame (0.20.6); there, minimizing leaves Airgap on the taskbar and closing puts it in the tray. `AIRGAP_X11=1` runs it as an X11 window instead (minimizing to the tray, but about half the frames when sharing). While a screen is shared, Airgap's log gets a line every few seconds with the frames captured, encoded and shown, the bitrate and what limits it (`Call stats:`). How many frames your computer captures depends on it and the screen you share; the other side's screen shows at most its own refresh rate.

**Files in groups.** The paperclip and folder buttons work in group chats too: each member who is your contact gets the file as a normal end-to-end encrypted transfer, and it shows once in the group chat. Members who aren't your contacts can't get files from you (you're told who was left out).

Voice and video calls use WebRTC. Offer/answer are sent inside the encrypted Airgap session, so DTLS fingerprints are authenticated by the contact's identity key. The media itself also goes through the session: each device runs a tiny media forwarder on localhost (127.0.0.1) for its own browser/WebView, which passes the (already DTLS-SRTP encrypted) packets to the other phone as encrypted `CALL_MEDIA` messages. So **calls work wherever chat works** — same Wi-Fi, WireGuard/VPN or direct UDP/IPv6 — with no STUN/TURN server. Calls never go over Tor: if a contact is only reachable there, the call starts once the direct connection is up (usually a few seconds). **Back to chat during a call:** tap **Chat** in the top-left corner of the call (or use Android's back gesture) and the call shrinks to a small window at the top right (their video, or a pill with the timer for a voice call) while you text, send files or open other chats; drag it anywhere, tap it to bring the call back, or hang up from it. During a video call the camera button switches between the **front and rear camera** (on whichever side answered or called); on Android, **Answer** on the ringing notification answers straight away. **Switching networks mid-call** (Wi-Fi ↔ mobile data) doesn't end the call: it shows *Reconnecting…* and resumes once the session is back (it waits up to 90 s), restarting the WebRTC connection over the new path.

**Earpiece / speaker (Android).** Calls start on the earpiece (voice) or the loudspeaker (video). A wired or Bluetooth headset takes over when connected. The speaker button switches between them. The app applies the route again when the other side's audio starts and when a headset is plugged in or removed, because the WebView's audio engine can reset it on some phones. On Android 12+ it uses `setCommunicationDevice` and falls back to the speakerphone switch if the phone refuses. Speaker volume during a call is the phone's *call* volume: press the volume keys while in the call.

**The other person's picture.** A video call always shows the contact's whole picture, with black bars when their screen or camera has a different shape than yours (a wide monitor on a phone, a phone on a monitor), so nothing is zoomed in or cut off.

**At your ear (Android).** During a call (voice or video), while the call screen is in front, covering the proximity sensor (your ear, a hand) turns the screen off like the phone app: an ear or cheek can't end the call, go home or open the notifications; it comes back when you move the phone away. Phones differ, so the app uses both the system's proximity screen-off and its own reading of the sensor (a black, untouchable screen with the status and navigation bars hidden; in a video call the videos are hidden too, since a phone may draw video above everything else). When the screen comes back, the app restarts the call's sound and applies the earpiece/speaker route again. The speaker button is blue while the loudspeaker is on. As a backup, touches with a large contact area or several points at once press nothing on the call screen.

**Leaving the app during a call (Android).** Swipe home or switch apps and the call goes on: a **video call** shrinks into a small floating window over your other apps (picture-in-picture, like Maps while navigating; tap it to return, or use its hang-up button), and every call shows a **Call in progress** notification with the timer, *tap to return* and **Hang up**. The microphone (and camera, for video) stay on meanwhile; the app tells Android so (a foreground service for the microphone/camera, during calls only). During every call a watchdog checks every 2 s that the sound and picture are still playing and that the microphone and camera still deliver, and restarts whatever stopped (e.g. a camera Android took away while the app was in the background).

**PC camera (Windows).** In the desktop app only Windows' own setting below applies. In a browser, the camera needs allowing twice: allowed for the Airgap page (icon at the left of the address bar) and allowed by Windows in *Settings → Privacy & security → Camera* (and *Microphone*), including **Let desktop apps access your camera**, since browsers count as desktop apps. Only one app can use a webcam at a time on Windows: close Teams, Zoom, Skype, the Camera app or another tab using it. Some laptops also have a camera privacy switch or key. If the camera still can't be opened, the call continues with voice and the app shows the reason.

## Group chats

*Groups → New group*, give it a name and tick the trusted contacts to add. Everyone you add gets the group automatically (only invites from your own contacts are accepted).

- Every message is signed by its author and sent over the normal one-to-one encrypted connections — no group server and no shared group key.
- You send to the creator and to the members you have as contacts; the creator passes messages on to the rest. So members who don't know each other still see every message, and the creator can't change or invent anyone's message (each one carries its author's signature).
- Members who are offline get missed messages and member-list changes when they come back.
- The creator renames the group and adds or removes members (tap the group name at the top of the chat). Anyone can *Leave group*; the creator leaving closes it for everyone.
- Text only for now — files and calls stay one-to-one.

## When the VPN is off

Nothing changes: the app moves to direct UDP/IPv6 by itself and back to the VPN when it returns. If no path works at all (for example Tor is off on one side), a message waits on your phone (tap its tick: *Waiting to send*) and goes out by itself a few seconds after a path is back — nothing is lost.

## Running in the background (Android)

Airgap keeps running after you close it, like any messenger, so messages, calls and contact requests arrive as notifications. While the app is open, a message from a chat you don't have open shows only as the unread count on that contact or group (no pop-up over the app). To stop it completely, **swipe the Airgap notification away** (Android 14 and newer) or tap **Quit** on it (any version — older Android keeps that notification pinned). Opening the app starts it again.

## Running in the background (desktop app)

Closing the window keeps Airgap running in the tray / menu bar, so messages and calls still arrive (as notifications). The first time, a notification says so. Quit from the icon's menu (or Cmd+Q on a Mac): Airgap closes its connections and ports cleanly before it exits.

## USB Serial P2P

Two devices over a USB-serial cable or a pair of **serial radios** (SiK/3DR
telemetry radios, LoRa or ESP32 serial bridges), no network at all.

- **Android:** plug the adapter into the phone (USB-C OTG), *Settings → Serial*:
  turn it on, same baud rate on both phones, Save. Android asks once to allow
  Airgap to use it. Supported: FTDI, CP210x, CH34x, PL2303,
  Arduino/ESP32/RP2040/STM32 boards.
- **Which adapter:** *Automatic* (default) uses the adapter plugged in most
  recently and moves to a new one as soon as it's plugged in. Picking one
  saves it; the trash icon next to the list forgets it (back to Automatic).
- **Both on: serial. One off: the network (0.20.0).** Each device tells its
  contacts whether its *Settings → Serial* is on. A contact who has it on
  too is reached over the serial device and nothing else, even when there is
  Wi-Fi or mobile data. A contact who has it off is reached over Wi-Fi/LAN
  when you share one and the internet (mobile data) otherwise, whatever your
  own setting. Changing the setting moves your sessions at once (a file that
  was moving carries on over the other path). Both on but out of radio
  range: no connection until the radios hear each other (*Settings → Serial*
  says so per contact). One exception: a contact that has never connected
  with you has no key the radio could recognise it by, so pairing and that
  first connection happen over the network.
- **PC:** `./run.sh web --serial` finds the USB radio itself (`/dev/ttyUSB*` or `/dev/ttyACM*` on Linux, `COMn` on Windows). To pick one: `./run.sh web --serial --serial-port /dev/ttyACM0` (or `COM3`).
- Contacts are the **same contacts** as over Wi-Fi, and **only contacts**:
  nobody is discovered over the radio. Phones send private *beacons* that
  only the contacts they name can read (no name, ID or key in a beacon; to
  anyone else in range they're random bytes), then connect by themselves
  (the header shows **SERIAL**; that connection's handshake does carry both
  names and keys, see SECURITY.md). A stranger's radio gets no answer, and
  its handshakes are ignored. Chat,
  files and groups work over it, slowly; a file shows its speed and the time
  left, and chat, pings and call setup wait behind one turn of file data at
  most (under a second at 57600 baud). A cancelled file's queued data is
  dropped at once.
- **Plug and go:** plug the second phone's adapter in while the app runs and
  the phones connect by themselves (about 6 s on a cable or SiK radio, ~17 s
  on a LoRa bridge in simulations): after an adapter is plugged in or a radio
  session drops, each phone calls its contacts every ~4 s at random moments
  for 90 s, then every ~30 s.
- **Speed:** 57600 baud is at most ~5.7 KB/s on the line. Packet headers,
  checksums, acknowledgements and taking turns on the air use part of it: in
  simulations of two full apps at 57600 baud a file moves at ~3.45 KB/s over
  a cable, ~2.8 KB/s over SiK telemetry radios and ~0.9 KB/s over a LoRa
  bridge (`scripts/bench_radio.py`, `scripts/bench_link_matrix.py`). Radios
  and phones set to 115200 baud roughly double it, if the radios' air speed
  keeps up. *Settings → Serial*
  shows what the radio carries right now (↑/↓ per second).
- **Voice calls** work over the radio: low-bitrate Opus (~8 kbit/s, 40 ms
  packets at 57600 baud, longer on slower radios, nothing sent in silence),
  each voice packet one unacknowledged radio packet ahead of everything else.
  A video call becomes a voice call (a radio carries a few KB/s). A call that
  can't connect ends with the reason after 90 s instead of staying on
  *Connecting…*. Calls need a radio pair with a few KB/s each way and a baud
  rate of 57600 or more.
- **Out in the field (0.20.1):** the listening side tells the talking side,
  once a second and inside the packets it sends anyway, how many voice
  packets arrived. When more than 8 % go missing (range, a hill
  or building in the way, interference), each voice packet also carries a
  spare copy of the one before, so a lost packet
  is recovered from the next one instead of being heard as a gap. A clean
  link carries no spares and costs nothing extra; spares back off by
  themselves if the radio can't carry them without the voice queueing.
- Both phones always agree: if one side loses the session (restart, a lost
  answer), its next beacon makes the other reconnect too, and a busy radio
  session is never dropped for late pings.
- The link is **reliable over lossy, half-duplex radios**: messages go in
  packets of 50 or 114 bytes (bigger while the link is clean) with a CRC-32,
  several messages per turn, a turn lasting up to 1.5 s (3 s for file data;
  chat cuts in), listening first so the two sides never transmit over each
  other. The receiver acknowledges each turn with the speed it measured;
  the sender paces at that speed, sends only the missing packets again, and
  backs off only when losses pile up at the end of bursts (an overflowing
  radio buffer), not for random noise
  (`airgap/transports/serial_link/`). The answering phone shows the
  contact as connected only once the other side proves it has the session.
  When the air loses part of a packet, the receiver doesn't wait for the
  rest of it: the next whole packet with a good checksum goes through at
  once. An answer the sender evidently missed is sent twice, and waits for
  answers stop growing after a few misses, so a bad stretch costs seconds,
  not minutes.
- *Settings → Serial*: one switch turns the serial device on or off. Below
  it, while it's on: whether a contact is connected over it, what the line
  carries each way right now, the share of packets that get across, when the
  other side was last heard, and for each contact which way it is reached and
  why (over the radio, serial off on their side, not in radio range yet).
  *Line details* has the counters (sent/received, good/damaged packets,
  resends, call packets). It also says what's wrong: unreadable data only
  means a baud rate mismatch; nothing received means the radios aren't set to
  talk to each other (channel, network ID, air speed) or the other side is off.

## CLI messaging

```bash
airgap send --recipient <hash_id> --text "Hello" --host 10.0.0.5
```

## Local REST API

Every API call needs the access token. On Linux/macOS:

```bash
export AIRGAP_TOKEN=$(cat ~/.airgap/web_token)   # Windows: %APPDATA%\Airgap\web_token
```

## File transfer (API)

```bash
# Send a file to a connected peer
curl -k -H "Authorization: Bearer $AIRGAP_TOKEN" -X POST https://127.0.0.1:9876/api/transfer \
  -H 'Content-Type: application/json' \
  -d '{"recipient_hash":"<hash>","path":"/path/to/large.iso"}'

# List transfers
curl -k -H "Authorization: Bearer $AIRGAP_TOKEN" https://127.0.0.1:9876/api/transfers
```

Transfers are **resumable**: after a dropped connection, a path change or a **restart of either app**, the file continues from what the receiver already has on disk (`FILE_RESUME`). Unfinished transfers are kept in `transfers.json` (data folder, owner-only) and come back *paused* until the contact is connected again; the receiver re-checks the part it already has, and a file that was edited or deleted in the meantime is not resumed (both sides show it as failed). With *Keep messages: Until restart* nothing is kept.

Files **wait like messages**: sending to a contact who isn't reachable right now returns a transfer in state `paused` (the chat shows *waiting for connection*). It's offered automatically as soon as a session with that contact comes up. An offer that's never answered (lost when the link dropped) is sent once more after 30 s, then waits for the next connection.

**Preparing to send.** A file you pick in the page is first copied into Airgap (a browser doesn't let it read the original). For a big file on a slow computer that takes a while, so the chat shows it right away with *Preparing to send · 37 % · 1.6 of 4.4 GB · 14 MB/s · 3 min left* and a ✕ to cancel; then the transfer itself starts. The **desktop app** skips the copy: it sends the file straight from where it is, so even a 4 GB file starts at once.

**Sending a folder** (the folder button in the message bar, or a contact's **⋮** → *Send folder*): it's packed into one file, sent, and saved in the incoming folder. A folder over 2 GB goes as a **[Lode](https://github.com/narl3yyy-svg/lode) archive** (`.lode`: deduplicated, compressed per block, with recovery data, every byte checked when unpacked) when this device has the `lode` command (Linux; Lode doesn't run on Windows, macOS or Android); everywhere else, and for smaller folders, it's a `.zip` (any size). A receiving device with Lode unpacks a `.lode` folder by itself into the incoming folder and removes the archive; one without keeps the `.lode` file (open it with Lode, or [Lode Web](https://github.com/narl3yyy-svg/lodeweb) for smaller ones).

In the web UI, pick **several files at once** with the paperclip, or **drag files** from your file manager onto a contact in the sidebar. Progress, speed and a cancel button show in the file's bubble, in that contact's chat only. Images and videos preview in chat during transfer. Click to enlarge in a viewer that zooms with two fingers, a double-tap or the mouse wheel (the rest of the app doesn't zoom; it fits the screen); use **Download file** to save it — you are asked where to save (Android shows the system *Save as* screen; desktop Chrome/Edge show a save dialog, other browsers use their download folder).

**Typing a message:** on a phone or tablet the keyboard's Enter key starts a new line and the blue arrow sends; with a real keyboard (PC, desktop app) Enter sends and **Shift+Enter** starts a new line. Line breaks show in the message on both sides.

Several **photos or videos sent in a row** (within 2 minutes) show as one **album**, a grid you tap to open each one.

**Download automatically up to** (*Settings → General*: ask for every file, 100 MB, 1 GB (default), 5 GB or any size; a separate *Over the serial radio* limit: ask, 1 MB (default), 1 GB or any size): a received file larger than this waits in the chat with a **Download** button (✕ declines it) and nothing is stored until you tap; the sender sees *waiting for them to tap Download*. Over the API: `POST /api/transfers/{id}/download`.

**Long-press a message** (right-click on a PC), like in Signal: **Copy** (the whole message; on a PC you can also drag over part of it with the mouse), **Save** (files), **Save all** (on a photo or video of a group sent together: every one of them, as the original files, into a folder you pick once — on a PC in Chrome/Edge; other browsers download each to your downloads folder), **Select** (then Copy or Delete several), **Info** (sent/received time, delivery, connection, file) and **Delete** (from this device; a photo, video or file takes the received file with it). **Long-press a chat** in the list for *Delete chat…* (every message of that chat, optionally with the files received in it; your contact keeps theirs). API: `POST /api/messages/delete` with `{"ids": [...], "peer": "<hash>"}` (or `"group"`), `POST /api/chats/delete` with `{"peer": "<hash>"}` or `{"group": "<id>"}` and optional `"delete_files": true`.

**Shrink photos before sending** (*Settings → General*, off by default) sends photos as JPEG with the longest side at most 2560 px: a 12 MP phone photo goes from ~5 MB to ~1 MB, which matters on mobile data. The re-encoded photo carries none of the original's metadata (GPS location, camera, time). Screenshots and PNG graphics, GIFs and anything the device can't decode are always sent as they are.

## Synced folders

One folder, the same on everyone's device, and **everyone in it can add, change and delete files**. Open it with **Synced folders** at the top of the sidebar (it shows how many you have, and invitations waiting), the sync icon in the message bar, or a contact's **⋮** → *Sync a folder…*. The window lists your synced folders first, invitations above them, and *New synced folder* below.

- **Start one:** *New synced folder* → ① choose the folder (and, optionally, the name they see) → ② tap the people → *Start syncing*. Each person gets an invitation, picks where their copy goes (default `Downloads/Airgap/Sync/<name>` on Android) and taps *Accept*.
- **Each folder is a card:** its status (*Up to date*, *Syncing · 3 files*, *Paused*, *Waiting for them to accept*), the number of files, when it last changed, and everyone in it (connected, offline, invited, or *hasn't verified you yet* with *Verify* and *Invite again*). The person who started it can **Add people** or remove someone (×); everyone has *Sync now*, *Pause/Resume* and *Stop syncing* (*Leave* for the others).
- **Within seconds:** each device looks at the folder every couple of seconds (only what changed is read), and a change that arrives from one person is passed on to the others at once. A file still being copied in is picked up once it's complete. Works on the same Wi-Fi or directly across networks; whoever is offline catches up when they're back.

- **Two-way and incremental.** Only changed files travel, through the normal end-to-end encrypted, resumable file transfer, checked against their SHA-256.
- **Conflicts.** If you both change the same file before it syncs, both phones keep the same version under the original name and the other one next to it as `name (conflict <date> <device>).ext`. Nothing is lost.
- **Folders** are copied too, empty ones included: a folder made on either side appears on the other, and deleting the last file in a folder keeps the folder.
- **Deletes** are copied too, but on the other side the file goes to the hidden `.airgap-sync/trash` folder inside the synced folder for 30 days. A delete on one side and an edit on the other keeps the edit.
- **One folder, several people.** Pick several people (or *Add people* later): your device passes each one's changes on to the others, so everyone keeps the same copy.
- **Who changed what, and when.** Each card has a **Changes** list: who added, changed or deleted which file or folder, with the date and time, for every change by everyone (your own show as *You*). A contact can only report their own changes; only the device of whoever started the folder passes on someone else's.
- **Pause, resume, stop** from the same card. Stopping (on either side) ends it for both; the files stay where they are.
- **Safety.** A contact can only touch the folder of a sync you started or accepted with *that* contact, every path they send is checked (nothing outside the folder, no hidden `.airgap-sync` files), and a file is only sent if it's exactly the version asked for. Both devices need a version with folder sync.

## No port forwarding

Airgap never needs a port forwarded, and has no setting for it. TCP 7825
accepts connections only from your own networks (LAN/VPN) and your contacts'
known addresses. Never forward the web UI port (9876): it stays on localhost.

---
