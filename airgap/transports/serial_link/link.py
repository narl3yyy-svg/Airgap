"""The link itself: its state, starting and stopping, and the receive parser."""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
import zlib
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable

from airgap.transports.serial_link.framing import (
    ACK_HDR,
    ACK_RATE,
    CRC,
    CRC16,
    DATA_HDR,
    FRAG_BIG,
    K_ACK,
    K_DATA,
    K_DATA_LAST,
    K_DATA_NOACK,
    K_DATAGRAM,
    K_DATAGRAM_SHORT,
    MAGIC,
    MAX_DATAGRAM,
    MAX_PARTS,
    SHORT_HDR,
    SHORT_MARK,
)
from airgap.transports.serial_link.reliable import (
    ReliableMixin,
    _Incoming,
    _Outgoing,
    _Sending,
)
from airgap.transports.serial_link.stats import LinkStats
from airgap.transports.serial_link.timing import (
    MIN_RATE,
    RATE_SAMPLES,
    SLOT_PERIOD,
    SLOT_TIMEOUT,
)
from airgap.transports.serial_link.voice import VoiceMixin


class SerialLink(ReliableMixin, VoiceMixin):
    """Reliable messages over ``write`` (raw bytes to the line); feed
    received bytes to :meth:`feed`; complete messages go to ``deliver``."""

    def __init__(
        self,
        write: Callable[[bytes], Awaitable[None]],
        deliver: Callable[[bytes], Awaitable[None]],
        baudrate: int,
    ) -> None:
        self._write: Callable[[bytes], Awaitable[None]] = write
        self._deliver: Callable[[bytes], Awaitable[None]] = deliver
        self.max_rate: float = max(MIN_RATE, baudrate / 10)  # 10 bits per byte on the line
        self.stats: LinkStats = LinkStats(rate=self.max_rate, rtt=0.5)
        self._rate_samples: deque[float] = deque(maxlen=RATE_SAMPLES)
        # The rate the other side's turns arrived at: the same air carries
        # ours, so it stands in until our own turns were measured.
        self._heard_rates: deque[float] = deque(maxlen=RATE_SAMPLES)
        self._heard_recent: deque[tuple[float, int]] = deque()  # datagrams in: (when, size)
        self._heard_bytes: int = 0
        self._pace_turn: int = 0
        self._buf: bytearray = bytearray()
        self._urgent: deque[_Outgoing] = deque()
        self._bulk: deque[_Outgoing] = deque()
        self._urgent_ready: asyncio.Event = asyncio.Event()
        self._bulk_ready: asyncio.Event = asyncio.Event()
        self._bulk_room: asyncio.Event = asyncio.Event()
        self._bulk_room.set()
        self._queued_seq: int = 0
        # tag -> last seq a cancel covers: older messages with the tag are dropped,
        # newer ones (the same file resent or resumed) go out.
        self._cancelled: OrderedDict[str, int] = OrderedDict()
        # Waiting datagrams, (queued at, packet): voice, and what rides along.
        self._datagrams: deque[tuple[float, bytes]] = deque()
        self._datagrams_low: deque[tuple[float, bytes]] = deque()
        self._datagram_ready: asyncio.Event = asyncio.Event()
        self._datagram_at: float = 0.0  # monotonic time a datagram was last queued
        self._line_free: float = 0.0  # monotonic time what we wrote will have left the line
        # Their datagrams (see SLOT_BELOW): when the last one arrived, how far
        # apart they come, whether we used the gap after it, and how long
        # without one means they stopped.
        self._peer_dg_at: float = -1e9
        self._peer_dg_period: float = SLOT_PERIOD
        self._dg_period: float = SLOT_PERIOD  # s between voice packets of ours
        self._slot_used: bool = False
        self._slot_timeout: float = SLOT_TIMEOUT[1] * SLOT_PERIOD
        self._peer_dg_times: deque[float] = deque(maxlen=8)
        # monotonic time until which the answer to our turn is awaited
        self._answer_due: float = 0.0
        self._rtt_known: bool = False  # an answer to a turn was timed
        self._turn_at: float = 0.0  # monotonic time of our last turn
        self._tasks: list[asyncio.Task[None]] = []
        self._next_id: int = random.getrandbits(16)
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
        self._write_lock: asyncio.Lock = asyncio.Lock()
        # The line is taken in turns (a burst of packets and the wait for its
        # answer); urgent messages get the next turn before bulk ones.
        self._turn: asyncio.Condition = asyncio.Condition()
        self._turn_busy: bool = False
        self._urgent_waiting: int = 0
        self._heard_at: float = 0.0  # monotonic time any byte last arrived
        # Longest pause seen between the packets of one of the other side's
        # turns (decaying): a radio sends in air packets, and the pauses between
        # them aren't the end of its turn. Our silence before talking must be longer.
        self._burst_gap: float = 0.0
        # The sender's current turn, as we receive it.
        self._rx_turn_first: float = 0.0
        self._rx_turn_last: float = 0.0
        self._rx_turn_bytes: int = 0
        self._rx_turn_first_bytes: int = 0
        self._turn_keys: dict[tuple[int, int], None] = {}  # messages it touched (in order)
        self._answer_timer: asyncio.TimerHandle | None = None
        # Right after answering the other side's turn, the line is ours for a
        # moment (it waits before its next turn): what we have goes out then,
        # without listening first (else the sender's next turn always wins).
        self._floor_until: float = 0.0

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
