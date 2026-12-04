"""0.19.8: calls that connect on radios that send one way at a time, file
pieces that share turns, a pace that doesn't sink on a lossy air, a ping
figure that stays current, and the Wi-Fi address that is tried again."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import airgap.core  # noqa: F401  (import order: core before transports)
from airgap.core.messaging import connect as connect_mod
from airgap.core.messaging import links as links_mod
from airgap.core.messaging import radio_calls as rc
from airgap.core.messaging import transfer as transfer_mod
from airgap.core.messaging.backend import MessagingBackend, NodeConfig
from airgap.core.messaging.links import PeerLink
from airgap.core.messaging.radio_calls import MediaPacker
from airgap.transports import serial_link
from airgap.transports.serial_link import SerialLink
from tests.test_e2e_nodes import make_node, trust
from tests.test_serial_link import _pair, _until
from tests.test_transfer_speed import _transfer

STATIC = Path(__file__).resolve().parents[1] / "airgap" / "web" / "static" / "js"


def _link() -> PeerLink:
    return PeerLink(hash_id="ab" * 16, transport_peer_id="p", transport="serial",
                    address="serial", public_key=b"k" * 32)


# ── The status the screen reads ──


def test_a_radio_call_doesnt_break_the_status() -> None:
    """What a call keeps on the session (packers, tables keyed by bytes)
    can't be written as JSON: it used to sit where the status reads, and
    after the first radio call every status request failed."""
    link = _link()
    link.scratch["media_tx"] = MediaPacker()
    link.scratch["media_quiet"] = {b"\x01\x02\x03\x04": [1, 2, 0.02, 0.0, 0]}
    link.scratch["media_checks"] = {(1, 2): 0.0, None: 0.0}
    out = link.to_dict()
    assert "scratch" not in out
    json.dumps(out)


# ── Connection checks of a call ──


def _checks(rate: float) -> Any:
    node = SimpleNamespace(radio_rate=lambda: rate)
    link = SimpleNamespace(scratch={}, hash_id="ab" * 16)
    return lambda src, dst: MessagingBackend._skip_check(node, link, src, dst)  # type: ignore[arg-type]


def test_a_slow_radio_carries_one_connection_check_a_second() -> None:
    skip = _checks(3000)
    assert skip(1, 2) is False  # (the first goes)
    assert skip(1, 2) is True  # (the same pair again, 50 ms later: not needed)
    assert skip(3, 4) is True  # (another pair right behind it: the air is busy)
    assert [skip(1, 2) for _ in range(20)].count(False) == 0


def test_a_fast_line_carries_every_connection_check() -> None:
    skip = _checks(serial_link.SLOT_BELOW)
    assert not any(skip(1, 2) for _ in range(20))


def test_checks_go_again_after_their_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    skip = _checks(3000)
    now = [1000.0]
    monkeypatch.setattr(rc.time, "monotonic", lambda: now[0])
    assert skip(1, 2) is False
    now[0] += rc.STUN_PAIR_EVERY + 0.25  # (the rest, and the random part of it)
    assert skip(1, 2) is False


# ── Taking turns with the other side's voice ──


def _quiet_link(rate: float = 3000.0) -> SerialLink:
    async def write(data: bytes) -> None:
        return None

    async def deliver(msg: bytes) -> None:
        return None

    link = SerialLink(write, deliver, 57600)
    link._rate_samples.append(rate)
    return link


def _they_stream(link: SerialLink, every: float, count: int = 5) -> float:
    """``count`` voice packets of theirs, ``every`` seconds apart, the last one now."""
    now = time.monotonic()
    link._peer_dg_times.clear()
    for i in range(count):
        link._peer_dg_times.append(now - every * (count - 1 - i))
    link._peer_dg_at = now
    link._peer_dg_period = every
    link._slot_timeout = 2 * every
    link._slot_used = False
    return now


def test_what_rides_along_waits_for_the_gap_after_their_voice() -> None:
    link = _quiet_link()
    now = _they_stream(link, 0.06)
    assert link.takes_turns() and link._peer_talking(now)
    assert link._datagram_hold(now + 0.001, True) is False  # (right after their packet)
    assert link._datagram_hold(now + serial_link.SLOT_WINDOW + 0.01, True) is True
    link._slot_used = True  # (the gap was used: their next packet opens another)
    assert link._datagram_hold(now + 0.001, True) is True


def test_voice_doesnt_wait_behind_a_packet_now_and_then() -> None:
    """A listener sends a small packet every fifth of a second: the talker's
    voice (a packet every 40 ms) would pile up behind those."""
    link = _quiet_link()
    link._dg_period = 0.04
    now = _they_stream(link, 0.2, count=3)
    assert link._peer_talking(now + 0.1)
    assert link._datagram_hold(now + 0.1, False) is False
    assert link._datagram_hold(now + 0.1, True) is True  # (the rest still waits)


def test_voice_takes_turns_with_a_voice_as_dense_as_ours() -> None:
    link = _quiet_link()
    link._dg_period = 0.06
    now = _they_stream(link, 0.06)
    assert link._datagram_hold(now + serial_link.SLOT_WINDOW + 0.005, False) is True
    assert link._datagram_hold(now + 0.001, False) is False
    # …but never for long: a packet that waited is sent anyway.
    link._datagrams.append((now - 0.2, b"x"))
    assert link._datagram_hold(now + serial_link.SLOT_WINDOW + 0.005, False) is False


def test_a_fast_line_doesnt_take_turns() -> None:
    link = _quiet_link(serial_link.SLOT_BELOW + 1)
    link.max_rate = 50000.0
    now = _they_stream(link, 0.06)
    assert not link.takes_turns()
    assert link._datagram_hold(now + 0.1, True) is False


# ── The rate a turn arrived at ──


def test_a_short_turn_cant_raise_the_rate() -> None:
    """A few packets arrive in one or two of the radio's own: measured over
    those, the line looks faster than it is (and a call paced at that
    overfills the radio)."""
    link = _quiet_link(3000.0)
    link._note_delivery(5000.0, 6)
    assert max(link._rate_samples) == 3000.0
    link._note_delivery(5000.0, serial_link.RATE_SURE_PACKETS)  # (long enough: believed)
    assert max(link._rate_samples) == 5000.0


def test_an_overfilled_radio_slows_us_down() -> None:
    link = _quiet_link(4000.0)
    link._rtt_known = True
    link._adapt(True, time.monotonic(), got=4, sent=8, tail=True)  # (too short to tell)
    assert max(link._rate_samples) == 4000.0
    link._adapt(True, time.monotonic(), got=20, sent=40, tail=True)  # (lost at the end)
    assert max(link._rate_samples) < 4000.0


# ── File pieces share turns ──


async def test_file_pieces_go_together_and_arrive_whole() -> None:
    a, b, got = await _pair(loss=0.15, corrupt=0.0, rate=6000.0, seed=3)
    together = [0]
    more = a._more_bulk

    def counting(msgs: list[Any]) -> None:
        more(msgs)
        together[0] = max(together[0], len(msgs))

    a._more_bulk = counting  # type: ignore[method-assign]
    try:
        pieces = [os.urandom(2000) for _ in range(6)]
        for piece in pieces:
            await a.send(piece, bulk=True, tag="f")
        assert await _until(lambda: len(got[1]) == 6, 90)
        # (Whole and unchanged; a piece may overtake the one before it, which
        # the transfer puts back in place by its offset.)
        assert sorted(got[1]) == sorted(pieces)
        assert 2 <= together[0] <= serial_link.BULK_TOGETHER
        assert await _until(lambda: a.tag_delivered("f") == 12000, 10)  # (the last answer)
        assert a.stats.given_up == 0
    finally:
        await a.stop()
        await b.stop()


async def test_cancelled_pieces_leave_the_turn() -> None:
    a, b, got = await _pair(loss=0.0, corrupt=0.0, rate=1500.0, seed=1)
    try:
        for _ in range(5):
            await a.send(os.urandom(3000), bulk=True, tag="f")
        await asyncio.sleep(1.0)
        a.cancel_bulk("f")
        await a.send(b"after", bulk=True, tag="g")
        assert await _until(lambda: b"after" in got[1], 30)
        # (Not the five: what wasn't on its way yet was dropped.)
        assert len(got[1]) <= 1 + serial_link.BULK_TOGETHER
    finally:
        await a.stop()
        await b.stop()


async def test_an_out_of_order_piece_is_put_back_by_the_transfer() -> None:
    """(What makes sharing turns safe: the receiver keeps a piece that
    arrives ahead of the one before it.)"""
    src = (Path(transfer_mod.__file__)).read_text(encoding="utf-8")
    assert "rx.ahead[offset] = data" in src


# ── The ping figure ──


def test_an_old_measurement_of_ours_isnt_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    """On the radio only one side pings. The other measured once, while the
    session was set up (seconds), and kept averaging that in."""
    now = [1000.0]
    monkeypatch.setattr(links_mod.time, "monotonic", lambda: now[0])
    link = _link()
    assert link.add_rtt(6000.0) == 6000.0
    now[0] += 5
    assert link.add_peer_rtt(400.0) == 3200.0  # (both fresh: the average)
    now[0] += links_mod.RTT_FRESH
    assert link.add_peer_rtt(300.0) == 300.0  # (ours is old: theirs alone)
    assert link.own_rtt_ms is None and link.fresh_own_rtt() is None and link.rtt_samples == []


def test_old_round_trips_leave_the_median(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(links_mod.time, "monotonic", lambda: now[0])
    link = _link()
    for _ in range(5):
        link.add_rtt(7000.0)
    now[0] += links_mod.RTT_FRESH + 1
    assert link.add_rtt(250.0) == 250.0
    assert link.fresh_own_rtt() == 250.0
    link.add_peer_rtt(350.0)
    now[0] += links_mod.RTT_FRESH + 1
    assert link.add_rtt(250.0) == 250.0  # (theirs is old now)


# ── The shown speed of a file over a radio ──


def test_speed_between_whole_pieces_isnt_zero() -> None:
    """Over a radio the bytes move a whole piece at a time, here every 20 s:
    measured over 8 s, the speed read 0 ("waiting…") most of the time."""
    backend = MessagingBackend(NodeConfig(name="n"))
    t = _transfer(1024 * 1024)
    now = 1000.0
    backend._measure_speed(t, now)
    seen = []
    for second in range(1, 101):
        if second % 20 == 0:
            t.offset += 20 * 1024
        backend._measure_speed(t, now + second)
        if second > 45:
            seen.append(t.speed_bps)
    assert min(seen) > 500 and max(seen) < 2100  # (about 1 KB/s throughout)
    for idle in range(1, 70):  # nothing for longer than a few pieces take: stopped
        backend._measure_speed(t, now + 100 + idle)
    assert t.speed_bps == 0


# ── Wi-Fi: an address that didn't answer once ──


async def _failed_dial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, near: bool) -> float:
    node = make_node(tmp_path, "n")
    await node.start()
    try:
        async def no_answer(host: str, port: int, timeout: float = 0) -> str:
            raise TimeoutError

        monkeypatch.setattr(node.tcp_transport, "connect", no_answer)
        monkeypatch.setattr(connect_mod, "same_network", lambda host: near)
        peer_id, _host, _port = await node._dial_first([("10.0.30.114", 7825)], 1.0)
        assert peer_id == ""
        return node.__dict__["_dial_held"][("10.0.30.114", 7825)] - time.monotonic()
    finally:
        await node.stop()


async def test_an_address_on_our_own_network_is_tried_again_soon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A phone that was asleep for the first try used to stay on Tor for
    five minutes, next to the computer on the same Wi-Fi."""
    rest = await _failed_dial(tmp_path, monkeypatch, near=True)
    assert connect_mod.DIAL_HOLD_NEAR - 1 < rest <= connect_mod.DIAL_HOLD_NEAR <= 30


async def test_an_address_elsewhere_still_rests_for_minutes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rest = await _failed_dial(tmp_path, monkeypatch, near=False)
    assert rest > connect_mod.DIAL_HOLD - 1


async def test_check_connection_frees_an_address_that_answers(tmp_path: Path) -> None:
    a = make_node(tmp_path, "alice")
    b = make_node(tmp_path, "bob")
    await a.start()
    await b.start()
    try:
        trust(a, b)
        bh = b.identities["tcp"].hash_id
        port = b.config.tcp_port
        a.trusted.update(bh, tcp_host="127.0.0.1", tcp_port=port, alt_hosts=["192.0.2.55"])
        a.__dict__["_dial_held"] = {("127.0.0.1", port): 1e12, ("192.0.2.55", port): 1e12}
        report = await a.diagnose_contact(bh)
        assert {r["address"].split(":")[0]: r["ok"] for r in report["addresses"]} == {
            "127.0.0.1": True, "192.0.2.55": False,
        }
        held = a.__dict__["_dial_held"]
        assert ("127.0.0.1", port) not in held and ("192.0.2.55", port) in held
        assert await _until(lambda: bool(a.get_link(bh) and a.get_link(bh).up), 15)
    finally:
        await a.stop()
        await b.stop()


# ── The chat header ──


def test_the_chat_header_shows_the_ping_alone() -> None:
    """The dot says online and everything is encrypted: on a phone the words
    pushed the ping off the screen."""
    for name in ("contacts.js", "ws.js", "render.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert "Encrypted · Online" not in text
    assert "updatePeerStatus(latency)" in (STATIC / "contacts.js").read_text(encoding="utf-8")
