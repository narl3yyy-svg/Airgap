# Security audit and penetration test (0.18.x)

Scope: the whole app as of 0.18.7, including
- the local web UI and API;
- the peer protocol (handshake, sessions, re-keying);
- file and folder transfers, including Lode archives;
- folder sync, group chats and group calls;
- discovery, pairing and verification;
- the local call relay, the direct UDP transport, Tor, and the serial radio;
- the desktop and Android wrappers.

It replaces the v0.7.2 audit. The internet relay that audit covered was removed
in 0.13.0: Airgap has no servers.

How:
- **`scripts/pentest/pentest_local.py`:** an automated harness that starts its own
  throwaway nodes and actually performs each attack. It prints PASS (defended)
  or FAIL (vulnerable) and exits non-zero on any FAIL.
- **The test suite:** 380 tests, run by CI on every push. The slow radio and
  network simulations run on pull requests and releases.
- **Code review** of what changed since 0.7.2.
- **Network simulations:** NAT, WireGuard and a private Tor network.

```bash
.venv/bin/python scripts/pentest/pentest_local.py   # attack harness
scripts/check.sh --full                              # ruff, mypy, all tests
sudo bash scripts/simulate_nat.sh                    # two NATs, punching, VPN + LAN
bash scripts/tor_testnet.sh start /tmp/tornet        # private Tor network (offline)
AIRGAP_TOR_EXTRA_TORRC=/tmp/tornet/client.torrc .venv/bin/python scripts/simulate_tor.py
```

## Threat model

| Attacker | Can | Must not be able to |
|---|---|---|
| Anyone on the internet | send packets to the phone's public address | get a TCP connection (closed to non-local addresses that aren't a contact's), a reply to UDP junk, a Tor session (contacts only), or anything from the radio (contacts only) |
| Someone on the same Wi-Fi/LAN/VPN | send UDP/TCP, announce, start handshakes (rate-limited) | impersonate a contact, read sessions, crash or exhaust the app, have anything stored beyond one contact request |
| A stranger with a valid identity | complete a handshake | send files, calls, syncs or group messages that are acted on |
| A contact you haven't verified | chat | send files, call, start a sync (refused, and told why) |
| A verified but malicious contact | send messages, files, folders, sync changes, group messages, call signals | escape the download or synced folder, overwrite files, read other folders, forge or replay others' group messages, fill the disk with an archive bomb, use our phone to reach devices in our LAN |
| Someone who learns a group call's id | send call signals | join a call the creator didn't add them to |
| A network attacker (Wi-Fi, ISP, Tor relay) | observe, block, delay, tamper | read or alter content, learn who talks to whom beyond IPs and timing, downgrade the post-quantum handshake |
| Another app on the device / a web page | reach 127.0.0.1 | use the local API without the token, CSRF, DNS rebinding, the Android JS bridge |
| A thief with the phone | the storage | read keys, contacts or chats without the device's hardware-backed key (Android Keystore; the OS keyring or a key file on desktop) |

## Results: `pentest_local.py`

**82 PASS, 0 FAIL, 7 INFO** (0.18.7). Before this audit the harness didn't run
at all: it still exercised the folder shares removed in 0.18.4.

| Area | Attacks | Result |
|---|---|---|
| Local web API | all 73 routes without the token, wrong token, token in the query, constant-time compare, DNS rebinding, CSRF (Origin/Referer), WebSocket without token or cross-origin, CORS, oversized and malformed JSON, CSP, path traversal (browse, folder delete, transfer id, uploads), **New folder** (`..`, hidden, outside the roots, `a/b`), **profile pictures** (SVG, junk, oversized; pictures of non-contacts) | defended |
| Peer TCP before the handshake | every session message type (with and without a fake ENCRYPTED flag), malformed/short/unknown frames, hash/key mismatch, pinned-key mismatch, blocked peer, connection cap, handshake deadline | defended |
| Untrusted but valid identity | file offers, call signals, group text | no side effects; one contact request |
| Malicious verified contact: files | names with `../`, absolute, `..\`, NUL; chunk replay onto the sender's own file; offset past the size; hash mismatch | defended |
| **Groups** | forged author signature; replayed message; replay with changed text; a member (not the owner) relaying someone else's message; group update from a member, and with an old version | defended |
| **Direct UDP transport** | empty, short, random, wrong-version packets; unknown connection ids; a real connection id with a bad tag; replay of a captured packet | dropped silently, no reply, no new connection, the real connection keeps working, no duplicate delivery |
| **Folder sync** | index entries with `../`, absolute, drive letters, backslashes, NUL, the `.airgap-sync` folder, 2000-char names; symlinks in the folder (files and folders pointing outside); `get` through a symlinked folder; writing an incoming file through a symlink; another contact fetching from a folder synced with someone else | defended |
| **Lode archives** | an archive bomb (13 KB → 128 MB here; far higher ratios are possible); unpacking next to an existing folder | **the bomb was a finding (fixed)**; never overwrites |
| **Call signalling** | call, group-call invitation and group-call join offers from a contact who isn't verified | never ring; the caller is told `not_verified` |
| UDP discovery | bad signatures, non-JSON, address redirect, replayed announce, oversized datagrams, announce flood | defended |
| Pairing cards | tampered, malformed, oversized, own identity, token reuse/expiry | defended |
| Local call relay (TURN) | allocation without credentials, packets from non-local addresses, forwarding to anyone but the call's peer | defended |
| UDP lane for call media (0.19.0) | a contact naming another address to dial (only the IP its TCP connection comes from is used; only the port is theirs), a flood of lane offers (one answer per 5 s), packets with another key | defended (tests/test_media_lane.py) |
| Updates (0.19.0) | an APK that doesn't match the signed checksums, checksums signed with another key, an oversized download | refused before the installer opens (tests/test_updates.py); Android then checks the APK's signing key |

INFO rows (by design): the TURN relay answers BINDING to any local source, which
only reflects to the device itself. Outbound dialling through the API needs the
token. Paths inside Lode archives are checked by Lode itself (see below), and
the group-call join check runs in the page (see below).

## Findings in this review (0.18.3–0.18.7)

1. **Lode archive bomb (medium, fixed in 0.18.7).** A received folder archive is
   unpacked automatically, and a few KB of `.lode` can unpack to gigabytes. A
   verified contact could fill the disk. The unpacked size is now read with
   `lode info` first. If it plus 512 MB doesn't fit in the free space, nothing
   is written and the `.lode` is kept.
2. **Group-call join without the creator (low, fixed in 0.18.7).** People in a
   group call accepted a connection from any verified contact who sent the
   call's id. They now accept only people on the creator's list (a newcomer's
   offer waits up to 8 s for the creator's updated list).
3. **No periodic re-keying (low, fixed in 0.18.7).** A session kept one key for
   as long as the connection lasted, which can be days. The keys are now
   replaced after an hour or 64 GiB, with a new hybrid handshake. Messages
   sealed just before a re-key still open, for 30 s, under the previous key
   (they used to be dropped silently, on every re-key and path change).
   Nothing is ever sealed with an old key, and no nonce is reused.
4. **ML-DSA on Android wasn't constant-time (fixed in 0.18.8).** Android
   used pure-Python ML-DSA, and every handshake signs with the long-term
   ML-DSA key: contacts, and strangers on the same LAN (20 handshakes a
   minute), could collect timing samples. The APK now carries
   `libairgap_pq.so`, built from mldsa-native and mlkem-native (constant-time
   C, `native/airgap_pq/VENDOR.md`). It must derive the known FIPS 204 key
   from a fixed seed before it's used; otherwise the app falls back to pure
   Python. *Settings → Privacy* and the log say which implementation is in
   use.
5. **A verification hint in the session (by design, 0.18.3).** Each side tells
   the other whether it has verified them. A contact who lies gains nothing:
   files and calls are still refused unless the receiver verified the sender
   itself.
6. **Unsigned release checksums (fixed in 0.18.7, needs the secret).**
   `SHA256SUMS` is now signed (minisign) and checked by `install.sh`. See
   `docs/CODE_SIGNING.md`.

## What remains (by design)

- **What contacts and networks learn:**
  - Contacts learn your IP address when you connect directly (that's how a
    direct connection works).
  - Your Wi-Fi/LAN sees your signed discovery announces if you press *Announce*.
  - Anyone on the path sees IPs, timing and volume, never content.
- **Received files** sit unencrypted in the incoming folder so other apps can
  open them. Keys, contacts, chats and settings are encrypted at rest.
- **Groups:** the owner forwards messages to members who aren't each other's
  contacts, so the owner sees who writes when (never the content of messages
  it didn't receive itself), and members are cut off while the owner is
  offline (proposal: `docs/design/GROUPS_WITHOUT_OWNER.md`).
- **The direct UDP transport** keeps its own per-connection keys (from the
  punch exchange) under the session encryption. They're replaced with each new
  connection, not periodically.
- **Lode** must refuse `..`, absolute paths and symlink escapes itself. It does,
  with `openat(O_NOFOLLOW)` path walking, fuzzed upstream. The Lode CLI can't
  write such archives, so the harness doesn't craft them.
- **The group-call join check** runs in the page (`calls.js`). It's covered by
  review, not by the Python harness.

## What deserves an outside review

In order of value:

1. **The hybrid handshake and session crypto** (`core/protocol/crypto.py`,
   `pq.py`, `connect.py`):
   - the transcript binding of the ML-KEM ciphertext and both signatures;
   - downgrade resistance;
   - the re-key and previous-key grace logic;
   - the replay windows across a re-key.
2. **The direct UDP transport** (`transports/udp.py`): its own AEAD framing,
   packet numbers as nonces, the replay window, connection migration, and
   unauthenticated punch handling. It's custom, and on the internet-facing
   side.
3. **Folder sync** (`core/messaging/sync.py`): version vectors, conflict
   handling, symlink and junction checks on Windows (`_is_junction`), and the
   owner relaying other members' changes.
4. **The Android app:**
   - the JS bridge's exposed methods;
   - the Keystore-backed data key;
   - Chaquopy's bundled `cryptography` 42.0.8;
   - the planned native PQ library (once built).
5. **The desktop wrapper:** Electron's permission handlers (media,
   display-capture), `setDisplayMediaRequestHandler`, the relaunch path, and
   the preload bridge.
6. **The local call relay** (`core/messaging/turn.py`): a minimal TURN server
   on 127.0.0.1 that forwards into the session, and the UDP lane for call
   media on LAN/VPN links (`core/messaging/media_lane.py`).
7. **Updates** (`core/updates.py`): the signature check on `SHA256SUMS` and
   the hand-off of the verified APK to Android's installer.
