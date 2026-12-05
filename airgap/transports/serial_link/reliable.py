"""Reliable messages: turns, answers with a bitmap, resending what's
missing, pacing at the rate the radio delivers; and the receiving side of
the same (collecting a turn's packets, answering at its end)."""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
import zlib
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from airgap.transports.serial_link.framing import (
    ACK_HDR,
    ACK_RATE,
    CRC,
    DATA_HDR,
    FRAG,
    FRAG_BIG,
    K_ACK,
    K_DATA,
    K_DATA_LAST,
    K_DATA_NOACK,
    MAGIC,
    MAX_MESSAGE,
    PACKET,
)
from airgap.transports.serial_link.timing import (
    ACK_AGAIN,
    ACK_MAX_WAIT,
    ACK_MIN_WAIT,
    ANSWER_HOLD,
    BATCH,
    BATCH_TIME,
    BIG_UNDER_LOSS,
    BULK_TOGETHER,
    DEFER_MIN,
    FLOOR_TIME,
    GIVE_UP,
    MIN_RATE,
    PACE_GAINS,
    QUEUE_MAX,
    QUIET_MAX_HOLD,
    QUIET_MIN,
    RATE_MIN_BYTES,
    RATE_MIN_PACKETS,
    RATE_SAMPLES,
    RATE_SURE_PACKETS,
    RESEND_TWICE,
    RTT_GUESS_MAX,
    SLOT_PERIOD_MAX,
    SLOT_WINDOW,
    TAIL_MIN_PACKETS,
    TURN_BYTES,
    TURN_MESSAGES,
    TURN_MIN,
    TURN_TIME,
    TURN_TIME_BULK,
    UNANSWERED_GROWS,
    VOICE_HOLD_MAX,
    WINDOW,
)

if TYPE_CHECKING:
    from airgap.transports.serial_link.link import SerialLink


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


class ReliableMixin:
    """Urgent and bulk messages (see the package docstring)."""

    _answer_timer: asyncio.TimerHandle | None

    async def send(
        self: SerialLink, message: bytes, *, reliable: bool = True, bulk: bool = False,
        tag: str = "",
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

    def cancel_bulk(self: SerialLink, tag: str) -> int:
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

    def tag_delivered(self: SerialLink, tag: str) -> int:
        """Bytes of ``tag``'s messages confirmed since it was queued (or since
        :meth:`cancel_bulk`), including messages still partly on their way."""
        return self._tag_acked.get(tag, 0)

    def forget_tag(self: SerialLink, tag: str) -> None:
        self._tag_acked.pop(tag, None)

    def _is_cancelled(self: SerialLink, item: _Outgoing) -> bool:
        return bool(item.tag) and item.seq <= self._cancelled.get(item.tag, 0)

    async def _wait_quiet(self: SerialLink, *, defer: bool = False) -> None:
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

    async def _take_turn(self: SerialLink, urgent: bool) -> None:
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

    async def _end_turn(self: SerialLink) -> None:
        async with self._turn:
            self._turn_busy = False
            self._turn.notify_all()

    async def _burst(
        self: SerialLink, packets: list[bytes], rate: float = 0.0, *, yield_to_urgent: bool = False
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

    async def _send_loop(
        self: SerialLink, queue: deque[_Outgoing], ready: asyncio.Event, urgent: bool
    ) -> None:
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

    def _new_id(self: SerialLink) -> int:
        msg_id = self._next_id
        self._next_id = (self._next_id + 1) & 0xFFFF
        return msg_id

    async def _send_items(self: SerialLink, items: list[_Outgoing], urgent: bool) -> None:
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
                    spread = 2 ** min(unanswered, UNANSWERED_GROWS)
                    await asyncio.sleep(random.uniform(0, slot * spread))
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

    def _begin(self: SerialLink, item: _Outgoing, frag: int) -> _Sending:
        m = _Sending(item, self._new_id(), frag)
        self._acked[m.msg_id] = set()
        self._sent_count[m.msg_id] = m.count
        self._ack_events[m.msg_id] = m.answer
        self._sending[m.msg_id] = m
        return m

    def _finish(self: SerialLink, m: _Sending) -> None:
        self._acked.pop(m.msg_id, None)
        self._sent_count.pop(m.msg_id, None)
        self._ack_events.pop(m.msg_id, None)
        self._sending.pop(m.msg_id, None)
        if m.missing:
            self.stats.given_up += 1
        else:
            self.stats.messages_out += 1

    def _turn_packets(self: SerialLink, frag: int, bulk: bool) -> int:
        """Packets in a turn: about TURN_TIME of sending at the current rate
        (TURN_TIME_BULK for file data)."""
        if not self._rate_samples:
            # The radio's rate isn't known yet: a short first turn measures it
            # (a full one at the line's speed would overflow a slower radio).
            return TURN_MIN
        size = DATA_HDR.size + frag + CRC.size
        seconds = TURN_TIME_BULK if bulk else TURN_TIME
        return max(TURN_MIN, min(WINDOW, int(self.stats.rate * seconds / size)))

    def _more_bulk(self: SerialLink, msgs: list[_Sending]) -> None:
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

    def _answer_wait(self: SerialLink, unanswered: int) -> float:
        """How long to wait for the answer to a turn. Once answers have been
        timed, not much longer than they take: on a radio that loses one
        packet in six, one turn in three goes unanswered, and each of those
        waits costs this long."""
        rtt = self.stats.rtt
        if not self._rtt_known:
            return min(ACK_MAX_WAIT, max(0.6, 2.0 * rtt + 0.2))
        # (longer each time in a row, a few times: the answer may just be slow today)
        grow = 1 + 0.5 * min(unanswered, UNANSWERED_GROWS)
        return min(ACK_MAX_WAIT, max(ACK_MIN_WAIT, (1.5 * rtt + 0.15) * grow))

    def _turn_of(
        self: SerialLink, msgs: list[_Sending], frag: int, *, bulk: bool = False
    ) -> list[tuple[_Sending, int]]:
        """The packets of this turn: about TURN_TIME of sending at the current
        rate (TURN_TIME_BULK for file data); a message's rest is split evenly
        over its turns (no short last turn that costs a whole wait for its
        answer)."""
        per_turn = self._turn_packets(frag, bulk)
        waiting = [(m, idx) for m in msgs for idx in sorted(m.missing)]
        turns = -(-len(waiting) // per_turn)
        return waiting[: -(-len(waiting) // turns)]

    def _pace(self: SerialLink) -> float:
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
        self: SerialLink, answered: bool, sent_at: float, *, got: int, sent: int,
        unanswered: int = 0, tail: bool = False,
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

    def _note_delivery(self: SerialLink, rate: float, packets: int) -> None:
        """The other side's answer says at what rate our turn arrived."""
        if rate <= 0 or packets < RATE_MIN_PACKETS:
            return  # (a few packets say little about the rate)
        if packets < RATE_SURE_PACKETS and self._rate_samples:
            # (a few packets arrive in one or two of the radio's own: too fast)
            rate = min(rate, max(self._rate_samples))
        self._rate_samples.append(min(self.max_rate, rate))
        self.stats.delivery = rate

    async def _on_data(
        self: SerialLink, kind: int, msg_id: int, idx: int, count: int, payload: bytes
    ) -> None:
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
        if done is not None:
            self._repeats.add(key)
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

    def _note_turn_packet(self: SerialLink, now: float, size: int) -> None:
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

    def _arm_answer(self: SerialLink) -> None:
        """The sender's last packet of the turn may be lost: answer anyway once
        it has gone quiet for a while (not sooner: an answer sent while it's
        still transmitting would be lost on a half-duplex radio)."""
        if self._answer_timer:
            self._answer_timer.cancel()
        delay = min(3.0, max(0.2, 2.5 * self._burst_gap, 4 * PACKET / self.max_rate))
        self._answer_timer = asyncio.get_running_loop().call_later(
            delay, lambda: asyncio.ensure_future(self._answer_turn())
        )

    async def _answer_turn(self: SerialLink) -> None:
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
        keys = list(self._turn_keys)
        self._turn_keys.clear()
        for key in keys:
            await self._send_ack(key, min(0xFFFF, int(rate)))
        again = [key for key in keys if key in self._repeats]
        self._repeats.clear()
        if again:
            # They sent again what we had already confirmed: our answer was
            # lost on the way. Once more a moment later, apart from the first
            # (a lost air packet would take both).
            async def answer_again() -> None:
                await asyncio.sleep(ACK_AGAIN)
                for key in again:
                    await self._send_ack(key)

            asyncio.ensure_future(answer_again())
        if keys:
            with contextlib.suppress(Exception):  # (the transport notices a dead line)
                await self._flush_datagrams()
        if keys:
            self._floor_until = time.monotonic() + FLOOR_TIME

    async def _send_ack(self: SerialLink, key: tuple[int, int], rate: int = 0) -> None:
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
