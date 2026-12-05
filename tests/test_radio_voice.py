"""Voice over a lossy radio (0.20.1): spare copies of the packets before,
loss reports riding along with what goes back, and a link that doesn't stall
when the air loses pieces of packets or answers."""

from __future__ import annotations

import asyncio
import os
import random
import struct
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import airgap.core  # noqa: F401  (import order: core before transports)
from airgap.core.messaging.backend import MessagingBackend
from airgap.core.radio import calls as rc
from airgap.core.radio.calls import MediaPacker
from airgap.transports import serial_link as sl
from airgap.transports.serial_link import SerialLink, frame_at
from tests.test_serial_link import _pair, _until

STATIC = Path(__file__).resolve().parents[1] / "airgap" / "web" / "static"


def rtp(seq: int, ts: int, size: int = 50) -> bytes:
    return bytes([0x80, 111]) + struct.pack(">HI", seq, ts) + b"SSRC" + os.urandom(size)


def _send_through(spares: int, loss: float, n: int = 2000, seed: int = 1) -> int:
    """Voice packets through a lossy air, with ``spares`` copies each: how
    many reach the browser (once each)."""
    rnd = random.Random(seed)
    tx, rx = MediaPacker(), MediaPacker()
    got: set[int] = set()
    for i in range(n):
        inner = tx.with_spares(tx.pack(5000, 5001, rtp(i, i * 1920), i * 0.04), spares)
        if rnd.random() < loss:
            continue
        for item, _own in rx.unbundle(inner):
            out = rx.unpack(item)
            if out is not None and rx.note_arrival(out[2]):
                (seq,) = struct.unpack_from(">H", out[2], 2)
                assert seq not in got  # (never twice)
                got.add(seq)
    return len(got)


# ── Spare copies ──


def test_a_spare_copy_brings_back_most_lost_packets() -> None:
    assert _send_through(0, 0.10) < 1850
    assert _send_through(1, 0.10) > 1960
    assert _send_through(2, 0.10) > 1990


def test_a_bundle_stays_one_radio_packet() -> None:
    tx = MediaPacker()
    for i in range(5):
        inner = tx.with_spares(tx.pack(1, 2, rtp(i, i * 1920, size=110), i * 0.04), 2)
        assert len(inner) <= rc.MAX_INNER  # (a spare that doesn't fit stays home)


def test_damaged_bundles_are_dropped() -> None:
    assert MediaPacker.unbundle(bytes([rc.T_BUNDLE, 2, 5, 1, 2])) == []
    assert MediaPacker.unbundle(bytes([rc.T_BUNDLE, 1, 0])) == []
    assert MediaPacker.unbundle(b"\x41abc") == [(b"\x41abc", True)]  # (not a bundle)


# ── Reports ──


def test_the_report_counts_what_came_itself() -> None:
    tx, rx = MediaPacker(), MediaPacker()
    now = 100.0
    for i in range(40):
        inner = tx.pack(1, 2, rtp(i, i * 1920), now)
        if i % 5 == 4:
            continue  # (one in five lost)
        out = rx.unpack(inner)
        assert out is not None and rx.note_arrival(out[2])
        rx.count_first_hand(out[2], now + i * 0.04)
    (report,) = rx.reports()
    sent, came, queue = tx.read_report(report)  # type: ignore[misc]
    assert (sent, came) == (39, 32)  # (packets 1..39 after the first: 8 lost, 32 came)
    assert 0 <= queue < 0.02
    assert rx.reports() == []  # (nothing new since)


def test_a_report_rides_along_with_what_goes_back() -> None:
    link = SimpleNamespace(scratch={"reports_out": [bytes([rc.T_REPORT]) + bytes(11)]})
    inner = MediaPacker().pack(1, 2, rtp(1, 1920), 0.0)
    joined = MessagingBackend._with_reports(link, inner)  # type: ignore[arg-type]
    assert [item for item, _own in MediaPacker.unbundle(joined)] == [
        bytes([rc.T_REPORT]) + bytes(11), inner]
    assert "reports_out" not in link.scratch
    assert MediaPacker.attach(b"x" * 200, [b"y" * 100]) is None  # (too big: goes alone)


def _spare_node(share: float) -> Any:
    return SimpleNamespace(serial_transport=SimpleNamespace(our_share=lambda: share))


def test_spares_follow_the_losses_and_the_room() -> None:
    link = SimpleNamespace(scratch={})
    node = _spare_node(5760.0)

    def spares(loss: float) -> int:
        link.scratch.pop("media_sizes", None)
        link.scratch["media_loss"] = loss
        return int(MessagingBackend._spares(node, link, 60))  # type: ignore[arg-type]

    assert spares(0.0) == 0 and spares(0.05) == 0  # (a clean link: no cost)
    assert spares(rc.SPARE_FROM) == 1 and spares(0.5) == 1  # (one at most)
    link.scratch["media_sizes"] = __import__("collections").deque(
        (time.monotonic(), 1500) for _ in range(1))  # (1.5 KB/s of voice already)
    link.scratch["media_loss"] = 0.5
    assert MessagingBackend._spares(_spare_node(3000.0), link, 60) == 0  # type: ignore[arg-type]


def test_spares_back_off_when_the_voice_queues() -> None:
    link = SimpleNamespace(scratch={"media_tx": MediaPacker(), "spare_count": 0})
    node = SimpleNamespace()
    packer = link.scratch["media_tx"]
    for i in range(60):
        packer.pack(1, 2, rtp(i, i * 1920), 0.0)

    def report(queue_ms: int, top: int) -> None:
        body = rc.REPORT.pack(b"SSRC", top - 10, top, 10, queue_ms // 4)
        MessagingBackend._note_loss_report(node, link, bytes([rc.T_REPORT]) + body)  # type: ignore[arg-type]

    for top in range(10, 40, 10):
        report(20, top)  # (without spares: 20 ms)
    link.scratch["spare_count"] = 1
    report(120, 50)
    assert "spare_cap" not in link.scratch  # (once may be the radio's own jitter)
    report(120, 59)
    assert link.scratch["spare_cap"] == 0
    assert link.scratch["spare_cap_until"] > time.monotonic()


def test_the_hello_says_spares_and_old_ones_dont() -> None:
    node = SimpleNamespace(radio_media_hello=lambda link: None)
    old = SimpleNamespace(scratch={}, hash_id="ab" * 16)
    MessagingBackend._handle_media_hello(node, old, b"\x01")  # type: ignore[arg-type]
    assert old.scratch["compact_media"] and not old.scratch["media_spares"]
    new = SimpleNamespace(scratch={}, hash_id="cd" * 16)
    MessagingBackend._handle_media_hello(node, new, b"\x01" + bytes([rc.CAN_SPARE]))  # type: ignore[arg-type]
    assert new.scratch["media_spares"]


# ── The link on a lossy air ──


def _ack(msg_id: int, count: int) -> bytes:
    bitmap = bytes([(1 << count) - 1])
    head = sl.ACK_HDR.pack(sl.MAGIC, sl.K_ACK, msg_id, count, 1) + bitmap + sl.ACK_RATE.pack(0)
    return head + sl.CRC.pack(zlib.crc32(head))


def test_frames_are_told_apart() -> None:
    ack = _ack(7, 3)
    assert frame_at(ack) == (sl.FRAME_OK, len(ack))
    assert frame_at(ack[:9])[0] == sl.FRAME_SHORT
    damaged = bytearray(ack)
    damaged[9] ^= 0x10
    assert frame_at(damaged) == (sl.FRAME_BAD, 0)


async def test_a_damaged_packet_start_doesnt_hold_up_the_next_packets() -> None:
    """Bytes that only look like the start of a long packet (the air lost the
    rest of a packet) used to make the receiver wait for hundreds of bytes:
    on a quiet line, seconds, with every answer arriving meanwhile stuck."""
    async def write(data: bytes) -> None:
        return None

    async def deliver(msg: bytes) -> None:
        return None

    link = SerialLink(write, deliver, 57600)
    link._acked[7] = set()
    link._sent_count[7] = 3
    link._ack_events[7] = asyncio.Event()
    fake_start = sl.SHORT_HDR.pack(sl.MAGIC, sl.K_DATAGRAM_SHORT, 250)  # (wants 256 bytes)
    await link.feed(fake_start + b"\x01\x02" + _ack(7, 3))
    assert link._ack_events[7].is_set() and link._acked[7] == {0, 1, 2}


async def test_an_answer_the_sender_missed_goes_twice() -> None:
    a, b, got = await _pair(loss=0.0, corrupt=0.0, rate=6000.0, seed=1)
    acks: list[bytes] = []
    write = b._write

    async def counting(data: bytes) -> None:
        if data[2:3] == bytes([sl.K_ACK]):
            acks.append(data)
        await write(data)

    b._write = counting  # type: ignore[method-assign]
    try:
        await a.send(b"x" * 80)
        assert await _until(lambda: got[1] == [b"x" * 80], 10)
        await asyncio.sleep(0.3)
        first = len(acks)
        msg_id, count = next(iter(b._delivered))
        assert count == 1  # (80 bytes: one packet)
        packet = a._data_packet(sl.K_DATA_LAST, msg_id, 0, 1, b"x" * 80)
        await b.feed(packet)  # (as if our answer had been lost: they send again)
        await asyncio.sleep(sl.ACK_AGAIN + 0.2)
        assert len(acks) == first + 2
    finally:
        await a.stop()
        await b.stop()


def test_the_wait_for_an_answer_stops_growing() -> None:
    async def write(data: bytes) -> None:
        return None

    link = SerialLink(write, write, 57600)
    link.stats.rtt = 0.2
    link._rtt_known = True
    assert link._answer_wait(50) == link._answer_wait(sl.UNANSWERED_GROWS) < 2.0
    link._rtt_known = False
    link.stats.rtt = 10.0  # (never more than the guess allows)
    link.stats.rtt = sl.RTT_GUESS_MAX  # (as high as unanswered turns push the guess)
    assert link._answer_wait(0) <= 2 * sl.RTT_GUESS_MAX + 0.2 + 1e-9


# ── Settings → Serial ──


def test_the_serial_page_is_a_switch_and_live_cards() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    panel = html[html.index('data-panel="serial"'):html.index('data-panel="folders"')]
    assert 'class="switch"' in panel and 'id="set-enable-serial" role="switch"' in panel
    for ident in ("serial-link-status", "set-serial-port", "set-serial-baud", "serial-line-stats"):
        assert f'id="{ident}"' in panel
    js = (STATIC / "js" / "peers.js").read_text(encoding="utf-8")
    body = js[js.index("export function renderSerialLink"):]
    body = body[: body.index("\n}\n")]
    assert "morphHtml(el," in body and "innerHTML" not in body  # (no flicker, names escaped)
    assert "escapeHtml(c.name)" in js
