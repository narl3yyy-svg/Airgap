"""A reliable link over a serial line or a serial radio modem.

Radio modems (SiK/3DR telemetry radios, LoRa and ESP32 serial bridges) pass
bytes through, but they lose some on the air, drop them when their small
buffer overflows, and are half-duplex: when both ends transmit at once, both
transmissions are lost. A whole Airgap message (the quantum-safe handshake
alone is ~9 KiB) sent in one burst almost never arrives intact. This layer
makes the line reliable:

- every message is cut into small packets (64 bytes on the line, the size
  of one USB packet and of the smallest radio frames), each with a sequence
  number and a CRC-32; corrupt packets are dropped and the stream resyncs on
  the next packet start;
- the receiver answers with a bitmap of the packets it has at the end of
  each of the sender's turns (its last packet asks for the answer; if that
  one is lost, once the sender has gone quiet), and only the missing ones are
  sent again (selective repeat), until the message is complete or
  ``GIVE_UP`` seconds pass;
- turns, with listen before talk: a side sends at most ``WINDOW`` packets,
  then waits for the answer; before a turn it waits while the other side is
  transmitting, so the two don't destroy each other's packets on the air;
- packets are paced at the rate the radio actually delivers (measured from
  the acknowledgements) and the wait for an answer follows the measured round
  trip, so the radio's buffer never overflows and nothing is resent too soon;
- broadcasts (beacons) go out once, unacknowledged: there may be nobody
  listening.

Three lanes share the line:

- **datagrams** (call audio): one packet each, never acknowledged or resent
  (a late voice packet is useless), sent at once between the other packets.
  They never queue up in the adapter or the radio: a datagram is written only
  when what was written before has left the line (at the rate the line
  really carries), and one that waited too long is dropped, so a call's
  delay stays about one packet however slow the radio is. File data waits
  while a call is talking;
- **urgent** messages (chat, confirmations, call setup, pings): ahead of
- **bulk** messages (file data), which only go out when nothing urgent waits.

One reliable message is in flight at a time, so file data is sent in small
pieces: an urgent message waits behind one piece at most. Both ends must speak
this format (Airgap 0.13.5 and later).
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import struct
import time
import zlib
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

MAGIC = b"\x5a\xa6"
K_DATA, K_ACK, K_DATA_NOACK, K_DATA_LAST = 1, 2, 3, 4  # LAST: end of a turn, answer now
K_DATAGRAM = 5  # one packet, unacknowledged (call audio)
# The same with a 4-byte header and a 16-bit checksum (6 bytes around the
# payload instead of 14): on a 2 KB/s radio, 8 bytes a voice packet is 10 %.
# (Its payload is sealed and authenticated by the session; the checksum only
# finds the packet's end.) Airgap 0.19.7 and later.
K_DATAGRAM_SHORT = 6
SHORT_HDR = struct.Struct(">2sBB")  # magic, kind, payload length
CRC16 = struct.Struct(">H")
SHORT_MARK = b"\xe1"  # what a short datagram's payload is delivered with in front
DATA_HDR = struct.Struct(">2sBHHHB")  # magic, kind, message id, index, count, payload length
ACK_HDR = struct.Struct(">2sBHHB")  # magic, kind, message id, count, bitmap length
ACK_RATE = struct.Struct(">H")  # after the bitmap: the rate the turn arrived at (bytes/s)
CRC = struct.Struct(">I")
FRAG = 50  # payload bytes per small packet: 64 bytes on the line with header and CRC
FRAG_BIG = 114  # …and per big one (128 bytes): less overhead while few packets are lost
PACKET = DATA_HDR.size + FRAG + CRC.size
BIG_UNDER_LOSS = 0.04  # big packets while fewer than this share of packets get lost
MAX_PARTS = 1024
MAX_MESSAGE = MAX_PARTS * FRAG
GIVE_UP = 120.0  # a message with no progress this long is dropped (the session retries)
MIN_RATE = 60.0  # bytes/s (the slowest LoRa settings)
ACK_MIN_WAIT, ACK_MAX_WAIT = 0.4, 20.0
RTT_GUESS_MAX = 3.0
FLOOR_TIME = 0.1  # s after answering a turn in which our messages go out at once…
DEFER_MIN = 0.2  # …while the other side waits at least this long before its next file turn
QUIET_MIN = 0.03  # s of silence before we talk (plus a few packet times)
QUIET_MAX_HOLD = 5.0  # never wait longer than this for the other side to finish
TURN_TIME = 1.5  # s of sending per turn: then we wait for the answer and the other side may talk
# File data takes longer turns (less time spent waiting for answers); a chat
# message, call setup or ping that comes up meanwhile cuts such a turn short.
TURN_TIME_BULK = 3.0
TURN_MIN, WINDOW = 8, 255  # packets per turn, at least / at most
RATE_MIN_PACKETS, RATE_MIN_BYTES = 4, 300  # a turn this long says how fast the line is
TURN_MESSAGES, TURN_BYTES = 8, 2048  # small messages that may share a turn
# File pieces on their way together: the packets one still misses go in a turn
# with the next piece's (a turn of their own, for a few packets, would cost a
# whole wait for its answer). The receiver keeps 8 unfinished messages.
BULK_TOGETHER = 3
RESEND_TWICE = 4  # a turn of this few packets, all sent before, carries each twice
# Pace: the rate the receiver saw packets arrive (the radio's real air rate),
# probing a little above it now and then to find out when more fits.
PACE_GAINS = (1.15, 0.9, 0.97, 0.97, 0.97, 0.97, 0.97, 0.97)
RATE_SAMPLES = len(PACE_GAINS)
# Losses at the end of a turn shorter than this aren't taken for an
# overfilled radio (on one without its own medium access they are mostly
# collisions with the other side's packets: slowing down doesn't help).
TAIL_MIN_PACKETS = 24
RATE_SURE_PACKETS = 16  # a shorter turn's rate can't raise what we take the line to carry
BATCH = 8  # packets per write at most (each write is a USB transfer)…
BATCH_TIME = 0.12  # …and about this much air time: a radio's small buffer isn't flooded
QUEUE_MAX = 256
MAX_DATAGRAM = 255  # payload bytes of a datagram packet (one-byte length)
# Datagrams wait at most this long, and no more of them than the line carries
# in that time: older ones are dropped (they'd be stale).
DATAGRAM_MAX_WAIT = 0.2
DATAGRAM_BACKLOG = 0.03  # s of earlier bytes still on the line when a datagram is written
VOICE_HOLDS_BULK = 0.4  # s after a datagram: file data waits (a call is talking)…
VOICE_HOLD_MAX = 3.0  # …this long at most before it takes one (short) turn anyway
# What rides along with the voice (the call's keep-alives and reports) goes
# when no voice is waiting, and may wait longer for that.
DATAGRAM_LOW_MAX_WAIT = 1.0
SMALL_PACKET_SHARE = 0.8
SHARED_AIR_BELOW = 0.6  # of the serial line's speed: slower than that is a radio's air
# Taking turns with voice. A radio this slow may send one way at a time with
# nothing in it that keeps two transmissions apart (LoRa bridges): two
# packets on the air at once are both lost, and a radio only knows the other
# one sends once a whole packet has arrived. So while the other side sends
# voice, ours goes right after one of its packets has arrived (the air is
# free until its next one), not at any moment.
SLOT_BELOW = 12000  # bytes/s: lines slower than this take turns
SLOT_STREAM = (3, 0.6)  # this many packets of theirs within this many seconds: they talk
SLOT_WINDOW = 0.03  # s after a packet of theirs arrived in which ours goes
SLOT_PERIOD = 0.12  # s between their packets, until measured
SLOT_DENSE = 0.08  # s between their packets or less: a stream voice of ours waits behind
SLOT_PERIOD_MIN, SLOT_PERIOD_MAX = 0.04, 0.25
SLOT_TIMEOUT = (1.3, 2.0)  # periods without a packet of theirs: they stopped (random)
# Nothing heard from them: what a call sends besides voice starts at random
# times (both sides' at the same moments would meet on the air every time).
BLIND_JITTER_LOW = 0.3  # s at most
ANSWER_HOLD = 0.5  # s after a turn of ours: datagrams wait for its answer this long at most
EXCHANGE_IDLE = 1.0  # s without a turn: the message crossing in turns has stalled


@dataclass
class LinkStats:
    bytes_out: int = 0
    bytes_in: int = 0
    packets_in: int = 0
    bad_packets: int = 0  # CRC errors and stretches of garbage
    junk_bytes: int = 0  # bytes that weren't part of any good packet
    resent: int = 0
    messages_out: int = 0
    messages_in: int = 0
    given_up: int = 0
    datagrams_out: int = 0
    datagrams_in: int = 0
    datagrams_dropped: int = 0  # too many waiting: the oldest (stale) went
    last_rx: float = 0.0  # time.time() of the last good packet
    rate: float = 0.0  # current pacing rate, bytes/s
    rtt: float = 0.0  # measured answer time for a round, s
    delivery: float = 0.0  # rate the other side receives our packets at (from its answers)
    loss: float = 0.0  # share of our packets lost (smoothed)

    def to_dict(self) -> dict[str, float | int]:
        return dict(self.__dict__)


@dataclass
class _Incoming:
    count: int
    parts: dict[int, bytes] = field(default_factory=dict)
    last_at: float = 0.0


@dataclass
class _Outgoing:
    message: bytes
    reliable: bool
    tag: str = ""  # bulk messages: what they belong to (cancel_bulk drops them)
    seq: int = 0  # order queued (a cancel drops only what was queued before it)


def _tail_heavy(lost: list[bool]) -> bool:
    """Most of a turn's losses (``lost``: per packet, in sending order) fell in
    its second half: a radio buffer that overflowed, not noise on the air."""
    if len(lost) < TURN_MIN:
        return False
    half = len(lost) // 2
    early, late = sum(lost[:half]), sum(lost[half:])
    return late >= max(3, 0.1 * len(lost)) and late > 3 * early


class _Sending:
    """A reliable message on its way: its packets and what still has to arrive."""

    def __init__(self, item: _Outgoing, msg_id: int, frag: int) -> None:
        self.item = item
        self.msg_id = msg_id
        self.frag = frag
        message = item.message
        self.parts = [message[i : i + frag] for i in range(0, len(message), frag)] or [b""]
        self.count = len(self.parts)
        self.missing = set(range(self.count))
        self.sent_once: set[int] = set()
        self.answer = asyncio.Event()


class SerialLink:
    """Reliable messages over ``write`` (raw bytes to the line); feed
    received bytes to :meth:`feed`; complete messages go to ``deliver``."""

    def __init__(
        self,
        write: Callable[[bytes], Awaitable[None]],
        deliver: Callable[[bytes], Awaitable[None]],
        baudrate: int,
    ) -> None:
        self._write = write
        self._deliver = deliver
        self.max_rate = max(MIN_RATE, baudrate / 10)  # 10 bits per byte on the line
        self.stats = LinkStats(rate=self.max_rate, rtt=0.5)
        self._rate_samples: deque[float] = deque(maxlen=RATE_SAMPLES)
        # The rate the other side's turns arrived at: the same air carries
        # ours, so it stands in until our own turns were measured.
        self._heard_rates: deque[float] = deque(maxlen=RATE_SAMPLES)
        self._heard_recent: deque[tuple[float, int]] = deque()  # datagrams in: (when, size)
        self._heard_bytes = 0
        self._pace_turn = 0
        self._buf = bytearray()
        self._urgent: deque[_Outgoing] = deque()
        self._bulk: deque[_Outgoing] = deque()
        self._urgent_ready = asyncio.Event()
        self._bulk_ready = asyncio.Event()
        self._bulk_room = asyncio.Event()
        self._bulk_room.set()
        self._queued_seq = 0
        # tag -> last seq a cancel covers: older messages with the tag are dropped,
        # newer ones (the same file resent or resumed) go out.
        self._cancelled: OrderedDict[str, int] = OrderedDict()
        # Waiting datagrams, (queued at, packet): voice, and what rides along.
        self._datagrams: deque[tuple[float, bytes]] = deque()
        self._datagrams_low: deque[tuple[float, bytes]] = deque()
        self._datagram_ready = asyncio.Event()
        self._datagram_at = 0.0  # monotonic time a datagram was last queued
        self._line_free = 0.0  # monotonic time what we wrote will have left the line
        # Their datagrams (see SLOT_BELOW): when the last one arrived, how far
        # apart they come, whether we used the gap after it, and how long
        # without one means they stopped.
        self._peer_dg_at = -1e9
        self._peer_dg_period = SLOT_PERIOD
        self._dg_period = SLOT_PERIOD  # s between voice packets of ours
        self._slot_used = False
        self._slot_timeout = SLOT_TIMEOUT[1] * SLOT_PERIOD
        self._peer_dg_times: deque[float] = deque(maxlen=8)
        self._answer_due = 0.0  # monotonic time until which the answer to our turn is awaited
        self._rtt_known = False  # an answer to a turn was timed
        self._turn_at = 0.0  # monotonic time of our last turn
        self._tasks: list[asyncio.Task[None]] = []
        self._next_id = random.getrandbits(16)
        self._acked: dict[int, set[int]] = {}
        self._sending: dict[int, _Sending] = {}  # message id in flight -> the message
        # tag -> bytes of its messages the other side has confirmed so far (live
        # progress of a file piece: the file itself is confirmed once complete)
        self._tag_acked: dict[str, int] = {}
        self._sent_count: dict[int, int] = {}  # message id in flight -> its part count
        self._ack_events: dict[int, asyncio.Event] = {}
        # Partial messages by (id, part count); unacknowledged ones (broadcasts,
        # anyone can send them) apart, so they never push out a real message.
        self._incoming: dict[tuple[int, int], _Incoming] = {}
        self._incoming_noack: dict[tuple[int, int], _Incoming] = {}
        # (id, part count) -> checksum of each part: a packet is a resend of a
        # delivered message only if it matches (not just its visible id).
        self._delivered: OrderedDict[tuple[int, int], list[int]] = OrderedDict()
        self._write_lock = asyncio.Lock()
        # The line is taken in turns (a burst of packets and the wait for its
        # answer); urgent messages get the next turn before bulk ones.
        self._turn = asyncio.Condition()
        self._turn_busy = False
        self._urgent_waiting = 0
        self._heard_at = 0.0  # monotonic time any byte last arrived
        # Longest pause seen between the packets of one of the other side's
        # turns (decaying): a radio sends in air packets, and the pauses between
        # them aren't the end of its turn. Our silence before talking must be longer.
        self._burst_gap = 0.0
        # The sender's current turn, as we receive it.
        self._rx_turn_first = self._rx_turn_last = 0.0
        self._rx_turn_bytes = self._rx_turn_first_bytes = 0
        self._turn_keys: dict[tuple[int, int], None] = {}  # messages it touched (in order)
        self._answer_timer: asyncio.TimerHandle | None = None
        # Right after answering the other side's turn, the line is ours for a
        # moment (it waits before its next turn): what we have goes out then,
        # without listening first (else the sender's next turn always wins).
        self._floor_until = 0.0

    # ── Sending ──

    def start(self) -> None:
        if not self._tasks:
            self._tasks = [
                asyncio.create_task(self._send_loop(self._urgent, self._urgent_ready, True)),
                asyncio.create_task(self._send_loop(self._bulk, self._bulk_ready, False)),
                asyncio.create_task(self._datagram_loop()),
            ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks = []
        if self._answer_timer:
            self._answer_timer.cancel()

    async def send(
        self, message: bytes, *, reliable: bool = True, bulk: bool = False, tag: str = ""
    ) -> None:
        """Queue a message: urgent (default) or ``bulk`` (file data: it goes
        in the turns urgent messages leave, and ``tag`` lets
        :meth:`cancel_bulk` drop it); ``reliable=False``: once, unacknowledged."""
        if len(message) > MAX_MESSAGE:
            raise ValueError(f"message too large for the serial link ({len(message)} bytes)")
        self._queued_seq += 1
        item = _Outgoing(message, reliable, tag, self._queued_seq)
        if bulk:
            while len(self._bulk) >= QUEUE_MAX:  # (the sender's window normally keeps it short)
                self._bulk_room.clear()
                await self._bulk_room.wait()
            self._bulk.append(item)
            self._bulk_ready.set()
        else:
            self._urgent.append(item)
            self._urgent_ready.set()

    def cancel_bulk(self, tag: str) -> int:
        """Drop the bulk messages with ``tag`` queued so far (a cancelled or
        rewound file) and stop resending the one on its way; what is queued
        with the tag afterwards goes out. Returns how many were dropped."""
        kept = [item for item in self._bulk if item.tag != tag]
        dropped = len(self._bulk) - len(kept)
        self._bulk.clear()  # (in place: the bulk sender holds this deque)
        self._bulk.extend(kept)
        self._bulk_room.set()
        self._cancelled[tag] = self._queued_seq
        self._cancelled.move_to_end(tag)
        self._tag_acked.pop(tag, None)
        while len(self._cancelled) > 64:
            self._cancelled.popitem(last=False)
        return dropped

    def tag_delivered(self, tag: str) -> int:
        """Bytes of ``tag``'s messages confirmed since it was queued (or since
        :meth:`cancel_bulk`), including messages still partly on their way."""
        return self._tag_acked.get(tag, 0)

    def forget_tag(self, tag: str) -> None:
        self._tag_acked.pop(tag, None)

    def _is_cancelled(self, item: _Outgoing) -> bool:
        return bool(item.tag) and item.seq <= self._cancelled.get(item.tag, 0)

    def line_rate(self) -> float:
        """Bytes a second the line really carries to the other side: what its
        answers measured (a radio's air rate), else the serial line's speed."""
        if self._rate_samples:
            # (the best of the last turns: one measured while the other side
            # was talking too got only part of the air)
            return max(MIN_RATE, min(self.max_rate, max(self._rate_samples)))
        if self._heard_rates:
            return max(MIN_RATE, min(self.max_rate, max(self._heard_rates)))
        return self.max_rate

    def shared_air(self) -> bool:
        """The line is much slower than the serial port: a radio, and most
        radios this slow send one way at a time. What the other side sends
        then takes the air from us too."""
        return self.line_rate() < SHARED_AIR_BELOW * self.max_rate

    def our_share(self) -> float:
        """Bytes a second of the line that are ours right now. On a shared
        air the other side's voice takes its part: what it used in the last
        second is left to it, up to half the line (it leaves us ours the same
        way, so two people talking at once each get half and neither radio
        fills up; one talking alone gets nearly all of it)."""
        if not self.shared_air():
            return self.line_rate()
        # (a radio sends each small packet with its own preamble and waits
        # between sending and receiving: it carries less in voice packets
        # than in the long turns its rate was measured with)
        rate = self.line_rate() * SMALL_PACKET_SHARE
        now = time.monotonic()
        heard = self._heard_recent
        while heard and now - heard[0][0] > 1.0:
            self._heard_bytes -= heard.popleft()[1]
        return max(rate / 2, rate - self._heard_bytes)

    def _wrote(self, size: int) -> None:
        now = time.monotonic()
        self._line_free = max(now, self._line_free) + size / self.our_share()

    def _heard(self, size: int) -> None:
        """A voice packet came in (see :meth:`our_share`): the air is free
        until their next one."""
        now = time.monotonic()
        self._heard_recent.append((now, size))
        self._heard_bytes += size
        apart = now - self._peer_dg_at
        if 0.015 <= apart <= 2 * SLOT_PERIOD_MAX:
            period = 0.8 * self._peer_dg_period + 0.2 * apart
            self._peer_dg_period = max(SLOT_PERIOD_MIN, min(SLOT_PERIOD_MAX, period))
        self._peer_dg_at = now
        self._peer_dg_times.append(now)
        self._slot_used = False
        self._slot_timeout = random.uniform(*SLOT_TIMEOUT) * self._peer_dg_period
        if self._datagrams or self._datagrams_low:
            self._datagram_ready.set()

    def takes_turns(self) -> bool:
        """A line slow enough to be a radio that sends one way at a time."""
        return self.line_rate() < SLOT_BELOW

    def _exchange_active(self, now: float) -> bool:
        """A reliable message is on its way, either way: the two sides take
        turns (a burst, its answer), and each knows when the other listens."""
        if self._sending and now - self._turn_at < EXCHANGE_IDLE:
            return True
        return bool(self._incoming) and now - self._rx_turn_last < EXCHANGE_IDLE

    async def _flush_datagrams(self) -> None:
        """Our turn or our answer goes out now: what waits of the call goes
        right with it (one transmission; the other side is listening)."""
        if not self.takes_turns() or not (self._datagrams or self._datagrams_low):
            return
        now = time.monotonic()
        packets = []
        for queue, limit in ((self._datagrams, DATAGRAM_MAX_WAIT),
                             (self._datagrams_low, DATAGRAM_LOW_MAX_WAIT)):
            while queue:
                queued, packet = queue.popleft()
                if now - queued > limit:
                    self.stats.datagrams_dropped += 1
                else:
                    packets.append(packet)
        if not packets:
            return
        data = b"".join(packets)
        async with self._write_lock:
            await self._write(data)
        self._wrote(len(data))
        self.stats.bytes_out += len(data)
        self.stats.datagrams_out += len(packets)

    def _peer_talking(self, now: float) -> bool:
        """They are sending voice right now (packet after packet), not just
        one packet now and then."""
        count, within = SLOT_STREAM
        times = self._peer_dg_times
        return (
            now - self._peer_dg_at < self._slot_timeout
            and len(times) >= count and now - times[-count] < within
        )

    def _datagram_hold(self, now: float, low: bool) -> bool:
        """This datagram has to wait for the air. ``low`` (not voice) also
        stays out of the way of messages; voice doesn't wait for those (it
        would be too old afterwards)."""
        if not self.takes_turns():
            return False
        if low and (
            self._rx_turn_bytes  # they are in the middle of a turn (answered at its end)
            or now < self._answer_due  # the answer to our turn is on its way
            # A message is crossing in turns and answers: ours go with our
            # next turn or answer (_flush_datagrams), when they listen.
            or self._exchange_active(now)
        ):
            return True
        if not self._peer_talking(now):
            return False
        if not low:
            # Voice waits only for a stream as dense as ours (theirs then
            # leaves a gap after each packet, soon): behind a packet now and
            # then it would pile up, and it never waits long.
            if self._peer_dg_period > max(SLOT_DENSE, 1.5 * self._dg_period):
                return False
            if self._datagrams and now - self._datagrams[0][0] > 1.5 * self._peer_dg_period:
                return False
        # Right after a packet of theirs (once), else their next one.
        return self._slot_used or now - self._peer_dg_at >= SLOT_WINDOW

    def send_datagram(self, data: bytes, *, short: bool = False, low: bool = False) -> bool:
        """Send ``data`` as one unacknowledged packet, ahead of everything
        else. False if it doesn't fit in one packet. ``short``: the compact
        packet (the other side must be 0.19.7 or later; it gets the payload
        with ``SHORT_MARK`` in front). ``low``: not voice (it goes when no
        voice is waiting)."""
        if len(data) > MAX_DATAGRAM:
            return False
        if short:
            head = SHORT_HDR.pack(MAGIC, K_DATAGRAM_SHORT, len(data)) + data
            packet = head + CRC16.pack(zlib.crc32(head) & 0xFFFF)
        else:
            packet = self._data_packet(K_DATAGRAM, 0, 0, 1, data)
        now = time.monotonic()
        queue = self._datagrams_low if low else self._datagrams
        queue.append((now, packet))
        if not low:
            apart = now - self._datagram_at
            if 0.015 <= apart <= 2 * SLOT_PERIOD_MAX:
                self._dg_period = 0.8 * self._dg_period + 0.2 * apart
        self._datagram_at = now
        # More waiting than the line carries in time: the oldest are stale.
        wait = DATAGRAM_LOW_MAX_WAIT if low else DATAGRAM_MAX_WAIT
        room = max(2 * len(packet), self.our_share() * wait)
        while len(queue) > 1 and sum(len(pkt) for _at, pkt in queue) > room:
            queue.popleft()
            self.stats.datagrams_dropped += 1
        self._datagram_ready.set()
        return True

    def voice_active(self) -> bool:
        """A call is talking right now, either way (file data waits)."""
        return time.monotonic() - max(self._datagram_at, self._peer_dg_at) < VOICE_HOLDS_BULK

    async def _datagram_loop(self) -> None:
        while True:
            await self._datagram_ready.wait()
            self._datagram_ready.clear()
            jittered = False
            while self._datagrams or self._datagrams_low:
                now = time.monotonic()
                for queue, limit in ((self._datagrams, DATAGRAM_MAX_WAIT),
                                     (self._datagrams_low, DATAGRAM_LOW_MAX_WAIT)):
                    while queue and now - queue[0][0] > limit:
                        queue.popleft()  # (waited too long: stale)
                        self.stats.datagrams_dropped += 1
                if not (self._datagrams or self._datagrams_low):
                    break
                # Not into a full line: bytes written now would wait in the
                # adapter and the radio (seconds, on a slow one) while newer
                # voice piles up behind them.
                wait = self._line_free - now - DATAGRAM_BACKLOG
                if wait > 0:
                    await asyncio.sleep(min(wait, 0.02))
                    continue
                voice = bool(self._datagrams) and not self._datagram_hold(now, False)
                low = bool(self._datagrams_low) and not self._datagram_hold(now, True)
                if not (voice or low):
                    await asyncio.sleep(0.004)
                    continue
                turns = self.takes_turns()
                in_slot = turns and self._peer_talking(now)
                if (turns and not voice and not in_slot and not jittered
                        and now - self._peer_dg_at > 1.0):
                    # Nothing heard from them: if they send too, at the same
                    # pace, every packet could meet one of theirs on the air.
                    # (Voice goes at once: its pace is what the listener's
                    # buffer follows.)
                    jittered = True
                    await asyncio.sleep(random.uniform(0, BLIND_JITTER_LOW))
                    continue
                jittered = False
                # In the gap after a packet of theirs: all our voice that
                # waits, in one write (one air packet); else one packet.
                packets = []
                if voice:
                    packets.append(self._datagrams.popleft()[1])
                    while in_slot and self._datagrams:
                        packets.append(self._datagrams.popleft()[1])
                if low and (in_slot or not self._datagrams):
                    packets.append(self._datagrams_low.popleft()[1])
                data = b"".join(packets)
                if in_slot:
                    self._slot_used = True
                try:
                    async with self._write_lock:
                        await self._write(data)
                except Exception:  # noqa: BLE001 - the transport notices a dead line
                    self._datagrams.clear()
                    self._datagrams_low.clear()
                    break
                self._wrote(len(data))
                self.stats.bytes_out += len(data)
                self.stats.datagrams_out += len(packets)

    async def _wait_quiet(self, *, defer: bool = False) -> None:
        """Listen before talk: wait while the other side is transmitting (at
        most about one of its turns), before a turn of ours. ``defer``: a turn
        that can wait (file data) leaves the other side half a round trip more
        to start one of its own after its answer: on a radio without its own
        medium access, what it sends then isn't heard yet when we'd start."""
        if not defer and time.monotonic() < self._floor_until:
            self._floor_until = 0.0  # (once)
            return
        if self.takes_turns():
            # They are sending voice: our turn starts right after one of their
            # packets (the air is free until the next), not on top of one.
            started = time.monotonic()
            while (now := time.monotonic()) - started < 2 * SLOT_PERIOD_MAX:
                if not self._peer_talking(now) or self._rx_turn_bytes:
                    break  # (no voice from them; or a turn of theirs: below)
                if now - self._peer_dg_at < SLOT_WINDOW:
                    self._slot_used = True
                    return
                await asyncio.sleep(0.004)
        gap = jitter = max(QUIET_MIN, 2.5 * PACKET / self.max_rate, 1.5 * self._burst_gap)
        if defer:
            gap += max(DEFER_MIN, min(0.5, self.stats.rtt / 2))
        hold = min(QUIET_MAX_HOLD, 1.5 * TURN_TIME + 4 * PACKET / self.max_rate)  # (one turn)
        deadline = time.monotonic() + hold
        held = False
        while (now := time.monotonic()) < deadline:
            quiet_for = now - self._heard_at
            if quiet_for >= gap:
                break
            held = True
            await asyncio.sleep(gap - quiet_for)
        if held:  # both may have waited for the same silence: don't restart together
            await asyncio.sleep(random.uniform(0, jitter))

    async def _take_turn(self, urgent: bool) -> None:
        async with self._turn:
            if urgent:
                self._urgent_waiting += 1
            try:
                await self._turn.wait_for(
                    lambda: not self._turn_busy and (urgent or not self._urgent_waiting)
                )
            finally:
                if urgent:
                    self._urgent_waiting -= 1
            self._turn_busy = True

    async def _end_turn(self) -> None:
        async with self._turn:
            self._turn_busy = False
            self._turn.notify_all()

    async def _burst(
        self, packets: list[bytes], rate: float = 0.0, *, yield_to_urgent: bool = False
    ) -> int:
        """Write packets in batches (one write per BATCH packets: each write
        costs a USB transfer), paced at ``rate`` (default: the current one).
        ``yield_to_urgent``: stop early when an urgent message waits for the
        line. Returns how many packets went out."""
        rate = rate or self.stats.rate
        size = len(packets[0]) if packets else PACKET
        # At least ~256 bytes a write: a radio that sends what it has after a
        # pause in the serial stream would otherwise send many small air
        # packets, each with its full overhead.
        batch = max(-(-256 // size), min(BATCH, int(rate * BATCH_TIME / size)))
        sent = 0
        for i in range(0, len(packets), batch):
            if yield_to_urgent and sent and (self._urgent_waiting or self.voice_active()):
                break
            data = b"".join(packets[i : i + batch])
            started = time.monotonic()
            async with self._write_lock:
                await self._write(data)
            self._wrote(len(data))
            self.stats.bytes_out += len(data)
            sent += len(packets[i : i + batch])
            pause = len(data) / rate - (time.monotonic() - started)
            if pause > 0:  # (a write that blocked at the line's speed already took its time)
                await asyncio.sleep(pause)
        return sent

    @staticmethod
    def _data_packet(kind: int, msg_id: int, idx: int, count: int, payload: bytes) -> bytes:
        head = DATA_HDR.pack(MAGIC, kind, msg_id, idx, count, len(payload)) + payload
        return head + CRC.pack(zlib.crc32(head))

    async def _send_loop(self, queue: deque[_Outgoing], ready: asyncio.Event, urgent: bool) -> None:
        while True:
            if not queue:
                ready.clear()
                await ready.wait()
                continue
            item = queue.popleft()
            if not urgent:
                self._bulk_room.set()
                if self._is_cancelled(item):
                    continue
            items = [item]
            if urgent and item.reliable:
                # Small messages waiting together go in one turn, answered
                # together: each its own turn would cost a whole wait for an
                # answer (and on a slow radio, a chance to collide).
                size = len(item.message)
                while (
                    queue and queue[0].reliable and len(items) < TURN_MESSAGES
                    and size + len(queue[0].message) <= TURN_BYTES
                ):
                    size += len(queue[0].message)
                    items.append(queue.popleft())
            try:
                await self._send_items(items, urgent)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a write error: the transport notices
                await asyncio.sleep(0.2)

    def _new_id(self) -> int:
        msg_id = self._next_id
        self._next_id = (self._next_id + 1) & 0xFFFF
        return msg_id

    async def _send_items(self, items: list[_Outgoing], urgent: bool) -> None:
        frag = FRAG_BIG if self.stats.loss < BIG_UNDER_LOSS else FRAG
        if not items[0].reliable:  # (a broadcast: once, unacknowledged)
            msg_id, message = self._new_id(), items[0].message
            parts = [message[i : i + frag] for i in range(0, len(message), frag)] or [b""]
            await self._take_turn(urgent)
            try:
                await self._wait_quiet()
                await self._burst([
                    self._data_packet(K_DATA_NOACK, msg_id, idx, len(parts), part)
                    for idx, part in enumerate(parts)
                ])
            finally:
                await self._end_turn()
            self.stats.messages_out += 1
            return
        msgs = [self._begin(item, frag) for item in items]
        started = time.monotonic()
        unanswered = 0
        turn: list[tuple[_Sending, int]] = []
        try:
            while any(m.missing for m in msgs) and time.monotonic() - started < GIVE_UP:
                if not urgent:
                    for m in [m for m in msgs if not m.missing or self._is_cancelled(m.item)]:
                        # (arrived; or its file was cancelled or rewound: the
                        # rest isn't wanted)
                        msgs.remove(m)
                        self._finish(m)
                    self._more_bulk(msgs)
                    if not msgs:
                        return
                if unanswered:
                    # No answer: maybe both sides sent at once (on a radio
                    # without its own medium access, both are lost). A random
                    # wait, longer each time, gets the two out of step.
                    slot = max(0.05, 3 * PACKET / self.stats.rate + self._burst_gap)
                    await asyncio.sleep(random.uniform(0, slot * min(16, 2**unanswered)))
                if not urgent:
                    # A call is talking: file data waits for a pause (at most
                    # a few seconds at a time, so a transfer never stalls).
                    held = time.monotonic()
                    while self.voice_active() and time.monotonic() - held < VOICE_HOLD_MAX:
                        await asyncio.sleep(0.1)
                await self._take_turn(urgent)
                try:
                    await self._wait_quiet(defer=not urgent)
                    if unanswered and turn:
                        # No answer to the last turn: most of it probably got
                        # there (the answer was lost). Its last packet again asks
                        # for the answers, instead of the whole turn once more.
                        turn = [turn[-1]]
                    else:
                        turn = self._turn_of(msgs, msgs[0].frag, bulk=not urgent)
                        if len(turn) <= RESEND_TWICE and all(
                            idx in m.sent_once for m, idx in turn
                        ):
                            # The few packets a message still misses: twice, so
                            # this turn is most likely its last (each further
                            # one costs a wait for its answer).
                            turn = turn + turn
                    pace = self._pace()
                    for m in msgs:
                        m.answer.clear()
                    self._turn_at = time.monotonic()
                    await self._flush_datagrams()
                    sent = await self._burst([
                        self._data_packet(
                            K_DATA_LAST if n == len(turn) - 1 else K_DATA,
                            m.msg_id, idx, m.count, m.parts[idx],
                        )
                        for n, (m, idx) in enumerate(turn)
                    ], pace, yield_to_urgent=not urgent)
                    if sent < len(turn):
                        # Cut short for an urgent message: the last packet sent
                        # once more, as the turn's last, asks for the answer now.
                        turn = turn[:sent]
                        m, idx = turn[-1]
                        await self._burst([self._data_packet(
                            K_DATA_LAST, m.msg_id, idx, m.count, m.parts[idx],
                        )], pace)
                    self.stats.resent += sum(1 for m, idx in turn if idx in m.sent_once)
                    for m, idx in turn:
                        m.sent_once.add(idx)
                    sent_at = time.monotonic()
                    wait = self._answer_wait(unanswered)
                    if not self._rate_samples:
                        # (The radio may be slower than we sent: the turn is
                        # still leaving it.)
                        wait += min(2.0, sum(len(m.parts[idx]) for m, idx in turn) / 1000)
                    self._answer_due = sent_at + min(wait, ANSWER_HOLD)
                    answered = False
                    with contextlib.suppress(TimeoutError):
                        # The answers come together at the end of the turn: the
                        # one for its last packet, then a moment for the others.
                        await asyncio.wait_for(turn[-1][0].answer.wait(), wait)
                        answered = True
                        self._answer_due = 0.0
                        others = {m for m, _idx in turn} - {turn[-1][0]}
                        if others:
                            grace = 0.05 + len(others) * 2 * PACKET / self.max_rate
                            deadline = time.monotonic() + grace
                            for m in others:
                                left = deadline - time.monotonic()
                                if left > 0:
                                    with contextlib.suppress(TimeoutError):
                                        await asyncio.wait_for(m.answer.wait(), left)
                finally:
                    await self._end_turn()
                progress = False
                for m in msgs:
                    before = len(m.missing)
                    m.missing = set(range(m.count)) - self._acked.get(m.msg_id, set())
                    progress = progress or len(m.missing) < before
                if progress:
                    started = time.monotonic()  # (a slow radio isn't given up on)
                unanswered = 0 if answered else unanswered + 1
                lost = [idx in m.missing for m, idx in turn]
                self._adapt(answered, sent_at, got=lost.count(False), sent=len(turn),
                            unanswered=unanswered, tail=_tail_heavy(lost))
        finally:
            for m in msgs:
                self._finish(m)

    def _begin(self, item: _Outgoing, frag: int) -> _Sending:
        m = _Sending(item, self._new_id(), frag)
        self._acked[m.msg_id] = set()
        self._sent_count[m.msg_id] = m.count
        self._ack_events[m.msg_id] = m.answer
        self._sending[m.msg_id] = m
        return m

    def _finish(self, m: _Sending) -> None:
        self._acked.pop(m.msg_id, None)
        self._sent_count.pop(m.msg_id, None)
        self._ack_events.pop(m.msg_id, None)
        self._sending.pop(m.msg_id, None)
        if m.missing:
            self.stats.given_up += 1
        else:
            self.stats.messages_out += 1

    def _turn_packets(self, frag: int, bulk: bool) -> int:
        """Packets in a turn: about TURN_TIME of sending at the current rate
        (TURN_TIME_BULK for file data)."""
        if not self._rate_samples:
            # The radio's rate isn't known yet: a short first turn measures it
            # (a full one at the line's speed would overflow a slower radio).
            return TURN_MIN
        size = DATA_HDR.size + frag + CRC.size
        seconds = TURN_TIME_BULK if bulk else TURN_TIME
        return max(TURN_MIN, min(WINDOW, int(self.stats.rate * seconds / size)))

    def _more_bulk(self, msgs: list[_Sending]) -> None:
        """File pieces waiting join the ones on their way while those don't
        fill a turn (see BULK_TOGETHER)."""
        frag = FRAG_BIG if self.stats.loss < BIG_UNDER_LOSS else FRAG
        room = self._turn_packets(frag, True)
        while (
            self._bulk and len(msgs) < BULK_TOGETHER
            and sum(len(m.missing) for m in msgs) < room
        ):
            item = self._bulk.popleft()
            self._bulk_room.set()
            if not self._is_cancelled(item):
                msgs.append(self._begin(item, frag))

    def _answer_wait(self, unanswered: int) -> float:
        """How long to wait for the answer to a turn. Once answers have been
        timed, not much longer than they take: on a radio that loses one
        packet in six, one turn in three goes unanswered, and each of those
        waits costs this long."""
        rtt = self.stats.rtt
        if not self._rtt_known:
            return min(ACK_MAX_WAIT, max(0.6, 2.0 * rtt + 0.2))
        # (longer each time in a row: the answer may just be slow today)
        return min(ACK_MAX_WAIT, max(ACK_MIN_WAIT, (1.5 * rtt + 0.15) * (1 + 0.5 * unanswered)))

    def _turn_of(
        self, msgs: list[_Sending], frag: int, *, bulk: bool = False
    ) -> list[tuple[_Sending, int]]:
        """The packets of this turn: about TURN_TIME of sending at the current
        rate (TURN_TIME_BULK for file data); a message's rest is split evenly
        over its turns (no short last turn that costs a whole wait for its
        answer)."""
        per_turn = self._turn_packets(frag, bulk)
        waiting = [(m, idx) for m in msgs for idx in sorted(m.missing)]
        turns = -(-len(waiting) // per_turn)
        return waiting[: -(-len(waiting) // turns)]

    def _pace(self) -> float:
        """The rate for the next turn: what the other side measured our packets
        arriving at (the radio's real air rate, below the line's speed when the
        radio is slower), now and then a little above it to see if more fits.
        Pacing at it keeps the radio's buffer from overflowing; losses on a
        noisy air don't slow us down (they don't lower the arrival rate)."""
        s = self.stats
        if self._rate_samples:
            gain = PACE_GAINS[self._pace_turn % len(PACE_GAINS)]
            self._pace_turn += 1
            target = max(self._rate_samples) * gain
            s.rate = max(MIN_RATE, min(self.max_rate, target, s.rate * 1.3))
        elif self._heard_rates:
            # Ours wasn't measured yet: the same air carries theirs.
            s.rate = self.line_rate()
        return s.rate

    def _adapt(
        self, answered: bool, sent_at: float, *, got: int, sent: int, unanswered: int = 0,
        tail: bool = False,
    ) -> None:
        """Learn from the answer to a turn: the round trip (how long to wait
        next time) and how many packets got through (the size of the next
        message's packets)."""
        s = self.stats
        if not answered:  # nothing came back: a lost answer, collisions, or the line is gone
            # (Collisions say nothing about the round trip: until an answer
            # was timed, wait a bit longer each time; after that _answer_wait
            # stretches the wait itself.)
            if not self._rtt_known:
                s.rtt = max(s.rtt, min(RTT_GUESS_MAX, s.rtt * 1.25))
            # (No slower pace: collisions are about timing, not speed, and a
            # radio buffer that overflowed shows as losses at a turn's end.)
            return
        took = time.monotonic() - sent_at
        s.rtt = 0.75 * s.rtt + 0.25 * took if self._rtt_known else took
        self._rtt_known = True
        if sent >= TURN_MIN:  # (a poll or a short message says little about losses)
            lost = 1 - got / sent
            if tail and sent >= TAIL_MIN_PACKETS and self._rate_samples:
                # Lost mostly at the end of the turn: the radio's buffer filled
                # up and overflowed (we were faster than it sends; random losses
                # on the air are spread out). Slow down.
                cut = 1 - min(0.5, lost / 2)
                self._rate_samples = deque(
                    (r * cut for r in self._rate_samples), maxlen=RATE_SAMPLES
                )
            s.loss = 0.8 * s.loss + 0.2 * lost

    def _note_delivery(self, rate: float, packets: int) -> None:
        """The other side's answer says at what rate our turn arrived."""
        if rate <= 0 or packets < RATE_MIN_PACKETS:
            return  # (a few packets say little about the rate)
        if packets < RATE_SURE_PACKETS and self._rate_samples:
            # (a few packets arrive in one or two of the radio's own: too fast)
            rate = min(rate, max(self._rate_samples))
        self._rate_samples.append(min(self.max_rate, rate))
        self.stats.delivery = rate

    # ── Receiving ──

    async def feed(self, data: bytes) -> None:
        if data:
            self._heard_at = time.monotonic()
        self.stats.bytes_in += len(data)
        buf = self._buf
        buf += data
        while True:
            start = buf.find(MAGIC)
            if start < 0:
                drop = max(0, len(buf) - 1)  # (keep a possible half magic)
                self._junk(drop)
                del buf[:drop]
                return
            if start:
                self._junk(start)
                del buf[:start]
            if len(buf) < 3:
                return
            kind = buf[2]
            if kind in (K_DATA, K_DATA_NOACK, K_DATA_LAST, K_DATAGRAM):
                if len(buf) < DATA_HDR.size:
                    return
                _m, _k, msg_id, idx, count, ln = DATA_HDR.unpack_from(buf)
                total = DATA_HDR.size + ln + CRC.size
                limit = MAX_DATAGRAM if kind == K_DATAGRAM else FRAG_BIG
                if ln > limit or not 0 < count <= MAX_PARTS or idx >= count:
                    self._bad(buf)
                    continue
                if len(buf) < total:
                    return
                body = bytes(buf[: total - CRC.size])
                if CRC.unpack_from(buf, total - CRC.size)[0] != zlib.crc32(body):
                    self._bad(buf)
                    continue
                del buf[:total]
                self._good()
                if kind == K_DATAGRAM:
                    self.stats.datagrams_in += 1
                    self._heard(total)
                    if not buf:
                        self._heard_at = 0.0  # (one packet, complete: the air is free)
                    await self._deliver(body[DATA_HDR.size :])
                else:
                    await self._on_data(kind, msg_id, idx, count, body[DATA_HDR.size :])
            elif kind == K_DATAGRAM_SHORT:
                if len(buf) < SHORT_HDR.size:
                    return
                total = SHORT_HDR.size + buf[3] + CRC16.size
                if len(buf) < total:
                    return
                body = bytes(buf[: total - CRC16.size])
                if CRC16.unpack_from(buf, total - CRC16.size)[0] != zlib.crc32(body) & 0xFFFF:
                    self._bad(buf)
                    continue
                del buf[:total]
                self._good()
                self.stats.datagrams_in += 1
                self._heard(total)
                if not buf:
                    self._heard_at = 0.0  # (one packet, complete: the air is free)
                await self._deliver(SHORT_MARK + body[SHORT_HDR.size :])
            elif kind == K_ACK:
                if len(buf) < ACK_HDR.size:
                    return
                _m, _k, msg_id, count, blen = ACK_HDR.unpack_from(buf)
                total = ACK_HDR.size + blen + ACK_RATE.size + CRC.size
                if not 0 < count <= MAX_PARTS or blen != (count + 7) // 8:
                    self._bad(buf)
                    continue
                if len(buf) < total:
                    return
                body = bytes(buf[: total - CRC.size])
                if CRC.unpack_from(buf, total - CRC.size)[0] != zlib.crc32(body):
                    self._bad(buf)
                    continue
                del buf[:total]
                self._good()
                bitmap = body[ACK_HDR.size : ACK_HDR.size + blen]
                (arrived,) = ACK_RATE.unpack_from(body, ACK_HDR.size + blen)
                have = {i for i in range(count) if bitmap[i // 8] >> (i % 8) & 1}
                if msg_id in self._acked and self._sent_count.get(msg_id) == count:
                    # The receiver's whole picture (it keeps what it got): the
                    # latest answer counts, not everything any answer claimed.
                    fresh = have - self._acked[msg_id]
                    new = len(fresh)
                    self._acked[msg_id] = have
                    sending = self._sending.get(msg_id)
                    if sending is not None and sending.item.tag and fresh:
                        tag = sending.item.tag
                        self._tag_acked[tag] = self._tag_acked.get(tag, 0) + sum(
                            len(sending.parts[i]) for i in fresh
                        )
                    self._note_delivery(float(arrived), new)
                    self._ack_events[msg_id].set()
            else:
                self._bad(buf)

    def _junk(self, n: int) -> None:
        if n > 1:
            self.stats.junk_bytes += n

    def _bad(self, buf: bytearray) -> None:
        self.stats.bad_packets += 1
        self.stats.junk_bytes += 1
        del buf[:1]  # resync on the next magic

    def _good(self) -> None:
        self.stats.packets_in += 1
        self.stats.last_rx = time.time()

    async def _on_data(self, kind: int, msg_id: int, idx: int, count: int, payload: bytes) -> None:
        reliable = kind != K_DATA_NOACK
        key = (msg_id, count)
        now = time.monotonic()
        if reliable:
            self._note_turn_packet(now, DATA_HDR.size + len(payload) + CRC.size)
            self._turn_keys[key] = None
        done = self._delivered.get(key) if reliable else None
        if done is not None and done[idx] != zlib.crc32(payload):
            del self._delivered[key]  # same id, other content: a new message (ids wrap)
            done = None
        if done is None:
            table = self._incoming if reliable else self._incoming_noack
            inc = table.get(key)
            if inc is None:
                inc = table[key] = _Incoming(count, last_at=now)
                while len(table) > (8 if reliable else 4):  # abandoned partial messages
                    table.pop(min(table, key=lambda k: table[k].last_at))
            inc.last_at = now
            inc.parts[idx] = payload
            if len(inc.parts) == count:
                table.pop(key, None)
                if reliable:
                    self._delivered[key] = [zlib.crc32(inc.parts[i]) for i in range(count)]
                    while len(self._delivered) > 512:
                        self._delivered.popitem(last=False)
                self.stats.messages_in += 1
                await self._deliver(b"".join(inc.parts[i] for i in range(count)))
        # (else: a resend of something we have: confirmed again with the turn)
        if not reliable:
            return
        if kind == K_DATA_LAST:
            await self._answer_turn()  # the sender waits for it now
        else:
            self._arm_answer()

    def _note_turn_packet(self, now: float, size: int) -> None:
        """Measure the sender's turn: the rate it arrives at, and the pauses
        inside it (a radio sends in air packets: those pauses aren't the end
        of its turn; our silence before talking must be longer)."""
        if self._rx_turn_bytes:
            pause = now - self._rx_turn_last
            # (A longer pause isn't inside a burst: the sender waited for an
            # answer that was lost, and asks again.)
            if pause < max(0.3, 2 * (DATA_HDR.size + FRAG_BIG + CRC.size) / self.line_rate()):
                self._burst_gap = max(pause, 0.95 * self._burst_gap)
            if now - self._rx_turn_first < 0.005:
                # (arrived together with the first one, in the same air packet:
                # it says nothing about the rate)
                self._rx_turn_first_bytes += size
        else:
            self._rx_turn_first, self._rx_turn_first_bytes = now, size
        self._rx_turn_last = now
        self._rx_turn_bytes += size

    def _arm_answer(self) -> None:
        """The sender's last packet of the turn may be lost: answer anyway once
        it has gone quiet for a while (not sooner: an answer sent while it's
        still transmitting would be lost on a half-duplex radio)."""
        if self._answer_timer:
            self._answer_timer.cancel()
        delay = min(3.0, max(0.2, 2.5 * self._burst_gap, 4 * PACKET / self.max_rate))
        self._answer_timer = asyncio.get_running_loop().call_later(
            delay, lambda: asyncio.ensure_future(self._answer_turn())
        )

    async def _answer_turn(self) -> None:
        """At the end of the sender's turn: answer every message it touched
        (back to back), with the rate the turn arrived at."""
        if self._answer_timer:
            self._answer_timer.cancel()
            self._answer_timer = None
        span = self._rx_turn_last - self._rx_turn_first
        rate = (
            (self._rx_turn_bytes - self._rx_turn_first_bytes) / span if span > 0.02 else 0.0
        )
        if rate > 0 and self._rx_turn_bytes >= RATE_MIN_BYTES:
            self._heard_rates.append(rate)
        self._rx_turn_bytes = 0
        keys, self._turn_keys = list(self._turn_keys), {}
        for key in keys:
            await self._send_ack(key, min(0xFFFF, int(rate)))
        if keys:
            with contextlib.suppress(Exception):  # (the transport notices a dead line)
                await self._flush_datagrams()
        if keys:
            self._floor_until = time.monotonic() + FLOOR_TIME

    async def _send_ack(self, key: tuple[int, int], rate: int = 0) -> None:
        msg_id, count = key
        if key in self._delivered:
            have = set(range(count))
        else:
            inc = self._incoming.get(key)
            if inc is None:
                return
            have = set(inc.parts)
        bitmap = bytearray((count + 7) // 8)
        for i in have:
            bitmap[i // 8] |= 1 << (i % 8)
        head = (ACK_HDR.pack(MAGIC, K_ACK, msg_id, count, len(bitmap)) + bytes(bitmap)
                + ACK_RATE.pack(rate or 0))
        packet = head + CRC.pack(zlib.crc32(head))
        try:
            async with self._write_lock:  # (answers aren't paced: they're small)
                await self._write(packet)
            self._wrote(len(packet))
            self.stats.bytes_out += len(packet)
        except Exception:  # noqa: BLE001 - the transport notices a dead line
            return
