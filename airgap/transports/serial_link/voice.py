"""The datagram lane: call audio, one packet each, never acknowledged or
resent, never queued behind what the line can't carry in time; and, on a
slow radio, taking turns with the other side's voice."""

from __future__ import annotations

import asyncio
import random
import time
import zlib
from typing import TYPE_CHECKING

from airgap.transports.serial_link.framing import (
    CRC16,
    K_DATAGRAM,
    K_DATAGRAM_SHORT,
    MAGIC,
    MAX_DATAGRAM,
    SHORT_HDR,
)
from airgap.transports.serial_link.timing import (
    BLIND_JITTER_LOW,
    DATAGRAM_BACKLOG,
    DATAGRAM_LOW_MAX_WAIT,
    DATAGRAM_MAX_WAIT,
    EXCHANGE_IDLE,
    SHARED_AIR_BELOW,
    SLOT_BELOW,
    SLOT_DENSE,
    SLOT_PERIOD_MAX,
    SLOT_PERIOD_MIN,
    SLOT_STREAM,
    SLOT_TIMEOUT,
    SLOT_WINDOW,
    SMALL_PACKET_SHARE,
    VOICE_HOLDS_BULK,
)

if TYPE_CHECKING:
    from airgap.transports.serial_link.link import SerialLink


class VoiceMixin:
    """Datagrams (see the package docstring)."""

    def shared_air(self: SerialLink) -> bool:
        """The line is much slower than the serial port: a radio, and most
        radios this slow send one way at a time. What the other side sends
        then takes the air from us too."""
        return self.line_rate() < SHARED_AIR_BELOW * self.max_rate

    def our_share(self: SerialLink) -> float:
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

    def _wrote(self: SerialLink, size: int) -> None:
        now = time.monotonic()
        self._line_free = max(now, self._line_free) + size / self.our_share()

    def _heard(self: SerialLink, size: int) -> None:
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

    def takes_turns(self: SerialLink) -> bool:
        """A line slow enough to be a radio that sends one way at a time."""
        return self.line_rate() < SLOT_BELOW

    def _exchange_active(self: SerialLink, now: float) -> bool:
        """A reliable message is on its way, either way: the two sides take
        turns (a burst, its answer), and each knows when the other listens."""
        if self._sending and now - self._turn_at < EXCHANGE_IDLE:
            return True
        return bool(self._incoming) and now - self._rx_turn_last < EXCHANGE_IDLE

    async def _flush_datagrams(self: SerialLink) -> None:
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

    def _peer_talking(self: SerialLink, now: float) -> bool:
        """They are sending voice right now (packet after packet), not just
        one packet now and then."""
        count, within = SLOT_STREAM
        times = self._peer_dg_times
        return (
            now - self._peer_dg_at < self._slot_timeout
            and len(times) >= count and now - times[-count] < within
        )

    def _datagram_hold(self: SerialLink, now: float, low: bool) -> bool:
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

    def send_datagram(
        self: SerialLink, data: bytes, *, short: bool = False, low: bool = False
    ) -> bool:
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

    def voice_active(self: SerialLink) -> bool:
        """A call is talking right now, either way (file data waits)."""
        return time.monotonic() - max(self._datagram_at, self._peer_dg_at) < VOICE_HOLDS_BULK

    async def _datagram_loop(self: SerialLink) -> None:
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
