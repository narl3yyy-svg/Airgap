"""Calls over a serial radio: what the line can carry, and voice packets
small enough for it.

A voice packet from the browser is 45 to 60 bytes of Opus with a 12-byte RTP
header and a 10-byte SRTP tag. Sent like any other message (10-byte header,
12-byte nonce, 16-byte tag, the two relay ports, a 14-byte radio packet
around it) that is ~60 bytes of overhead on ~55 bytes of voice, 17 times a
second: 2.5 KB/s for an 8 kbit/s voice, more than a slow radio carries. The
packets then queue up in the radio, and the call's delay grows to seconds.

So, between two devices that both understand it (``MEDIA_HELLO``, 0.19.7):

- **the line is measured**, and the call is planned for it
  (:func:`call_plan`): the slower the line, the longer the voice packets
  (fewer of them: less overhead) and the lower the voice bitrate. Under
  ``VOICE_MIN_RATE`` there is no call at all; video only from
  ``VIDEO_MIN_RATE`` (a fast cable or bridge);
- **the packet is sealed in the short form** (``CryptoBox.encrypt_short``:
  2 bytes of counter and an 8-byte tag instead of 38 bytes), in a compact
  radio packet (6 bytes instead of 14);
- **the RTP header isn't sent every time**: what never changes in a stream
  (source, payload type, the relay ports) is sent in full a few times a
  second (``T_FULL``), and in between only what changes, in 3 bytes
  (``T_COMP``: the marker bit, 7 bits of the sequence number, 16 bits of the
  timestamp). The receiver rebuilds the header exactly (the browser's SRTP
  check covers it: a header rebuilt wrong is dropped there, and the next full
  packet puts it right). Nothing is acknowledged: a lost packet costs only
  itself.

About 75 bytes on the line for a 60 ms voice packet instead of ~150
(1.25 KB/s), or ~95 bytes for a 120 ms one (0.8 KB/s), which a radio that
gets 2 KB/s across carries with room for the other side's voice.

What else a call sends is kept off a slow line: the packets of a pause
(``_skip_quiet``), and the copies of the browsers' key exchange
(``SETUP_RESEND_AFTER``). The serial link (``transports/serial_link``) sends voice
before everything else, never more than the line carries (what is too old
is dropped, not queued: a call must not fall behind), and holds file data
back while somebody talks.

A packet too big for one radio packet (video, on a line fast enough for it)
is cut into pieces (``T_FRAG``); on a slower line it is dropped here, never
queued behind the voice.

**Losses on the air** (0.20.1). Out in the field a radio loses packets: at
the edge of its range, to interference, and in *fades*, when a hill, a
building or a passing vehicle blocks the path for a moment. A lost voice
packet is a gap the listener hears. Resending it would come too late, so
instead each voice packet can carry a spare copy of the one before it
(``T_BUNDLE``): a packet lost on the air is recovered from the next one, a
packet length later, without waiting for anything. The receiver tells the
sender how many of its packets arrived (``T_REPORT``, once a second, riding
along with what goes back anyway), and
the sender carries a spare when the losses call for it (none on a clean
link), as long as the line has room for them (``SPARE_SHARE``) and they
don't make the voice queue (``QUEUE_HIGH``). Spares cost delay (more bytes
on the air, and the browser keeps more buffer for packets that come a
packet late): they are for links that lose enough to be heard (``SPARE_FROM``).
"""

from __future__ import annotations

import contextlib
import random
import struct
import time
import zlib
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from airgap.core.protocol.crypto import SHORT_OVERHEAD
from airgap.core.protocol.messages import Flags, MessageType
from airgap.transports.serial_link import MAX_DATAGRAM, SLOT_BELOW
from airgap.utils.logging import get_logger
from airgap.utils.tasks import spawn

if TYPE_CHECKING:
    from airgap.core.messaging.backend import MessagingBackend
    from airgap.core.messaging.links import PeerLink
    from airgap.transports.base import TransportPeer

log = get_logger(__name__)

# ── What a line can carry ──

VOICE_MIN_RATE = 1100  # bytes/s: under this, no call (the slowest voice needs ~0.8 KB/s)
VIDEO_MIN_RATE = 30000  # bytes/s (240 kbit/s): under this, voice only
# (line rate from, voice packet ms, Opus bit/s, playback Hz, in-band error correction)
# (60 ms packets from 2.2 KB/s: a radio that gets 2 KB/s across measures up
# to ~2.15 now and then, and with 60 ms packets its voice arrives 0.6 to 0.7 s
# late instead of 0.35 to 0.45 s with 120 ms ones.)
VOICE_TIERS = (
    (6000, 20, 12000, 16000, True),
    (3500, 40, 8000, 16000, True),
    (2200, 60, 6000, 8000, False),
    (VOICE_MIN_RATE, 120, 6000, 8000, False),
)
VIDEO_LINE_SHARE = 0.6  # of the line, for the picture
VIDEO_MAX_BITRATE = 600_000


def call_plan(rate: float) -> dict[str, Any]:
    """The call a serial line carrying ``rate`` bytes a second can hold:
    ``voice`` (None: too slow for any call) and ``video`` (None: voice only)."""
    rate = max(0.0, float(rate))
    voice = None
    for floor, ptime, bitrate, playback, fec in VOICE_TIERS:
        if rate >= floor:
            voice = {"ptime": ptime, "bitrate": bitrate, "playback": playback, "fec": fec}
            break
    video = None
    if rate >= VIDEO_MIN_RATE:
        bitrate = int(min(VIDEO_MAX_BITRATE, rate * 8 * VIDEO_LINE_SHARE))
        small = bitrate < 300_000
        video = {
            "bitrate": bitrate,
            "width": 320 if small else 480,
            "height": 240 if small else 360,
            "fps": 15 if small else 20,
        }
    return {
        "rate": int(rate), "voice": voice, "video": video,
        "voice_min": VOICE_MIN_RATE, "video_min": VIDEO_MIN_RATE,
    }


# ── The compact media packet ──

AAD = b"airgap radio media 1"
HELLO = b"\x01"  # "I take compact media" (0.19.7); a second byte says what more:
CAN_SPARE = 0x01  # bundles with spare copies, and loss reports (0.20.1)
T_RAW, T_FRAG, T_COMP, T_FULL = 0x00, 0x20, 0x40, 0x80
T_BUNDLE, T_REPORT = 0x10, 0x30  # (0.20.1, to a contact whose hello says CAN_SPARE)
# A report: the stream (SSRC), the sequence numbers it covers (after the
# first, up to and including the second), how many of those came, and how
# long they queued on the way (ms over the quickest one lately, in 4 ms steps).
REPORT = struct.Struct(">4sHHHB")
REPORT_EVERY = 1.0  # s between reports while voice arrives; they ride along with
REPORT_ALONE = 2.0  # media going back anyway, or after this long on their own (on a
# radio that takes turns, every packet of its own costs a turn of the air)
LOSS_WINDOW = 4.0  # s of reports the loss is reckoned over…
LOSS_MIN_PACKETS = 30  # …once at least this many packets were sent in it
# Loss from which a spare copy goes along. One at most: on a 57600 baud radio
# two spares (three times the voice bytes) made the voice queue for half a
# second; one brings back nearly every single lost packet.
SPARE_FROM = 0.08
SPARE_SHARE = 0.75  # of the line that is ours: voice with its spares stays under this
# The spares must not slow the voice down (a radio that spends time on every
# packet fills up with them): when the reports say the voice queues
# QUEUE_HIGH longer than it did without spares, one spare less for
# SPARE_BACKOFF seconds. (Measured against the time without spares: some
# radios' own delay varies by tens of ms.)
QUEUE_HIGH = 0.05
QUEUE_WINDOW = 10.0  # s: the quickest packet of this long is the line's own delay
SPARE_BACKOFF = 8.0
SEEN_MAX = 256  # voice packets remembered (a spare copy of one that came isn't passed on)
PORTS = struct.Struct(">HH")
RTP_HDR = 12
TS_UNIT = 480  # 10 ms at Opus's 48 kHz clock: voice timestamps move in steps of it
CTX_MAX = 16
FULL_FIRST = 3  # a stream's first packets go in full…
SEQ_JUMP_MAX = 16  # a bigger step in the sequence numbers can't be told from 7 bits of it
FULL_EVERY = 1.0  # …and one a second after that (a receiver that missed them catches up)
MAX_INNER = MAX_DATAGRAM - SHORT_OVERHEAD
FRAG_PART = MAX_INNER - 3
FRAG_MAX_PARTS = 15
# While nobody talks (RadioCallsMixin._skip_quiet):
SRTP_TAG = 10
QUIET_BITRATE = 1400  # bit/s: under this a packet holds no speech (Opus needs 6000 for it)
QUIET_MAX = RTP_HDR + 24 + SRTP_TAG  # (no packet bigger than this is looked at)
QUIET_EVERY = 2.0
QUIET_THIN_BELOW = 6000  # bytes/s
SETUP_RESEND_AFTER = 6.0  # s: a copy of a call setup packet goes again only after this
CALL_ACTIVE = 3.0  # s since the last media packet: a call is going on
HELLO_EVERY = 10.0
# The browsers' connection checks (STUN): one every 50 ms from each side
# while a call connects, ~110 bytes each. On a slow radio that is most of the
# line, and on one that sends one way at a time the two sides' checks destroy
# each other on the air: the call never connects. One check a second for each
# pair of addresses is plenty (any answer connects the pair, and later keeps
# it alive); the answers always go.
STUN_PAIR_EVERY = 1.0
STUN_ANY_EVERY = 0.3


def is_rtp(packet: bytes) -> bool:
    """Media (not STUN, DTLS or RTCP), with no extra sources in its header."""
    return (
        len(packet) >= RTP_HDR and packet[0] & 0xC0 == 0x80 and packet[0] & 0x0F == 0
        and not 64 <= packet[1] & 0x7F <= 95
    )


@dataclass
class _Stream:
    """One media stream as both ends remember it."""

    ident: int = 0
    src: int = 0
    dst: int = 0
    first: int = 0  # the header's first byte
    ptype: int = 0  # payload type (7 bits)
    ssrc: bytes = b""
    phase: int = 0  # timestamp modulo TS_UNIT
    seq: int = 0
    ts: int = 0
    fulls: int = 0
    full_at: float = 0.0


@dataclass
class MediaPacker:
    """One direction of one link: packets in, compact packets out (or back)."""

    streams: dict[tuple[int, int, bytes, int, int], _Stream] = field(default_factory=dict)
    by_id: dict[int, _Stream] = field(default_factory=dict)
    next_id: int = 0
    # sending: each stream's last compact packets (spare copies), and the
    # sequence numbers sent (what a loss report is compared with)
    recent: dict[int, deque[bytes]] = field(default_factory=dict)
    sent: dict[bytes, deque[int]] = field(default_factory=dict)
    last_ident: int = -1
    # receiving: voice packets that came (SSRC + sequence number), and per
    # stream [newest sequence number, packets that came first-hand since the
    # last report]
    seen: OrderedDict[bytes, None] = field(default_factory=OrderedDict)
    heard: dict[bytes, list[int]] = field(default_factory=dict)
    # per stream: (when, transit) of packets lately: arrival minus the
    # packet's own timestamp (s); the smallest is the line's own delay
    transit: dict[bytes, deque[tuple[float, float]]] = field(default_factory=dict)

    # sending

    def pack(self, src: int, dst: int, packet: bytes, now: float) -> bytes:
        if not is_rtp(packet):
            return bytes([T_RAW]) + PORTS.pack(src, dst) + packet
        first, ptype, ssrc = packet[0], packet[1] & 0x7F, packet[8:12]
        seq, ts = struct.unpack_from(">HI", packet, 2)
        key = (src, dst, ssrc, first, ptype)
        stream = self.streams.get(key)
        if stream is None:
            stream = self._new_stream(key)
            stream.phase = ts % TS_UNIT
        jump = (seq - stream.seq) & 0xFFFF
        if ts % TS_UNIT != stream.phase or (stream.fulls and not 0 < jump <= SEQ_JUMP_MAX):
            # Not the next packets of the stream as the other side knows it
            # (a restart, or a video clock): in full again.
            stream.phase, stream.fulls = ts % TS_UNIT, 0
        stream.seq = seq
        self.last_ident = stream.ident
        sent = self.sent.setdefault(ssrc, deque(maxlen=SEEN_MAX))
        sent.append(seq)
        if stream.fulls < FULL_FIRST or now - stream.full_at >= FULL_EVERY:
            stream.fulls += 1
            stream.full_at = now
            return bytes([T_FULL | stream.ident]) + PORTS.pack(src, dst) + packet
        head = bytes([T_COMP | stream.ident, (packet[1] & 0x80) | (seq & 0x7F)])
        return head + struct.pack(">H", (ts // TS_UNIT) & 0xFFFF) + packet[RTP_HDR:]

    def with_spares(self, inner: bytes, spares: int) -> bytes:
        """The compact voice packet just made (by :meth:`pack`), with spare
        copies of up to ``spares`` packets of its stream before it."""
        recent = self.recent.setdefault(self.last_ident, deque(maxlen=2))
        items = list(recent)[-spares:] if spares > 0 else []
        recent.append(inner)
        while items and 2 + sum(1 + len(x) for x in [*items, inner]) > MAX_INNER:
            items.pop(0)  # (the oldest spare goes first)
        if not items:
            return inner
        parts = [*items, inner]
        return bytes([T_BUNDLE, len(parts)]) + b"".join(bytes([len(x)]) + x for x in parts)

    @staticmethod
    def attach(inner: bytes, extra: list[bytes]) -> bytes | None:
        """``inner`` with ``extra`` compact packets (reports) in front, as one
        bundle; None if it would be too big for one radio packet."""
        if not extra:
            return inner
        items = [x for x, _own in MediaPacker.unbundle(inner)] if inner[:1] == bytes(
            [T_BUNDLE]) else [inner]
        parts = [*extra, *items]
        if 2 + sum(1 + len(x) for x in parts) > MAX_INNER or len(parts) > 255:
            return None
        return bytes([T_BUNDLE, len(parts)]) + b"".join(bytes([len(x)]) + x for x in parts)

    def read_report(self, report: bytes) -> tuple[int, int, float] | None:
        """From a report: our packets it covers, how many came, and how long
        the voice queued on the way (s). None: not a report of ours."""
        if len(report) != 1 + REPORT.size:
            return None
        ssrc, after, top, came, queue = REPORT.unpack_from(report, 1)
        span = (top - after) & 0xFFFF
        if not 0 < span < 0x8000:
            return None
        sent = sum(1 for seq in self.sent.get(ssrc, ()) if 0 < (seq - after) & 0xFFFF <= span)
        return sent, min(int(came), sent), queue * 0.004

    # receiving

    def note_arrival(self, packet: bytes) -> bool:
        """A voice packet arrived: False if it came already (a spare copy of
        one we have)."""
        key = packet[8:12] + packet[2:4]
        if key in self.seen:
            return False
        self.seen[key] = None
        while len(self.seen) > SEEN_MAX:
            self.seen.popitem(last=False)
        return True

    def count_first_hand(self, packet: bytes, now: float) -> None:
        """A voice packet that came itself, not as a spare (what the loss
        reports count: the spares' job is to hide the losses, not to hide
        them from the sender)."""
        (seq, ts) = struct.unpack_from(">HI", packet, 2)
        transit = self.transit.setdefault(packet[8:12], deque())
        transit.append((now, now - ts / 48000))
        while transit and now - transit[0][0] > QUEUE_WINDOW:
            transit.popleft()
        state = self.heard.get(packet[8:12])
        if state is None:
            if len(self.heard) >= CTX_MAX:
                self.heard.clear()
            # [the last report's newest, the newest since, packets that came]
            state = self.heard[packet[8:12]] = [(seq - 1) & 0xFFFF, (seq - 1) & 0xFFFF, 0]
        if 0 < (seq - state[1]) & 0xFFFF < 0x8000:
            state[1] = seq
        state[2] += 1

    def reports(self) -> list[bytes]:
        """Loss reports for the streams heard since the last ones."""
        out = []
        for ssrc, state in self.heard.items():
            if state[1] != state[0]:
                out.append(bytes([T_REPORT]) + REPORT.pack(
                    ssrc, state[0], state[1], state[2], self._queued(ssrc)))
                state[0], state[2] = state[1], 0
        return out

    def _queued(self, ssrc: bytes) -> int:
        """How long the last packets queued on the way, over the quickest
        lately (in 4 ms steps; the timestamps' clock and ours cancel out)."""
        transit = self.transit.get(ssrc)
        if not transit:
            return 0
        base = min(t for _at, t in transit)
        recent = sorted(t for _at, t in list(transit)[-8:])
        return max(0, min(255, round((recent[len(recent) // 2] - base) / 0.004)))

    @staticmethod
    def unbundle(inner: bytes) -> list[tuple[bytes, bool]]:
        """The compact packets in ``inner``, oldest first, each with whether
        it is the packet's own (not a spare copy)."""
        if not inner or inner[0] != T_BUNDLE:
            return [(inner, True)]
        if len(inner) < 2:
            return []
        out, pos = [], 2
        for _ in range(inner[1]):
            if pos >= len(inner):
                return []
            size = inner[pos]
            item = inner[pos + 1 : pos + 1 + size]
            if len(item) != size or not size:
                return []
            out.append(item)
            pos += 1 + size
        return [(item, i == len(out) - 1) for i, item in enumerate(out)]

    def _new_stream(self, key: tuple[int, int, bytes, int, int]) -> _Stream:
        ident = self.next_id
        self.next_id = (self.next_id + 1) % CTX_MAX
        for old_key, old in list(self.streams.items()):
            if old.ident == ident:
                del self.streams[old_key]
        stream = _Stream(ident=ident, src=key[0], dst=key[1], ssrc=key[2], first=key[3],
                         ptype=key[4])
        self.streams[key] = stream
        return stream

    def unpack(self, inner: bytes) -> tuple[int, int, bytes] | None:
        """(source port, destination port, packet), or None: malformed, or a
        compact packet of a stream whose full packet hasn't arrived yet."""
        if not inner:
            return None
        kind = inner[0]
        if kind == T_RAW or kind & T_FULL:
            if len(inner) < 1 + PORTS.size + 1:
                return None
            src, dst = PORTS.unpack_from(inner, 1)
            packet = inner[1 + PORTS.size:]
            if kind & T_FULL and is_rtp(packet):
                seq, ts = struct.unpack_from(">HI", packet, 2)
                self.by_id[kind & 0x0F] = _Stream(
                    ident=kind & 0x0F, src=src, dst=dst, first=packet[0],
                    ptype=packet[1] & 0x7F, ssrc=packet[8:12], phase=ts % TS_UNIT,
                    seq=seq, ts=ts,
                )
            return src, dst, packet
        if kind & T_COMP:
            stream = self.by_id.get(kind & 0x0F)
            if stream is None or len(inner) < 4:
                return None
            seq = (stream.seq & ~0x7F) | (inner[1] & 0x7F)
            if seq - stream.seq > 64:
                seq -= 128
            elif stream.seq - seq > 64:
                seq += 128
            seq &= 0xFFFF
            (units,) = struct.unpack_from(">H", inner, 2)
            last = stream.ts // TS_UNIT
            step = (last & ~0xFFFF) | units
            if step - last > 0x8000:
                step -= 0x10000
            elif last - step > 0x8000:
                step += 0x10000
            ts = (step * TS_UNIT + stream.phase) & 0xFFFFFFFF
            stream.seq, stream.ts = seq, ts
            header = bytes([stream.first, (inner[1] & 0x80) | stream.ptype])
            header += struct.pack(">HI", seq, ts) + stream.ssrc
            return stream.src, stream.dst, header + inner[4:]
        return None


class RadioCallsMixin:
    """Call media on a serial link: the plan, the compact packets, the pieces."""

    def _init_radio_calls(self: MessagingBackend) -> None:
        self._media_at: dict[str, float] = {}  # hash -> last call media, either way
        self._radio_frag_id = 0
        self._radio_frags: dict[tuple[str, int], tuple[float, list[bytes | None]]] = {}
        self.radio_media_dropped = 0

    # ── What this link carries ──

    def radio_rate(self: MessagingBackend) -> float:
        """Bytes a second our radio gets across (measured), 0 with no radio."""
        transport = self.serial_transport
        rate = getattr(transport, "line_rate", None)
        return float(rate()) if transport is not None and rate is not None else 0.0

    def call_link_plan(self: MessagingBackend, hash_id: str) -> dict[str, Any]:
        """How a call with this contact has to be made right now: ``narrow``
        (over a serial radio) and, then, what the radio carries; and the
        ``path`` ("lan": the same Wi-Fi, LAN or VPN; "internet"; "serial"),
        which sets how much a shared screen may send."""
        link = self.data_link(hash_id)
        if not link:
            return {"narrow": False, "path": "internet"}
        if link.transport != "serial":
            return {"narrow": False,
                    "path": "internet" if self._link_over_internet(link) else "lan"}
        return {"narrow": True, "radio": call_plan(self.radio_rate()), "path": "serial"}

    def call_active(self: MessagingBackend, hash_id: str) -> bool:
        """Call media went to or came from this contact a moment ago."""
        return time.monotonic() - self._media_at.get(hash_id, -CALL_ACTIVE) < CALL_ACTIVE

    # ── "I understand compact media" ──

    def radio_media_hello(self: MessagingBackend, link: PeerLink) -> None:
        """Tell a contact on the radio that we take compact media (0.19.7);
        it answers with its own. Older versions ignore it."""
        if link.transport != "serial" or not link.handshake_complete:
            return
        now = time.monotonic()
        if now - link.scratch.get("media_hello_at", -HELLO_EVERY) < HELLO_EVERY:
            return
        link.scratch["media_hello_at"] = now

        async def send() -> None:
            try:
                packet = self._seal(link, MessageType.MEDIA_HELLO, HELLO + bytes([CAN_SPARE]))
                await self._send_raw(link.transport_peer_id, link.transport, packet)
            except (KeyError, OSError, ConnectionError, RuntimeError) as exc:
                link.scratch.pop("media_hello_at", None)
                log.debug("Media hello to %s not sent: %s", link.hash_id[:8], exc)

        spawn(send())

    def _handle_media_hello(self: MessagingBackend, link: PeerLink, body: bytes) -> None:
        if body[:1] != HELLO:
            return
        if not link.scratch.get("compact_media"):
            log.debug("%s takes compact call media", link.hash_id[:8])
        link.scratch["compact_media"] = True
        link.scratch["media_spares"] = len(body) > 1 and bool(body[1] & CAN_SPARE)
        self.radio_media_hello(link)  # (ours, unless it went out a moment ago)

    def compact_media(self: MessagingBackend, link: PeerLink) -> bool:
        return link.transport == "serial" and bool(link.scratch.get("compact_media"))

    def _spares(self: MessagingBackend, link: PeerLink, size: int) -> int:
        """How many spare copies this voice packet carries: as many as the
        reported losses call for, as long as the line has room for them."""
        now = time.monotonic()
        sizes: deque[tuple[float, int]] = link.scratch.setdefault("media_sizes", deque())
        sizes.append((now, size + SHORT_OVERHEAD + 6))  # (sealed, in a short radio packet)
        while sizes and now - sizes[0][0] > 1.0:
            sizes.popleft()
        loss = float(link.scratch.get("media_loss", 0.0))
        want = 1 if loss >= SPARE_FROM else 0
        if now < link.scratch.get("spare_cap_until", 0.0):
            want = min(want, int(link.scratch.get("spare_cap", 0)))
        serial = self.serial_transport
        room = SPARE_SHARE * serial.our_share() if serial is not None else 0.0
        rate = sum(n for _t, n in sizes)  # (bytes of our voice in the last second)
        while want and rate * (1 + want) > room:
            want -= 1
        link.scratch["spare_count"] = want
        return want

    def _note_loss_report(self: MessagingBackend, link: PeerLink, report: bytes) -> None:
        """A report from the listener: the losses over the last few seconds,
        and fewer spares for a while if the voice queues."""
        packer = link.scratch.get("media_tx")
        got = packer.read_report(report) if packer is not None else None
        if got is None:
            return
        sent, came, queue = got
        now = time.monotonic()
        window: deque[tuple[float, int, int]] = link.scratch.setdefault("media_reports", deque())
        window.append((now, sent, came))
        while window and now - window[0][0] > LOSS_WINDOW:
            window.popleft()
        total = sum(n for _t, n, _c in window)
        if total >= LOSS_MIN_PACKETS:
            link.scratch["media_loss"] = 1.0 - sum(c for _t, _n, c in window) / total
        count = int(link.scratch.get("spare_count", 0))
        without: deque[float] = link.scratch.setdefault("queue_without", deque(maxlen=20))
        if count == 0:
            without.append(queue)
            link.scratch["queue_high"] = 0
            return
        if not without:
            return
        base = sorted(without)[len(without) // 2]
        high = int(link.scratch.get("queue_high", 0)) + 1 if queue > base + QUEUE_HIGH else 0
        link.scratch["queue_high"] = high
        if high >= 2 and now >= link.scratch.get("spare_hold", 0.0):
            link.scratch["spare_cap"] = count - 1
            link.scratch["spare_hold"] = now + SPARE_BACKOFF / 2  # (then look again)
            link.scratch["spare_cap_until"] = now + SPARE_BACKOFF

    def _report_losses(self: MessagingBackend, link: PeerLink, packer: MediaPacker) -> None:
        """Once a second: how many of the sender's voice packets came. The
        report waits for the next media packet going back (_with_reports);
        only if none goes for REPORT_ALONE does it go on its own."""
        now = time.monotonic()
        if not link.scratch.get("media_spares"):
            return
        if now - link.scratch.get("report_at", 0.0) >= REPORT_EVERY:
            link.scratch["report_at"] = now
            reports = packer.reports()
            if reports:
                link.scratch["reports_out"] = reports
                link.scratch.setdefault("reports_since", now)
        pending = link.scratch.get("reports_out")
        serial = self.serial_transport
        if pending and serial is not None and now - link.scratch["reports_since"] >= REPORT_ALONE:
            for report in link.scratch.pop("reports_out"):
                serial.send_datagram(
                    link.transport_peer_id, link.crypto.encrypt_short(report, AAD),
                    short=True, low=True,
                )
            link.scratch.pop("reports_since", None)

    @staticmethod
    def _with_reports(link: PeerLink, inner: bytes) -> bytes:
        """A media packet going back, with the reports waiting (if they fit)."""
        pending = link.scratch.get("reports_out")
        if not pending:
            return inner
        joined = MediaPacker.attach(inner, pending)
        if joined is None:
            return inner
        link.scratch.pop("reports_out", None)
        link.scratch.pop("reports_since", None)
        return joined

    # ── Call setup messages: smaller on the radio ──

    def _pack_call_signal(self: MessagingBackend, link: PeerLink, body: bytes) -> tuple[bytes, int]:
        """A call's offer and answer are a few KB of text: seconds on a slow
        radio. Compressed for a contact that reads it (0.19.7)."""
        if self.compact_media(link) and len(body) > 200:
            return zlib.compress(body, 9), Flags.COMPRESSED
        return body, 0

    @staticmethod
    def _unpack_call_signal(body: bytes, flags: int) -> bytes | None:
        if not flags & Flags.COMPRESSED:
            return body
        try:
            inflater = zlib.decompressobj()
            out = inflater.decompress(body, 256 * 1024)
            return None if inflater.unconsumed_tail else out
        except zlib.error:
            return None

    # ── Sending ──

    def _send_radio_media(
        self: MessagingBackend, link: PeerLink, src: int, dst: int, payload: bytes
    ) -> None:
        """One packet of call media to a contact on the radio: as one
        unacknowledged radio packet, at once. Never queued behind anything."""
        serial = self.serial_transport
        if serial is None:
            return
        peer_id = link.transport_peer_id
        voice = is_rtp(payload)
        if voice and len(payload) <= QUIET_MAX and self._skip_quiet(link, payload):
            return
        if payload[:2] == b"\x00\x01" and self._skip_check(link, src, dst):
            return
        try:
            if self.compact_media(link):
                packer = link.scratch.get("media_tx")
                if packer is None:
                    packer = link.scratch["media_tx"] = MediaPacker()
                inner = packer.pack(src, dst, payload, time.monotonic())
                if voice and link.scratch.get("media_spares") and len(inner) <= MAX_INNER:
                    inner = packer.with_spares(inner, self._spares(link, len(inner)))
                if len(inner) <= MAX_INNER:
                    inner = self._with_reports(link, inner)
                    serial.send_datagram(
                        peer_id, link.crypto.encrypt_short(inner, AAD), short=True, low=not voice
                    )
                    return
                if voice:
                    self._send_radio_pieces(link, PORTS.pack(src, dst) + payload)
                    return
            body = PORTS.pack(src, dst) + payload
            packet = self._seal(link, MessageType.CALL_MEDIA, body)
            if serial.send_datagram(peer_id, packet, low=not voice):
                return
            if voice:
                # Video, or voice packets far too big: the line doesn't carry
                # them, and resending them reliably would hold up everything.
                self.radio_media_dropped += 1
                return
            # Call setup (the browsers' key exchange, a few packets of 0.3 to
            # 1.2 KB): reliably, like a message. The browser sends each again
            # after 1, 2, 4… seconds without an answer, and on a slow radio
            # the answer takes longer than that: the copies would fill the
            # line for seconds (the first one is on its way, and arrives).
            shape = (src, dst, payload[0], len(payload))
            sent: dict[tuple[int, int, int, int], float] = link.scratch.setdefault(
                "media_setup", {}
            )
            now = time.monotonic()
            if now - sent.get(shape, -SETUP_RESEND_AFTER) < SETUP_RESEND_AFTER:
                return
            if len(sent) > 32:
                sent.clear()
            sent[shape] = now
            spawn(self._send_raw_quietly(peer_id, link.transport, packet))
        except (KeyError, OSError, ConnectionError, RuntimeError):
            pass  # media is loss-tolerant; the call recovers or ends

    def _skip_quiet(self: MessagingBackend, link: PeerLink, payload: bytes) -> bool:
        """A voice packet a slow line doesn't need to carry: while nobody
        talks the browser still sends (empty packets and updates of the
        background noise, ~250 bytes a second on the line together). The
        first one of a pause goes, and one now and then; the listener's
        browser fills the pause itself either way."""
        now = time.monotonic()
        streams: dict[bytes, list[float]] = link.scratch.setdefault("media_quiet", {})
        if len(streams) > CTX_MAX:
            streams.clear()
        seq, ts = struct.unpack_from(">HI", payload, 2)
        # [last sequence number, last timestamp, packet length (s), last quiet one sent,
        #  quiet packets in a row]
        state = streams.setdefault(payload[8:12], [seq - 1, ts, 0.02, 0.0, 0])
        if (seq - int(state[0])) & 0xFFFF == 1:
            span = ((ts - int(state[1])) & 0xFFFFFFFF) / 48000
            if 0.0025 <= span <= 0.12:
                state[2] = span
        state[0], state[1] = seq, ts
        size = len(payload) - RTP_HDR - SRTP_TAG
        if size * 8 >= QUIET_BITRATE * state[2] and size > 2:
            state[4] = 0
            return False  # (somebody talking)
        state[4] += 1
        if state[4] == 1 or now - state[3] >= QUIET_EVERY:
            state[3] = now
            return False
        return self.radio_rate() < QUIET_THIN_BELOW

    def _skip_check(self: MessagingBackend, link: PeerLink, src: int, dst: int) -> bool:
        """A connection check a slow radio doesn't need to carry (see
        ``STUN_PAIR_EVERY``)."""
        if self.radio_rate() >= SLOT_BELOW:
            return False
        now = time.monotonic()
        sent: dict[tuple[int, int] | None, float] = link.scratch.setdefault("media_checks", {})
        if len(sent) > 64:
            sent.clear()
        if (
            now - sent.get((src, dst), -STUN_PAIR_EVERY) < STUN_PAIR_EVERY
            or now - sent.get(None, -STUN_ANY_EVERY) < STUN_ANY_EVERY
        ):
            return True
        # (not at the same moments as the other side's: see serial_link)
        sent[(src, dst)] = sent[None] = now + random.uniform(-0.2, 0.2)
        return False

    async def _send_raw_quietly(
        self: MessagingBackend, peer_id: str, transport: str, packet: bytes
    ) -> None:
        with contextlib.suppress(KeyError, OSError, ConnectionError, RuntimeError):
            await self._send_raw(peer_id, transport, packet)

    def _send_radio_pieces(self: MessagingBackend, link: PeerLink, body: bytes) -> None:
        """A video packet in pieces, on a line fast enough for video."""
        serial = self.serial_transport
        parts = [body[i : i + FRAG_PART] for i in range(0, len(body), FRAG_PART)]
        if (
            serial is None or len(parts) > FRAG_MAX_PARTS
            or self.radio_rate() < VIDEO_MIN_RATE
        ):
            self.radio_media_dropped += 1
            return
        self._radio_frag_id = (self._radio_frag_id + 1) & 0xFF
        for idx, part in enumerate(parts):
            inner = bytes([T_FRAG, self._radio_frag_id, idx << 4 | len(parts)]) + part
            serial.send_datagram(
                link.transport_peer_id, link.crypto.encrypt_short(inner, AAD), short=True
            )

    # ── Receiving ──

    def _handle_radio_media(self: MessagingBackend, peer: TransportPeer, data: bytes) -> None:
        """A compact media packet from the radio (a short datagram)."""
        link = self.get_link_by_peer_id(peer.peer_id)
        if not link or not link.handshake_complete or link.transport != "serial":
            return
        try:
            inner = link.crypto.decrypt_short(data, AAD)
        except (ValueError, RuntimeError):
            return  # noise, a replay, or not from this session
        link.last_seen = time.monotonic()
        if not link.confirmed:
            spawn(self.confirm_link(link))
        hash_id = link.hash_id
        if not self.is_trusted(hash_id) or self._needs_verification(hash_id) or not inner:
            return
        if inner[0] == T_FRAG:
            body = self._join_radio_pieces(hash_id, inner)
            if body is None or len(body) <= PORTS.size:
                return
            src, dst = PORTS.unpack_from(body)
            packet = body[PORTS.size:]
            self._deliver_radio_media(hash_id, src, dst, packet)
            return
        packer = link.scratch.get("media_rx")
        if packer is None:
            packer = link.scratch["media_rx"] = MediaPacker()
        voice = False
        for item, own in packer.unbundle(inner):
            if item[:1] == bytes([T_REPORT]):
                self._note_loss_report(link, item)
                continue
            got = packer.unpack(item)
            if got is None:
                continue
            src, dst, packet = got
            if is_rtp(packet):
                if not packer.note_arrival(packet):
                    continue  # (a spare copy of one that came)
                if own:
                    packer.count_first_hand(packet, time.monotonic())
                voice = True
            self._deliver_radio_media(hash_id, src, dst, packet)
        if voice:
            self._report_losses(link, packer)

    def _deliver_radio_media(
        self: MessagingBackend, hash_id: str, src: int, dst: int, packet: bytes
    ) -> None:
        self._media_at[hash_id] = time.monotonic()
        if self.call_relay is not None:
            self.call_relay.deliver(hash_id, src, dst, packet)

    def _join_radio_pieces(self: MessagingBackend, hash_id: str, inner: bytes) -> bytes | None:
        if len(inner) < 4:
            return None
        ident, idx, total = inner[1], inner[2] >> 4, inner[2] & 0x0F
        if not 1 < total <= FRAG_MAX_PARTS or idx >= total:
            return None
        now = time.monotonic()
        if len(self._radio_frags) > 64:
            for key, (at, _parts) in list(self._radio_frags.items()):
                if now - at > 1.0:
                    del self._radio_frags[key]
            if len(self._radio_frags) > 64:
                self._radio_frags.clear()
        key = (hash_id, ident)
        at, parts = self._radio_frags.get(key, (now, [None] * total))
        if len(parts) != total or now - at > 1.0:
            at, parts = now, [None] * total  # (the id came round again)
        parts[idx] = inner[3:]
        if any(part is None for part in parts):
            self._radio_frags[key] = (at, parts)
            return None
        self._radio_frags.pop(key, None)
        return b"".join(part for part in parts if part is not None)
