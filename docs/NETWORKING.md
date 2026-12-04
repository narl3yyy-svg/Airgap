# Networking guide

This page explains how Airgap connects two devices and what each setting under
**Settings → Network** does. Short version: **leave the defaults**. The app
picks the best path by itself and switches when your network changes.

**Phone to phone, nothing in between.** Airgap has no relays and no servers
that carry your messages, files or calls. Everything goes directly from one
device to the other. The only outside help is for *finding* each other:

- **Tor** (the doorbell): two phones on different networks reach each other
  over Tor just long enough to swap their current addresses, inside the
  end-to-end encrypted session. Nothing you send ever goes over Tor.
- **STUN**: a public server (Google's or Cloudflare's by default, or your own)
  tells each phone its own public IPv4 address and port. It learns your IP
  address, nothing else.

## How Airgap finds a path

| # | Path | When it works | What sees your traffic |
|---|---|---|---|
| 1 | **Direct, same network** | Both on the same Wi-Fi, or both on the same VPN (WireGuard) | Only the two devices |
| 2 | **Direct, across networks** | Two mobile carriers, a phone and a home Wi-Fi, two homes: the devices connect straight to each other over **UDP** through both NATs, over IPv4 and IPv6 at once (see below); also one on the VPN and the other on the home Wi-Fi | Only the two devices |
| 3 | **Serial radio** | No network at all: two phones with USB serial radio modems in range of each other. Used for everything, instead of paths 1 and 2, while *Settings → Serial* is on (both devices); never used while it's off. Nothing switches between serial and the network by itself. See the README's *USB Serial P2P* | Anyone in radio range sees that something is sent, never what (sealed with the session keys) |
| — | **Tor (doorbell only)** | Finds the contact on any network so path 2 can be set up; carries no messages, files or calls (both devices need *Find contacts on other networks (Tor)* on) | Tor relays carry the sealed setup messages; your contact doesn't see your IP over Tor |

Every path carries the same end-to-end encrypted session (signed, quantum-safe
handshake, forward secrecy). The chat header shows **DIRECT**, **SERIAL**
(the radio), or **CONNECTING** while a contact found over Tor is being
connected directly.
Messages and files you send meanwhile wait and go out automatically.

## Common setups

**Both phones on the same Wi-Fi or the same VPN.** Works out of the box. Pair
once (QR, code or NFC) and you're done.

**One phone on the VPN, the other on the home Wi-Fi.** Works directly, as long
as the VPN can reach the home network. For a home WireGuard server, that means
the VPN phone's `AllowedIPs` include the home LAN, for example
`10.0.100.0/24, 192.168.1.0/24`. The two phones tell each other their addresses
(LAN and VPN) inside the encrypted session, so neither has to type anything.
It's fine if only the VPN phone can open the connection: it dials in as soon as
the VPN connects.

**Two devices on the VPN from two different networks** (a laptop at work and a
phone on mobile data, both on the home WireGuard). They connect directly over
the tunnel. Each learns the other's VPN address inside the encrypted session
(over Tor) and keeps it. Without Tor (turned off), type the other
device's VPN address in **Find by IP** once: it dials that contact at once, and
the other device dials back. For this to work the WireGuard server must pass
traffic **between** two clients, see *VPN checklist* below.

**Two different networks (mobile data on two carriers, a friend's Wi-Fi).**
Pair once (on the same Wi-Fi, or with a pairing code), keep Tor and *Direct
internet connections* on (default) on both phones. They find each other over
Tor and connect directly, usually within seconds.

## Tor: the doorbell

Each device runs Tor and publishes a private *onion service*. Contacts on
other networks reach each other through it, from any Wi-Fi, mobile data or
VPN, behind any router or carrier NAT. **Tor is only used to find each other
and set up a direct connection**: over it go the handshake, the address swap
and the start of a punch round, nothing else. Messages, files, calls, groups,
shares and sync **never go over Tor**.

- **Turn it on:** *Settings → Network → Find contacts on other networks
  (Tor)*, on both devices. It's on by default.
- **Android:** Tor is built into the app. It runs in its own small process,
  bound to the app (Android always allows that, and a slow first start
  survives); if it stops or fails to start, the app ends that process and
  starts a fresh Tor by itself. If Tor can't start or connect, Settings
  shows Tor's own reason (from its log). While it connects, *Settings → Network* shows Tor's
  own progress and any problem it reports (e.g. "Connection refused" on a
  network that blocks Tor).
- **Desktop app (Windows, macOS):** Tor is built in; nothing to install.
- **From source on Windows, macOS and Linux:** the first time you start Airgap with
  `run.bat web` (Windows) or `./run.sh web` (macOS, Linux) and no Tor is
  found, it asks in the terminal whether to download the **Tor Expert
  Bundle** (the Tor program only, ~20 MB) from torproject.org, built for
  your computer: Windows x86_64, macOS on Apple silicon (arm64; Intel Macs
  get x86_64), Linux x86_64 or arm64. Say yes: the newest stable version is
  downloaded over HTTPS, checked against the SHA-256 checksum the Tor
  Project publishes, and unpacked into `Airgap/tor-expert-bundle`. Say no
  and you're not asked again (`run.bat tor-setup` or `./run.sh tor-setup`
  downloads it later). Started without a terminal (a service), it never
  asks.
- **PC (any):** or install [Tor Browser](https://www.torproject.org/download/)
  on Windows or macOS, or the `tor` package on Linux (`sudo apt install tor`).
  Airgap finds it and starts its own copy in the background. On Windows it
  looks in Tor Browser's usual places (Desktop, Program Files, AppData), for
  the **Tor Expert Bundle** extracted in Downloads, on the Desktop or in the
  Airgap folder (`Airgap\tor\tor.exe`), and on PATH. On macOS: PATH,
  `Airgap/tor-expert-bundle`, Homebrew (`/opt/homebrew`, then `/usr/local`)
  and Tor Browser in Applications. On Linux: PATH, `Airgap/tor-expert-bundle`,
  `/usr/bin`, `/usr/sbin` and Tor Browser in your home, Downloads or Desktop. Anywhere else, put the
  path of `tor.exe` (or the folder it's in) in *Settings → Network → Tor
  path*. Restart Airgap after installing.
- **First connection:** the two devices swap onion addresses inside their
  encrypted connection, so normally they meet once first (the same Wi-Fi/VPN,
  or a pairing code). **Never met?** Each copies its Tor address from under its
  hash ID at the top of the contact list (tap it; shown once Tor is
  connected) and sends it to the other with the hash ID; each adds the other
  with *Add contact → Hash ID + Tor address*. Both must add each other: a Tor
  connection from someone who isn't your contact is refused. After that the
  addresses stay up to date by themselves.

Privacy: the app gives your onion address only to your trusted contacts (or
you copy it yourself), and connections through it are only accepted from
trusted contacts. A stranger who learns the address gets no session, not even
a contact request, but can tell when your device is online, so share it like
a phone number. *Settings → Network → New Tor address* replaces it: contacts
you're connected to get the new one at once; anyone else needs it again. A
wrong address for a contact can't let anyone impersonate them: the signed
handshake still checks their keys.

## Direct connections across networks (hole punching)

Routers and mobile carriers block incoming connections, but they let replies
to *outgoing* traffic back in. If both phones send to each other at the same
moment, each NAT sees the other phone's packets as replies, and a direct
connection opens. Nothing on either router needs to be configured. This is the
standard technique video-call apps use (ICE/STUN, RFC 8445/5389).

1. When a connection to a contact needs it (never at start or on a network
   change), each phone asks a **STUN server** which public IPv4 address and port the
   internet sees for its UDP socket (port **7828**, or one of 7829–7831 after a
   failed attempt). IPv6 needs no STUN: the
   phone's own global address works (temporary privacy addresses; never one
   built from the hardware address).
2. Over Tor, the phones swap those addresses, a random key share each and a
   connection id, **inside the end-to-end encrypted session**, so only your
   contacts ever see them. Each message says whether the sender already has the
   contact's addresses, so a swap never gets stuck halfway.
3. Both phones send a short "priming" packet that opens their own NAT, then
   probe each other's IPv4 and IPv6 addresses at once. The first packet that
   arrives and decrypts fixes the path.
4. The normal signed, quantum-safe handshake runs over the new connection (an
   impostor can't take it over) and replaces the Tor session. What waited goes
   out at once.

**Home Wi-Fi and mobile data.** Nothing to set up: no port forwarding, no
UPnP, no router changes. Airgap never asks a router to open anything (the
UPnP / NAT-PMP option and the "I forward this port" options were removed in
0.17.1). The two devices punch through their own NATs from the inside, the
same way video calls do.

**Tor's delay doesn't matter (0.17.1).** The setup messages travel over Tor,
which takes 1–4 s each way. The answering device first opens its own NAT
(priming), then **listens** until the leader says over Tor that it has started
probing, and only then sends its own probes. Probing earlier would reach the
leader's router before the leader had sent anything, and many routers then
give the leader a different port. Before 0.17.1 this made every attempt fail
while Tor was slow, so a phone and a home computer often stayed on CONNECTING
for 2 minutes or more. Each side now keeps probing for 10 s.

**No scanning.** Airgap only ever sends to addresses a contact gave it, a few
packets at a time. (0.13.9–0.14.9 had a "birthday punch" for a strict NAT on
one side that probed thousands of random ports of the contact's address;
security software rightly reads that as a port scan, so it was removed in
0.15.)

A round that fails is retried after 3 s from the next of Airgap's UDP ports
(7828–7831; routers can hold stale state for the old pair of ports for
~30 s), then after 5, 10, 20, 30 and 60 s, and at once whenever either
phone's network changes. An offer whose answer got lost on Tor holds up the
next round for at most 30 s.

**On the wire**, every UDP packet is encrypted and authenticated (AES-256-GCM)
with keys only the two contacts know; packets that don't decrypt are dropped
without an answer, so nobody can inject data, close the connection or use the
phone to bounce traffic. The session inside adds its own end-to-end
encryption. The connection is reliable and ordered like TCP, and call
audio/video go as separate datagrams that never wait behind lost file data.
Chat, file confirmations and other small messages go out ahead of queued file
data.

**Speed on mobile networks.** The sending rate follows BBR, the congestion
control YouTube and QUIC use on mobile: it measures how fast data actually
arrives and paces packets at that rate, so the random losses of radio links
don't slow it down. `scripts/bench_udp_path.py` emulates mobile paths:

| Path (each way) | Link | Speed |
|---|---|---|
| LTE, 90 ms round trip, 0.2 % loss | 2.5 MB/s | 2.25 MB/s |
| LTE, 140 ms, 1 % loss | 2.5 MB/s | 2.15 MB/s |
| 5G far away, 200 ms, 0.5 % loss | 7.5 MB/s | 5.25 MB/s |
| congested cell, 100 ms, 2 % loss | 0.62 MB/s | 0.56 MB/s |

**One session at a time.** While the direct connection works, a session the
contact opens over Tor is refused; only after the direct one has been silent
for 15 s does Tor ring again. If a phone's address changes (Wi-Fi to mobile
data), authenticated packets from the new address move the connection there.

### What can't connect directly

With no relay, some network combinations can't be connected, by this or any
other app; messages then wait (nothing goes over Tor) and go out as soon as it
works:

- **"Hard" (symmetric) NAT on both sides.** Some carriers give a new random
  public port for every destination. When *both* phones are behind such a
  NAT, there is no address either one could tell the other. **Fixes:** one of
  the phones on Wi-Fi (most home and public Wi-Fi routers are "easy"), or IPv6
  on both (most US and EU carriers offer it on mobile data; on Android check
  *Settings → Network → SIM → Access Point Names → APN protocol: IPv4/IPv6*).
- **A strict NAT on one side and a router that only lets in exact replies**
  on the other: IPv6 on both, or Wi-Fi on the phone.
- **A Wi-Fi that keeps devices apart** (plane, hotel, guest Wi-Fi) for two
  phones on that same Wi-Fi, or both behind one public address (Starlink).
- **Networks that block UDP** (some corporate and guest networks).
- **Turned off.** With *Direct internet connections* off (no STUN, contacts
  never learn your IP), only the same Wi-Fi or VPN connects.

*Edit contact → Check connection* tells you which case you're in, and **Copy
connection report** gives a summary to send along (the NAT type of this
network, which address kinds each side offers, how recent attempts ended; no
IP addresses).

Tested in `scripts/simulate_udp.sh`: two phones behind separate carrier NATs,
TCP between the networks blocked, 0.5 % loss, a private Tor network as the
doorbell: found over Tor and delivered directly 11 s after the phones split,
a 40 MB file at 7.4 MB/s with chat flowing meanwhile; with symmetric NAT on
both sides the message waits. `scripts/simulate_nat.sh` covers two home
routers and a VPN phone with a home-Wi-Fi phone.

## Settings, one by one

### Over the internet

| Setting | What it does | Default |
|---|---|---|
| **Direct internet connections** | Phone-to-phone UDP across networks, described above. Shares your public IP address **only with your contacts** (and a STUN server), inside the encrypted session. Off: only the same Wi-Fi or VPN; contacts never see your IP. | On |
| **STUN servers** | Who tells this phone its public IPv4 address. Leave it empty: the defaults (`stun.l.google.com:19302`, `stun.cloudflare.com:3478`) work everywhere. To use others: `host:port`, separated by commas (at most 4), e.g. `stun.nextcloud.com:443`. DNS servers such as 8.8.8.8 are not STUN servers and are refused. | Google, Cloudflare |
| **Find contacts on other networks (Tor)** | The doorbell, described above: only to find each other and set up the direct connection. | On |

### Same Wi-Fi / VPN

| Setting | What it does | Default |
|---|---|---|
| **Network interface / IP** | Which of your addresses to advertise on the local network. Leave on *Auto* unless the wrong one is chosen. | Auto |
| **Announce** (button) | The only way devices are found: sends one signed "I'm here" to the Wi-Fi/LAN and VPN, and for 10 minutes answers devices that announce too. Airgap never announces or scans by itself. | — |
| **Network map** | Picture of your devices, contacts and the path to each. | — |

### More network options

| Setting | What it does | Default |
|---|---|---|
| **Web UI port** | The local, token-protected HTTPS page the app shows. Only reachable from the device itself. | 9876 |
| **TCP peer port** | Where contacts connect to you. Must be the same on all your devices. Direct connections across networks use UDP on this port + 3 to + 6 (7828–7831). | 7825 |
| **UDP discovery port** | Used to find devices on the LAN/VPN. Same on all your devices. | 7826 |
| **Tor program** | PC only: full path to `tor.exe` if Airgap can't find Tor Browser's. | Empty (auto) |

Airgap always uses **exactly** the ports above. If one is busy (another copy
of Airgap), it says so instead of quietly moving elsewhere. TCP 7825 accepts
connections only from your own networks (private and VPN ranges) and your
contacts' known addresses: strangers on the internet are turned away before
anything is read. There is nothing to forward and nothing to open.

## Ports at a glance

| Port | Protocol | Where | Needs opening? |
|---|---|---|---|
| 7825 | TCP | Each device (peer connections) | Only inside your LAN/VPN firewall, never on the router |
| 7826 | UDP | Each device (LAN/VPN discovery, only when you press Announce) | Same as above |
| 7828–7831 | UDP | Each device (direct connections between networks; it starts on 7828 and moves to the next one after a failed attempt, never outside this range) | No, never forwarded. It only answers authenticated packets from contacts it's connecting to |
| — | Tor | Each device (onion service) | No. Tor only dials out, and the onion listener is bound to 127.0.0.1 |
| 9876 | TCP | Each device (local web UI, 127.0.0.1 only) | No |

## Privacy summary

- Your IP address is visible to your contacts and the STUN server **only if**
  *direct internet connections* is on, and to the networks between you once
  you're connected directly. Strangers can't learn it from the app: addresses
  travel only inside encrypted sessions with trusted contacts.
- Over Tor (the doorbell), your contact doesn't see your IP address.
- Discovery is manual: only when you press **Announce** (or *Find by IP*) is
  your name and ID sent to the Wi-Fi/LAN and VPN, and only for the next 10
  minutes do you answer others. They're signed, so they can't be faked.
- Discovery never leaves your own networks: nothing is announced on mobile
  data or over the internet.

## What Airgap sends by itself (and what security software may report)

Airgap only ever talks to **your contacts**, plus Tor and STUN to find them.
Security software at work flagged earlier versions; here is what each kind of
traffic is and what 0.15 changed:

| Traffic | What it is | 0.15 |
|---|---|---|
| Connections to Tor relays ("Tor address blocked") | The doorbell above, to find contacts on other networks | Can be turned off |
| An unknown public IP on UDP 7828 | A contact (or STUN server) during a direct-connection setup | No scanning: only addresses a contact gave, only while connecting to a contact (STUN too) |
| Thousands of UDP probes | The old "birthday punch" | **Removed** |
| Broadcasts on UDP 7826 every 5 s | Old automatic discovery | **Removed**: only when you press Announce |
| UPnP / SSDP / NAT-PMP to the router | Router port mapping | **Removed** in 0.17.1 |
| Dials to a contact that's away | Reconnecting | Stops after 2 minutes until you open their chat, send them something, change networks or restart |

**Reaching contacts.** When a contact can't be reached for 2 minutes, Airgap
stops dialing them. It tries again when you open their chat, send them a
message, file or call, when your network changes, or when the app restarts.
You stay reachable the whole time: your listener (same Wi-Fi/VPN) and your
Tor doorbell stay up, so when *they* message or call you, it comes through.

**Who may connect.** TCP 7825 accepts connections only from private
(LAN/VPN), carrier-NAT and link-local addresses, and from contacts' known
addresses (or their IPv6 /64). There is no setting to open it wider.
Until a connection has proven who it is (the signed handshake), it may send
at most 64 KiB per frame, at most 4 such connections per address and 64 in
all, it must finish within 15 s, strangers get at most 20 handshakes a
minute between them, and a session with someone who isn't a contact is
closed after 5 minutes.

## Home router: OPNsense / pfSense

OPNsense and pfSense give every new connection a **random outgoing port**
("symmetric" or hard NAT), unlike most home routers, which keep the port.
*Check connection* then says *symmetric NAT here*. Nothing is forwarded or
opened in any of these fixes:

- **IPv6 (best).** IPv6 has no NAT, and a phone on 5G usually has IPv6. Give
  the computer's network IPv6: *Interfaces → (its LAN/VLAN) → IPv6
  Configuration Type: Track Interface*, parent WAN, router advertisements
  on. *Check connection* then says *IPv6 here: yes*.
- **Keep the source port (outgoing rule only).** *Firewall → NAT → Source NAT*
  (*Outbound* on older versions), mode **Hybrid**, add a rule: Interface WAN,
  IPv4, Protocol UDP, Source = this computer (/32), Source port **7828–7831**,
  Translation = interface address, **Static port** ticked. This changes only
  how Airgap's own outgoing packets are translated; nothing is let in.
  *Check connection* must then say *NAT here: easy*.
- **Your own VPN.** A phone with an always-on WireGuard tunnel to home reaches
  the computer as if on the same network.

## Troubleshooting

| Symptom | Check |
|---|---|
| Not sure why a contact won't connect | *Edit contact* → **Check connection**, then **Copy connection report**. |
| Different networks never connect | Tor on and showing "ready" on both devices (Settings → Network), and paired once. |
| A computer or phone at home and a phone on mobile data take minutes to connect | Update both devices to 0.17.1 or newer: earlier versions failed every attempt while Tor was slow (see *Tor's delay doesn't matter*). |
| Log shows `TCP connect … failed: [WinError 5] Access is denied` | A firewall or security app on this computer blocks Airgap (Python) from that address. Airgap rests such addresses for 5 minutes instead of retrying. Allow Python in the firewall if the contact is on your network. |
| Header stays on **CONNECTING** | The devices found each other over Tor (so Tor works) but can't connect directly. *Edit contact → Check connection* says why. Most common, in this order: (1) one device still on a version before 0.17.1; (2) a **DNS filter** (AdGuard Home, Pi-hole, NextDNS, the phone's *Private DNS*) blocking the STUN servers — the report says *STUN server names (DNS): blocked*; allow them (below); (3) hard NAT on both carriers — one device on Wi-Fi, or IPv6 on both. |
| Home router is **OPNsense / pfSense** and a phone on mobile data never connects | The router randomizes ports (hard NAT; *Check connection* says *symmetric NAT here*): see *Home router: OPNsense / pfSense* above (IPv6, or a static-port outgoing rule; nothing forwarded). |
| Windows PC: *Public address here: no* although the network lets UDP out | Before 0.16.8 a Windows bug stopped Airgap's UDP socket from reading after one network error: update to 0.16.8 or newer. |
| Using **AdGuard Home** / Pi-hole | Open its *Query log*, search for `stun`; if `stun.l.google.com`, `stun1.l.google.com` or `stun.cloudflare.com` show as *Blocked*, click *Unblock* (or add the allow rules `@@\|\|stun.l.google.com^`, `@@\|\|stun1.l.google.com^`, `@@\|\|stun.cloudflare.com^` under *Filters → Custom filtering rules*). Since 0.16.4 Airgap falls back to built-in STUN addresses when DNS blocks them, but allowing them keeps it working if those addresses change. Tor isn't affected by DNS filters. |
| Tor stays at "connecting…" | The network may block Tor. On a PC, check the clock is correct. |
| VPN phone can't reach the home phone | The VPN client's `AllowedIPs` must include the home LAN. |
| Two devices on the VPN from different networks stay on CONNECTING | See *VPN checklist* below. |
| Nothing works after changing ports | Every device must use the same peer and discovery ports. Restart the app. |

## VPN checklist (two VPN clients on different networks)

Two WireGuard clients reach each other through the server, so the server and
both clients must allow client-to-client traffic:

1. **Each client's `AllowedIPs` includes the tunnel subnet** (e.g.
   `10.0.100.0/24`), not only the home LAN. Otherwise WireGuard on that client
   drops packets to the other client's tunnel address. Full tunnel
   (`0.0.0.0/0, ::/0`) includes it.
2. **Firewall rule on the server's WireGuard interface** passing traffic from
   the tunnel subnet to the tunnel subnet (OPNsense: *Firewall → Rules →
   WireGuard (group)*, source and destination the tunnel net, TCP 7825 and
   UDP 7828 at least). Make the rule **IPv4+IPv6** if the tunnel has IPv6
   addresses: an IPv4-only rule makes the live log fill with blocked IPv6
   from the clients.
3. **Airgap isn't excluded from the VPN** on the phone (WireGuard app →
   tunnel → *Excluded applications*).
4. **Nothing on either device blocks Python/Airgap to the tunnel addresses**
   (Windows Firewall, Malwarebytes). In the log this shows as
   `[WinError 5] Access is denied`.
5. **Find by IP** with the other device's tunnel address if neither has Tor
   turned on.

Blocked **IPv6 on UDP/TCP 7828** in the router's log while a contact is away is
Airgap trying a direct internet path between the two devices' public IPv6
addresses (only to that contact, a few packets at a time). A home router
drops what arrives before its own device has answered; once a direct path
(the VPN, or the IPv6 one) works, it stops.

