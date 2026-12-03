# Video call benchmark (0.18.9 → 0.19.0)

Real WebRTC video through Airgap's real call path, measured frame by frame.
Run on 2026-12-02. Raw results: [`docs/bench/`](bench/) (one JSON line per run).

## What's measured

`scripts/bench_call/run.py` starts **two Airgap nodes**, pairs them and connects
them, and opens a page in **Electron 44** (the desktop app's own engine). The page
makes a **two-way 1280×720 / 30 fps video call** between the nodes: each side's
browser talks only to its own node's TURN relay, and the nodes carry the media
over their encrypted link, as in the app.

The "camera" on each side is synthetic but camera-like: moving shapes,
gradients, text and per-frame sensor noise (so the encoder has real work to do).
Every frame carries its number, drawn in. The receiving side reads the number
off **every frame it displays**, so:

- **latency** is from the moment a frame is drawn to the moment the other side
  shows it: encoder, packetizer, relay, encryption, network, jitter buffer,
  decoder and compositor (the camera sensor and the screen's own lag aren't
  included);
- **stalls** are gaps of more than 150 ms between displayed frames (a frozen
  picture); **fps** is frames actually shown;
- **PSNR** compares the shown picture with the frame that was sent (the same
  frame, matched by its number), at 320×180: higher is closer to the original.

The link between the two nodes can be made worse, applied to every packet a
node sends (each direction), with no reordering:

| Network | Delay each way | Jitter | Loss | Rate limit |
|---|---|---|---|---|
| clean | — | — | — | — |
| wifi | 15 ms | ±8 ms | 0.5 % | — |
| mobile | 50 ms | ±25 ms | 3 % | — |
| congested | 20 ms | — | 0.5 % | 1.2 Mbit/s, 150 ms queue |

On the ordered stream (TCP) a lost packet isn't lost: it's resent after
TCP's minimum timeout (200 ms + a round trip), and everything behind it waits,
which is what TCP does.

"0.18.9" is exactly what that version did: media inside the TCP session on a
LAN/VPN link, a relay task per packet, browser-default encoder settings.
Machine: Intel Core i5-13600K, Linux 7.0, both nodes and both video ends on it.

## Results (two 30 s runs per row, both directions, averaged)

| Network | Version | Latency median (ms) | Latency 95th % (ms) | Frames shown /s | Stalls per 30 s | Frozen (s per 30 s) | Resolution | PSNR (dB) |
|---|---|---|---|---|---|---|---|---|
| clean | 0.18.9 | 29 | 40 | 29.3 | 0 | 0 | 960×540 | 32.4 |
| clean | **0.19.0** | 40 | 49 | **30.0** | 0 | 0 | **1280×720** | **33.0** |
| wifi | 0.18.9 | 263 | 429 | 22.7 | 48 | 11.9 | 480×270 | 32.2 |
| wifi | **0.19.0** | **42** | **66** | **28.9** | **1** | **0.2** | **1280×720** | **32.9** |
| mobile | 0.18.9 | 384 | 460 | 22.9 | 27 | 7.2 | 480×270 | 31.4 |
| mobile | **0.19.0** | **90** | **119** | **23.6** | **5.5** | **1.6** | **1280×720** | **32.9** |
| congested | 0.18.9 | 263 | 325 | 28.9 | 1 | 0.2 | 480×270 | 31.8 |
| congested | **0.19.0** | **198** | **230** | **29.8** | **0** | **0** | **1280×720** | **32.4** |

On Wi-Fi: **6× lower latency, 48 stalls → 1, and 720p instead of 270p.** On a
perfect link 0.19.0 sends 1.8× the pixels at higher quality for 11 ms more
(VP9 at 720p takes longer to encode and decode than VP8 at 540p).

Reference: plain WebRTC between the two pages with no Airgap in between, clean
link: 24 ms median with browser defaults, 36 ms with the 0.19.0 settings. So
Airgap's relay, encryption and session add **about 4 ms**.

Cost: the two nodes together used 7–12 % of one CPU core (0.18.9: 3–5 %) for
2 × 720p instead of 2 × 270p–540p.

## What changed, and why

1. **A UDP lane for call media on LAN/VPN links** (`core/messaging/media_lane.py`).
   On the same Wi-Fi or a VPN the contacts' session is TCP, and the media went
   inside it: every lost packet held everything behind it for a retransmit
   timeout, and TCP's congestion control fought WebRTC's. That alone was most
   of the difference (phase 1 below). The lane is a separate authenticated,
   encrypted UDP connection keyed inside the session, between the same two
   addresses; older versions ignore the offer and keep the old path.
2. **No task per packet in the relay** (`turn.py`): media is sent straight from
   the socket callback instead of being queued behind whatever else the node
   was doing.
3. **Encoder settings** (`static/call_tuning.js`, used by `calls.js` and by this
   benchmark): VP9 with 3 temporal layers, 2.5 Mbit/s cap, keep the frame rate
   when the link is short, start at 1.5 Mbit/s instead of 300 kbit/s, minimal
   playback buffer, camera content hint "motion", 720p/30 asked from the
   camera. Before, the camera got the browser's defaults (the bitrate cap code
   only ran after a camera switch).

### How the settings were chosen

Phase 1 (new path, browser defaults): the lane and the relay change alone took
Wi-Fi from 661 → 46 ms median and 22 → 0 stalls.

Phase 2, one run each (median ms / stalls / fps):

| | clean | wifi | mobile (3 % loss) |
|---|---|---|---|
| VP9, 3 temporal layers | 73 / 0 / 30 | 57 / 0 / 28.2 | 100 / 8 / 21.1 |
| VP8, 3 temporal layers | 36 / 0 / 30 | 47 / 2 / 27.8 | 823 / 7 / 21.2 |
| H.264 | 67 / 0 / 28.2 | 41 / 3 / 26.8 | 164 / 57 / 16.5 |
| AV1, 3 temporal layers | 98 / 0 / 30 | 43 / 0 / 25.3 | 156 / 84 / 13.0 |
| VP9, 1 layer | | 54 / 0 / 29.3 | 155 / 17 / 26.0 |
| VP9, "balanced" | | 51 / 0 / 29.2 | 235 / 4 / 25.4 |

Phase 3, repeated: a 2.5 Mbit/s cap instead of 4 brought VP9's clean-link
median from 78 to 41 ms (frames queued at the higher rate), with 1–5 stalls on
mobile instead of 1–10. VP8 was slightly faster on a perfect link but froze far
more under loss (14–17 stalls, 15 fps). A phone that can't encode VP9 smoothly
puts the codec its video chip encodes first (Media Capabilities).

## Limits (read before quoting)

- **FaceTime wasn't measured.** It only runs on Apple devices, which weren't
  available here, so there's no head-to-head number, and none is claimed. To
  compare, film both phones' screens showing a millisecond clock with a
  high-speed camera (glass-to-glass latency), on the same Wi-Fi, for both apps.
- The network is emulated on one machine, not a real Wi-Fi or mobile link;
  the camera is synthetic; desktop CPUs encode faster than phones. A phone's
  numbers will be higher; the relative difference should hold.
- PSNR at 320×180 says little about fine detail. Two runs per row is enough to
  see these differences, not to rank results within a few milliseconds.

## Run it yourself

```bash
npm install --prefix /tmp/el electron@44.9.2
export ELECTRON=/tmp/el/node_modules/.bin/electron
python3 scripts/bench_call/run.py --net wifi                           # 0.19.0
python3 scripts/bench_call/run.py --net wifi --profile baseline --relay task-per-packet --no-lane   # 0.18.9
```

A small window opens for the length of the run (the video must be on screen
to be timed).
