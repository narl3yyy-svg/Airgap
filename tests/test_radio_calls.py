"""Calls over a serial radio: what a line can carry, and the compact voice
packets (0.19.7)."""

from __future__ import annotations

import asyncio
import os
import struct
import time
from typing import Any

import pytest

import airgap.core  # noqa: F401  (import order: core before transports)
from airgap.core.messaging import radio_calls as rc
from airgap.core.messaging.backend import MessagingBackend
from airgap.core.messaging.radio_calls import MediaPacker, call_plan
from airgap.core.protocol.crypto import SHORT_OVERHEAD, CryptoBox, ReplayError, SessionKeys
from airgap.transports import serial_link
from airgap.transports.serial_link import SHORT_MARK, SerialLink

# ── The plan ──


def test_no_call_on_a_line_too_slow_for_voice() -> None:
    plan = call_plan(900)
    assert plan["voice"] is None and plan["video"] is None
    assert plan["voice_min"] == rc.VOICE_MIN_RATE and plan["video_min"] == rc.VIDEO_MIN_RATE


def test_a_2_kb_line_gets_long_voice_packets_and_no_video() -> None:
    # (a radio that gets 2 KB/s across measures up to ~2.15 KB/s)
    for rate in (1900, 2000, 2160):
        plan = call_plan(rate)
        assert plan["video"] is None
        assert plan["voice"] == {"ptime": 120, "bitrate": 6000, "playback": 8000, "fec": False}
    plan = call_plan(2400)
    assert plan["voice"] == {"ptime": 60, "bitrate": 6000, "playback": 8000, "fec": False}
    # Both directions together fit the line: per packet, the voice (bitrate
    # x time), 12 bytes for the browser's SRTP tag and extensions at most,
    # and what Airgap adds around a compact packet.
    voice = plan["voice"]
    size = voice["bitrate"] / 8 * voice["ptime"] / 1000 + 12 + 4 + SHORT_OVERHEAD + 6
    assert size * 1000 / voice["ptime"] <= 2200 * 0.65


def test_faster_lines_get_shorter_packets_and_better_voice() -> None:
    slow, mid, fast = (call_plan(r)["voice"] for r in (1200, 4000, 8000))
    assert slow["ptime"] > mid["ptime"] > fast["ptime"]
    assert slow["bitrate"] <= mid["bitrate"] < fast["bitrate"]
    for rate in (1100, 1800, 3500, 6000, 29999):
        assert call_plan(rate)["voice"] is not None and call_plan(rate)["video"] is None


def test_video_only_from_the_recommended_line_speed() -> None:
    assert call_plan(rc.VIDEO_MIN_RATE - 1)["video"] is None
    video = call_plan(rc.VIDEO_MIN_RATE)["video"]
    assert video is not None and video["bitrate"] <= rc.VIDEO_MIN_RATE * 8 * rc.VIDEO_LINE_SHARE
    assert (video["width"], video["height"]) == (320, 240)
    assert call_plan(10_000_000)["video"]["bitrate"] == rc.VIDEO_MAX_BITRATE


# ── The compact packet ──


def rtp(seq: int, ts: int, payload: bytes, *, marker: bool = False, ssrc: bytes = b"SSRC",
        ptype: int = 111) -> bytes:
    return bytes([0x80, ptype | (0x80 if marker else 0)]) + struct.pack(">HI", seq, ts) + ssrc \
        + payload


def test_voice_headers_shrink_and_come_back_exactly() -> None:
    tx, rx = MediaPacker(), MediaPacker()
    sizes = []
    for i in range(200):
        packet = rtp(65500 + i & 0xFFFF, (0xFFFF0000 + 77 + i * 2880) & 0xFFFFFFFF,
                     os.urandom(45), marker=i == 0)
        inner = tx.pack(50000, 50001, packet, now=i * 0.06)
        sizes.append(len(inner) - len(packet))
        assert rx.unpack(inner) == (50000, 50001, packet)
    assert sizes[:3] == [5, 5, 5]  # in full (type and the two ports)
    assert sizes.count(-8) > 180  # 4 bytes instead of the 12-byte header
    assert 8 <= sizes.count(5) <= 18  # in full about once a second


def test_lost_packets_and_pauses_dont_break_the_headers() -> None:
    """Packets are lost on the air, and in a pause nothing is sent for
    seconds (the timestamps jump): the next packet is still rebuilt right."""
    tx, rx = MediaPacker(), MediaPacker()
    seq, ts, now = 100, 4800, 0.0
    for i in range(400):
        if i % 50 == 49:  # a pause in the talking
            ts += 48000 * 7
            now += 7.0
        packet = rtp(seq & 0xFFFF, ts & 0xFFFFFFFF, os.urandom(30))
        inner = tx.pack(1, 2, packet, now)
        if i % 3:  # (a third is lost)
            assert rx.unpack(inner) == (1, 2, packet)
        seq, ts, now = seq + 1, ts + 960, now + 0.02


def test_compact_packets_wait_for_the_stream_in_full() -> None:
    tx, rx = MediaPacker(), MediaPacker()
    packets = [rtp(i, i * 960, b"voice") for i in range(1, 80)]
    inners = [tx.pack(1, 2, p, now=i * 0.02) for i, p in enumerate(packets)]
    assert rx.unpack(inners[10]) is None  # (its full packets were lost)
    full = next(i for i in range(11, 80) if inners[i][0] & rc.T_FULL)
    assert rx.unpack(inners[full]) == (1, 2, packets[full])
    assert rx.unpack(inners[full + 1]) == (1, 2, packets[full + 1])


def test_a_restarted_stream_goes_in_full_again() -> None:
    tx, rx = MediaPacker(), MediaPacker()
    for i in range(10):
        tx.pack(1, 2, rtp(i, i * 960, b"v"), now=i * 0.02)
    packet = rtp(30000, 5 * 960, b"v")  # (the sequence numbers start somewhere else)
    inner = tx.pack(1, 2, packet, now=0.21)
    assert inner[0] & rc.T_FULL and rx.unpack(inner) == (1, 2, packet)


def test_two_streams_and_other_packets_stay_apart() -> None:
    tx, rx = MediaPacker(), MediaPacker()
    for i in range(1, 30):
        one = rtp(i, i * 960, b"one", ssrc=b"AAAA")
        two = rtp(900 + i, i * 2880, b"two", ssrc=b"BBBB")
        assert rx.unpack(tx.pack(1, 2, one, i * 0.02)) == (1, 2, one)
        assert rx.unpack(tx.pack(3, 4, two, i * 0.02)) == (3, 4, two)
    stun = b"\x00\x01\x00\x08" + os.urandom(24)
    rtcp = bytes([0x80, 200]) + os.urandom(26)
    video = rtp(7, 123457, os.urandom(60), ptype=96)  # (a 90 kHz clock: no 10 ms steps)
    for other in (stun, rtcp, video, b"\x16\xfe\xfd" + os.urandom(40)):
        inner = tx.pack(5, 6, other, 1.0)
        assert inner[0] & rc.T_COMP == 0 and rx.unpack(inner) == (5, 6, other)


def test_malformed_compact_packets_are_dropped() -> None:
    rx = MediaPacker()
    for bad in (b"", b"\x00", b"\x00\x01\x02\x03\x04", b"\x41\x00\x00\x00rest", b"\x20",
                b"\x80\x00", b"\x10abcdef"):
        assert rx.unpack(bad) is None


# ── The short seal ──


def boxes() -> tuple[CryptoBox, CryptoBox]:
    k1, k2 = os.urandom(32), os.urandom(32)
    return (CryptoBox(SessionKeys(send_key=k1, recv_key=k2, salt=b"s")),
            CryptoBox(SessionKeys(send_key=k2, recv_key=k1, salt=b"s")))


def test_short_seal_adds_ten_bytes_and_opens() -> None:
    alice, bob = boxes()
    for i in range(50):
        voice = os.urandom(i)
        sealed = alice.encrypt_short(voice, b"aad")
        assert len(sealed) == len(voice) + SHORT_OVERHEAD == len(voice) + 10
        assert bob.decrypt_short(sealed, b"aad") == voice
    assert bob.decrypt(alice.encrypt(b"a message between them")) == b"a message between them"
    assert bob.decrypt_short(alice.encrypt_short(b"more")) == b"more"


def test_short_seal_refuses_replays_changes_and_other_keys() -> None:
    alice, bob = boxes()
    sealed = alice.encrypt_short(b"voice", b"aad")
    assert bob.decrypt_short(sealed, b"aad") == b"voice"
    with pytest.raises(ReplayError):
        bob.decrypt_short(sealed, b"aad")  # (heard twice)
    for change in range(len(sealed)):
        bad = bytearray(alice.encrypt_short(b"voice", b"aad"))
        bad[change] ^= 1
        with pytest.raises(ValueError):
            bob.decrypt_short(bytes(bad), b"aad")
    with pytest.raises(ValueError):
        bob.decrypt_short(alice.encrypt_short(b"voice", b"aad"), b"other")
    stranger, _ = boxes()
    with pytest.raises(ValueError):
        bob.decrypt_short(stranger.encrypt_short(b"voice", b"aad"), b"aad")
    with pytest.raises(ValueError):
        bob.decrypt_short(b"short")
    assert bob.decrypt_short(alice.encrypt_short(b"still fine", b"aad"), b"aad") == b"still fine"


def test_short_seal_counter_passes_16_bits_with_losses() -> None:
    """Only 16 bits of the counter are sent: the rest is known from what
    came before, also across 65,536 and with most packets lost."""
    alice, bob = boxes()
    for i in range(140_000):
        nonce_free = i % 1000 not in (0, 1, 2)
        if nonce_free:
            alice.reserve()  # (lost on the air, or another kind of message)
            continue
        assert bob.decrypt_short(alice.encrypt_short(b"v")) == b"v"


def test_short_seal_out_of_order_within_the_window() -> None:
    alice, bob = boxes()
    sealed = [alice.encrypt_short(bytes([i])) for i in range(20)]
    for i in (3, 1, 2, 0, 19, 4, 18):
        assert bob.decrypt_short(sealed[i]) == bytes([i])


# ── The short radio packet, and voice that doesn't queue ──


class Wire:
    """A line carrying ``rate`` bytes a second to the other end."""

    def __init__(self, rate: float) -> None:
        self.rate = rate
        self.ends: list[SerialLink] = []
        self.sent: list[tuple[float, int]] = []
        self.free = [0.0, 0.0]

    def writer(self, to: int):  # type: ignore[no-untyped-def]
        async def write(data: bytes) -> None:
            loop = asyncio.get_running_loop()
            start = max(loop.time(), self.free[to])
            self.free[to] = start + len(data) / self.rate
            self.sent.append((time.monotonic(), len(data)))
            loop.call_at(self.free[to], lambda: asyncio.ensure_future(self.ends[to].feed(data)))
        return write


async def pair(rate: float, baud: int = 57600):  # type: ignore[no-untyped-def]
    wire = Wire(rate)
    got: list[list[tuple[float, bytes]]] = [[], []]

    def deliver(i: int):  # type: ignore[no-untyped-def]
        async def d(msg: bytes) -> None:
            got[i].append((time.monotonic(), msg))
        return d

    a = SerialLink(wire.writer(1), deliver(0), baud)
    b = SerialLink(wire.writer(0), deliver(1), baud)
    wire.ends = [a, b]
    a.start()
    b.start()
    return a, b, got, wire


async def until(cond, timeout: float) -> bool:  # type: ignore[no-untyped-def]
    for _ in range(int(timeout / 0.02)):
        if cond():
            return True
        await asyncio.sleep(0.02)
    return bool(cond())


async def test_short_datagram_is_six_bytes_around_the_voice() -> None:
    a, b, got, wire = await pair(5000)
    try:
        voice = os.urandom(60)
        assert a.send_datagram(voice, short=True)
        assert a.send_datagram(voice)
        assert await until(lambda: len(got[1]) == 2, 3)
        assert got[1][0][1] == SHORT_MARK + voice and got[1][1][1] == voice
        assert [size for _at, size in wire.sent] == [66, 74]
        assert not a.send_datagram(os.urandom(256), short=True)
        assert b.stats.datagrams_in == 2 and b.stats.bad_packets == 0
    finally:
        await a.stop()
        await b.stop()


async def test_a_damaged_short_datagram_is_dropped() -> None:
    a, b, got, _wire = await pair(5000)
    try:
        packet = bytearray(serial_link.SHORT_HDR.pack(serial_link.MAGIC,
                                                      serial_link.K_DATAGRAM_SHORT, 5) + b"voice")
        good = bytes(packet) + serial_link.CRC16.pack(__import__("zlib").crc32(packet) & 0xFFFF)
        bad = bytearray(good)
        bad[6] ^= 0x40
        await b.feed(bytes(bad))
        await b.feed(good)
        assert await until(lambda: len(got[1]) == 1, 2)
        assert got[1][0][1] == SHORT_MARK + b"voice" and b.stats.bad_packets >= 1
    finally:
        await a.stop()
        await b.stop()


async def test_voice_is_dropped_not_queued_when_the_line_is_too_slow() -> None:
    """More voice than the line carries: what can't go out in time is
    dropped, so what does arrive is never old (a call must not fall behind)."""
    a, b, got, _wire = await pair(1000, baud=10000)
    try:
        began = time.monotonic()
        sent_at: dict[bytes, float] = {}
        for i in range(60):  # 2 KB/s offered for 3 s, on a 1 KB/s line
            voice = bytes([i]) + os.urandom(93)
            sent_at[voice] = time.monotonic()
            a.send_datagram(voice, short=True)
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
        assert 20 <= len(got[1]) <= 40 and a.stats.datagrams_dropped >= 20
        delays = [at - sent_at[msg[1:]] for at, msg in got[1]]
        assert max(delays) < 0.45, max(delays)  # (0.1 s of it is the packet itself)
        assert time.monotonic() - began < 5
    finally:
        await a.stop()
        await b.stop()


async def test_file_data_waits_while_a_call_is_talking() -> None:
    a, b, got, wire = await pair(3000, baud=30000)
    try:
        await a.send(os.urandom(6000), bulk=True, tag="file")
        await asyncio.sleep(0.3)
        late = []
        for i in range(40):  # 2 s of voice
            voice = bytes([i]) + os.urandom(59)
            sent = time.monotonic()
            a.send_datagram(voice, short=True)
            assert a.voice_active()
            await asyncio.sleep(0.05)
            heard = [at for at, msg in got[1] if msg == SHORT_MARK + voice]
            late.append(heard[0] - sent if heard else None)
        arrived = [d for d in late if d is not None]
        assert len(arrived) >= 30 and sorted(arrived)[len(arrived) // 2] < 0.08
        assert not any(len(msg) == 6000 for _at, msg in got[1])  # (the file waited)
        assert await until(lambda: any(len(msg) == 6000 for _at, msg in got[1]), 20)
    finally:
        await a.stop()
        await b.stop()


async def test_voice_goes_before_what_rides_along_with_it() -> None:
    a, b, got, _wire = await pair(2000, baud=20000)
    try:
        a.send_datagram(b"first" * 20, short=True)  # (on the line at once)
        for i in range(3):
            a.send_datagram(b"report %d" % i, short=True, low=True)
        a.send_datagram(b"voice" * 4, short=True)
        assert await until(lambda: len(got[1]) == 5, 3)
        order = [msg[1:9] for _at, msg in got[1]]
        assert order.index(b"voicevoi") < order.index(b"report 0") < order.index(b"report 2")
    finally:
        await a.stop()
        await b.stop()


async def test_two_voices_share_a_slow_air() -> None:
    """A radio much slower than its serial port sends one way at a time:
    what the other side's voice takes isn't ours, down to half the line."""
    a, b, _got, _wire = await pair(2000, baud=57600)
    try:
        a._rate_samples.append(2000.0)
        assert a.shared_air() and a.line_rate() == 2000
        alone = a.our_share()
        assert alone == pytest.approx(2000 * serial_link.SMALL_PACKET_SHARE)
        a._heard(300)
        assert a.our_share() == pytest.approx(alone - 300)
        for _ in range(20):
            a._heard(100)
        assert a.our_share() == pytest.approx(alone / 2)  # (never less than half)
        await asyncio.sleep(1.1)
        assert a.our_share() == pytest.approx(alone)  # (they stopped talking)
        b._rate_samples.append(5700.0)  # a cable: both ways at once, nothing to share
        b._heard(3000)
        assert not b.shared_air() and b.our_share() == 5700
    finally:
        await a.stop()
        await b.stop()


async def test_the_line_rate_is_known_before_we_sent_much() -> None:
    """Until our own turns were measured, the rate the other side's arrived
    at stands in (the same air carries ours): the first voice packets must
    not be written at the serial port's speed into a slow radio."""
    a, b, got, _wire = await pair(1500, baud=57600)
    try:
        assert b.line_rate() == 5760
        await a.send(os.urandom(3000))
        assert await until(lambda: len(got[1]) == 1, 20)
        assert await until(lambda: 900 < b.line_rate() < 2200, 5), b.line_rate()
    finally:
        await a.stop()
        await b.stop()


# ── The node ──


def test_a_bad_compressed_call_signal_is_dropped() -> None:
    from airgap.core.protocol.messages import Flags

    unpack = MessagingBackend._unpack_call_signal
    assert unpack(b"plain", 0) == b"plain"
    assert unpack(b"not zlib", Flags.COMPRESSED) is None
    bomb = __import__("zlib").compress(b"\x00" * (4 * 1024 * 1024))
    assert unpack(bomb, Flags.COMPRESSED) is None  # (more than a call signal may hold)


def _quiet_node(rate: float) -> Any:
    from types import SimpleNamespace

    node = SimpleNamespace(radio_rate=lambda: rate)
    link = SimpleNamespace(scratch={}, hash_id="ab" * 16)
    return lambda payload: MessagingBackend._skip_quiet(node, link, payload)  # type: ignore[arg-type]


def test_silence_isnt_sent_over_a_slow_radio() -> None:
    """While nobody talks the browser still sends ~8 small packets a second.
    On a slow line: the first of a pause, then one now and then."""
    skip = _quiet_node(2000)
    seq = 0

    def packet(size: int) -> bytes:
        nonlocal seq
        seq += 1
        return rtp(seq, seq * 5760, os.urandom(size + rc.SRTP_TAG))  # (120 ms packets)

    assert not any(skip(packet(60)) for _ in range(3))  # (talking)
    assert [skip(packet(1)) for _ in range(5)] == [False, True, True, True, True]
    assert [skip(packet(15)) for _ in range(4)] == [True] * 4  # (background noise: 1 kbit/s)
    assert [skip(packet(40)) for _ in range(3)] == [False] * 3  # (somebody talks: all of it)
    assert [skip(packet(15)) for _ in range(3)] == [False, True, True]
    fast = _quiet_node(8000)  # (a line with room for it: untouched)
    seq = 0
    assert not any(fast(packet(1)) for _ in range(10))


def test_short_voice_packets_arent_taken_for_silence() -> None:
    skip = _quiet_node(2000)
    for i in range(1, 60):  # 20 ms packets at 8 kbit/s: 20 bytes each
        assert not skip(rtp(i, i * 960, os.urandom(20 + rc.SRTP_TAG)))
