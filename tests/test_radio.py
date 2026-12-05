"""Serial radio privacy and session recovery: private beacons only contacts
can read, nobody discovered over the air, both sides always agree."""

from __future__ import annotations

import asyncio
import os
import struct
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import airgap.core  # noqa: F401  (import order: core before transports)
from airgap.core.messaging.backend import MessagingBackend
from airgap.core.protocol import beacon
from airgap.core.protocol.messages import MessageType, parse_header
from airgap.core.radio import beacons as radio
from airgap.core.trusted import TrustedPeer
from airgap.transports import android_serial
from tests.test_android_serial import AirBridge
from tests.test_e2e_nodes import make_node, wait_for

PORTS = ["usb:0403:6015#0", "usb:303a:1001#0"]


def _pub(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


# ── Beacon format ──


def test_pair_key_is_the_same_on_both_sides_and_private() -> None:
    a, b, c = (Ed25519PrivateKey.generate() for _ in range(3))
    assert beacon.pair_key(a, _pub(b)) == beacon.pair_key(b, _pub(a))
    assert beacon.pair_key(a, _pub(b)) != beacon.pair_key(c, _pub(b))


def test_beacon_names_only_the_contacts_it_was_built_for() -> None:
    a, b, c = (Ed25519PrivateKey.generate() for _ in range(3))
    ab, ac = beacon.pair_key(a, _pub(b)), beacon.pair_key(a, _pub(c))
    heard = beacon.parse(beacon.build([ab]))
    assert heard is not None
    assert heard.names(beacon.pair_key(b, _pub(a)))
    assert not heard.names(ac)


def test_beacon_hides_identity_and_contact_count() -> None:
    a, b = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    one = beacon.build([beacon.pair_key(a, _pub(b))])
    none = beacon.build([], reply=True)
    assert len(one) == len(none)  # padded with random filler tags
    assert _pub(a) not in one and _pub(a).hex().encode() not in one
    assert beacon.build([beacon.pair_key(a, _pub(b))]) != one  # fresh nonce every time


def test_stale_or_malformed_beacons_are_ignored() -> None:
    old = beacon.build([], now=time.time() - beacon.MAX_AGE - 5)
    assert beacon.parse(old) is None
    assert beacon.parse(b"\x01\x00" + b"\x00" * 10) is None
    assert beacon.parse(beacon.build([])[:-3]) is None


# ── Two phones over a lossy radio link ──


@pytest.fixture
def air(monkeypatch: Any) -> AirBridge:
    bridge = AirBridge(PORTS, loss=0.03)
    monkeypatch.setattr(android_serial, "_bridge", lambda: bridge)
    return bridge


@pytest.fixture
async def radios(tmp_path: Any, air: AirBridge) -> AsyncIterator[tuple[MessagingBackend, ...]]:
    nodes = tuple(
        make_node(tmp_path, name, enable_serial=True, serial_port=port, serial_baud=57600)
        for name, port in zip(("alice", "bob"), PORTS, strict=True)
    )
    for node in nodes:
        await node.start()
    try:
        yield nodes
    finally:
        for node in nodes:
            await node.stop()


def _befriend(x: MessagingBackend, y: MessagingBackend) -> None:
    ident = y.identities["tcp"]
    x.trusted.add(TrustedPeer(hash_id=ident.hash_id, name=ident.name,
                              public_key=ident.public_bytes().hex()))


def _on_radio(x: MessagingBackend, y: MessagingBackend) -> bool:
    link = x.get_link(y.identities["tcp"].hash_id)
    return bool(link and link.up and link.transport == "serial")


async def test_strangers_are_not_discovered_and_get_no_answer(
    radios: tuple[MessagingBackend, MessagingBackend],
) -> None:
    a, b = radios
    _befriend(a, b)  # a has b as a contact; b doesn't know a
    assert await a.send_radio_beacon()
    assert await wait_for(lambda: b.serial_transport is not None
                          and b.serial_transport.link_stats()["messages_in"] > 0, timeout=10)
    await wait_for(lambda: False, timeout=1.0)
    assert b.discovery.list_peers() == []
    assert b._radio_heard == {} and not b.get_link(a.identities["tcp"].hash_id)
    assert b.serial_transport is not None
    assert b.serial_transport.link_stats()["messages_out"] == 0  # not even an answer
    assert not _on_radio(a, b)


@pytest.mark.slow
async def test_a_side_that_lost_its_session_gets_it_back(
    radios: tuple[MessagingBackend, MessagingBackend], monkeypatch: Any
) -> None:
    """One phone dropped the session (restart, a lost handshake answer) while
    the other still shows it: the next beacon brings both back."""
    monkeypatch.setattr(radio, "RADIO_SESSION_SETTLE", 3.0)  # (120 s on a real radio)
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    assert await a.send_radio_beacon()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    assert await wait_for(lambda: not a._radio_dialing and not b._radio_dialing)
    await asyncio.sleep(3.5)  # the session is settled: a beacon naming us now is news
    b.remove_link(a.identities["tcp"].hash_id)
    assert _on_radio(a, b) and not _on_radio(b, a)
    await b.radio_tick(now_open=True)
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    await b.send_message(a.identities["tcp"].hash_id, "back on the air")
    assert await wait_for(
        lambda: any(m["text"] == "back on the air" for m in a.get_messages()), timeout=30)


@pytest.mark.slow
async def test_the_other_side_dials_when_the_first_one_does_not(
    radios: tuple[MessagingBackend, MessagingBackend], monkeypatch: Any
) -> None:
    monkeypatch.setattr(radio, "RADIO_DIAL_GRACE", 0.5)
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    low, high = sorted(radios, key=lambda n: n.identities["tcp"].hash_id)
    monkeypatch.setattr(low, "_maybe_dial_radio", lambda hash_id: None)  # never dials
    assert await low.send_radio_beacon()
    assert await wait_for(lambda: bool(high._radio_waiting), timeout=10)
    await wait_for(lambda: False, timeout=0.6)
    await high.radio_tick()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)


@pytest.mark.slow
async def test_a_busy_radio_session_is_not_reaped(
    radios: tuple[MessagingBackend, MessagingBackend],
) -> None:
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    assert await a.send_radio_beacon()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    link = a.get_link(b.identities["tcp"].hash_id)
    assert link is not None
    link.last_seen -= 120  # no pong for two minutes, but packets keep arriving
    assert a.radio_alive()
    assert await a.reap_dead_links(30.0) == []
    assert _on_radio(a, b)


@pytest.mark.slow
async def test_tor_never_replaces_a_working_radio_session(
    radios: tuple[MessagingBackend, MessagingBackend],
) -> None:
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    assert await a.send_radio_beacon()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    assert a._direct_alive(b.identities["tcp"].hash_id)


@pytest.mark.slow
async def test_a_lost_handshake_answer_leaves_nobody_claiming_a_session(
    radios: tuple[MessagingBackend, MessagingBackend], monkeypatch: Any
) -> None:
    """The answering phone's reply is lost on the air: it must not show the
    contact as connected (that was one phone saying SERIAL, the other not);
    once the air clears, both connect."""
    from airgap.core.messaging import connect

    monkeypatch.setattr(connect, "SERIAL_HANDSHAKE_TTL", 8.0)
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    low, high = sorted(radios, key=lambda n: n.identities["tcp"].hash_id)
    real_send = high._send_raw
    lose_answers = True

    async def send(peer_id: str, transport: str, packet: bytes) -> None:
        if lose_answers and parse_header(packet)[0] == MessageType.HANDSHAKE_ACK:
            return  # lost on the air (given up after too many tries)
        await real_send(peer_id, transport, packet)

    monkeypatch.setattr(high, "_send_raw", send)
    assert await low.send_radio_beacon()
    lh = low.identities["tcp"].hash_id
    assert await wait_for(lambda: (link := high.get_link(lh)) is not None
                          and link.handshake_complete, timeout=30)
    assert not _on_radio(high, low) and not _on_radio(low, high)
    assert high.get_transport_status()["serial"]["peers"] == []
    lose_answers = False
    await wait_for(lambda: not low._radio_dialing, timeout=15)
    await low.radio_tick(now_open=True)
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)


@pytest.mark.slow
async def test_a_first_connection_over_the_network_moves_to_the_radio(
    radios: tuple[MessagingBackend, MessagingBackend],
) -> None:
    """Serial is on on both. A contact added by ID never connected: the radio
    can't recognise it yet, so its first connection is over the network.
    There each says its serial is on, and the session moves to the radio."""
    a, b = radios
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    a.trusted.add(TrustedPeer(hash_id=bh, name="bob"))
    b.trusted.add(TrustedPeer(hash_id=ah, name="alice"))
    assert not a.radio_only(bh) and a.serial_on()
    assert b.tcp_transport is not None
    assert await a.connect_to_peer(bh, host="127.0.0.1", port=b.tcp_transport.port)
    assert await wait_for(lambda: a.radio_only(bh) and b.radio_only(ah), timeout=20)
    assert a.trusted.get(bh).public_key  # type: ignore[union-attr]  (learnt over the network)
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    await a.send_message(bh, "radio only")
    assert await wait_for(
        lambda: any(m["text"] == "radio only" for m in b.get_messages()), timeout=30)


@pytest.mark.slow
async def test_the_same_wifi_never_takes_over_from_the_radio(
    radios: tuple[MessagingBackend, MessagingBackend],
) -> None:
    """Both have serial on: the session stays on the serial device even when
    both are on the same Wi-Fi, and a network session alongside it is refused."""
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    assert await a.send_radio_beacon()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    for x, y, yh in ((a, b, bh), (b, a, ah)):
        assert y.tcp_transport is not None
        x.trusted.update(yh, tcp_host="127.0.0.1", tcp_port=y.tcp_transport.port)
    for node in radios:
        await node.addresses_changed()
        await node.maintain_paths()
        assert node._lan_wanted() == []  # (no network beacon names a contact)
    assert await a.connect_to_peer(bh, host="127.0.0.1", port=b.tcp_transport.port)
    # A device that has serial off (or an older version) dials over the network:
    assert a.tcp_transport is not None and b.tcp_transport is not None
    peer_id = await a.tcp_transport.connect("127.0.0.1", b.tcp_transport.port)
    assert await a._send_upgrade_handshake(bh, peer_id) is not None
    await asyncio.sleep(4)
    assert _on_radio(a, b) and _on_radio(b, a)
    assert not any(link.transport == "tcp" for n in radios for link in n._links.values())


@pytest.mark.slow
async def test_both_sides_dialing_at_once_still_connect(
    radios: tuple[MessagingBackend, MessagingBackend], monkeypatch: Any
) -> None:
    """Both phones dial over the radio at the same moment (each thinks the
    other is late): the handshakes cross and still end in one session."""
    monkeypatch.setattr(radio, "RADIO_DIAL_GRACE", 0.0)
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    a._radio_heard[bh] = b._radio_heard[ah] = time.monotonic()
    a._radio_waiting[bh] = b._radio_waiting[ah] = time.monotonic()
    a._maybe_dial_radio(bh)
    b._maybe_dial_radio(ah)
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=90)
    await a.send_message(bh, "crossed")
    assert await wait_for(
        lambda: any(m["text"] == "crossed" for m in b.get_messages()), timeout=30)


@pytest.mark.slow
async def test_call_audio_goes_as_radio_datagrams(
    radios: tuple[MessagingBackend, MessagingBackend], monkeypatch: Any
) -> None:
    """Voice packets go as single unacknowledged radio packets, sealed with
    the session keys, and reach the other phone's call relay. (The simulated
    air loses 3 % of what's sent and voice isn't resent: a few packets, so a
    lost one doesn't fail the test.)"""
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    assert await a.send_radio_beacon()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    heard: list[tuple[str, int, int, bytes]] = []
    assert b.call_relay is not None
    monkeypatch.setattr(b.call_relay, "deliver",
                        lambda h, src, dst, data: heard.append((h, src, dst, data)))
    assert a.serial_transport is not None
    await asyncio.sleep(1.0)  # (the line quiet again after connecting)
    before = a.serial_transport.link_stats()
    voices = [os.urandom(90) for _ in range(6)]
    for voice in voices:
        a._send_call_media(b.identities["tcp"].hash_id, 49152, 49153, voice)
        await asyncio.sleep(0.06)  # (a voice packet every 60 ms, as in a radio call)
    assert await wait_for(lambda: len(heard) >= 3, timeout=10)
    ah = a.identities["tcp"].hash_id
    assert all(h == (ah, 49152, 49153, h[3]) and h[3] in voices for h in heard)
    # One radio packet each, never resent (what the line can't carry in time
    # is dropped: a call must not fall behind).
    # (The last ones may still wait for the line, paced at the radio's rate.)

    def accounted() -> int:
        now = a.serial_transport.link_stats()  # type: ignore[union-attr]
        return (now["datagrams_out"] - before["datagrams_out"]
                + now["datagrams_dropped"] - before["datagrams_dropped"])

    assert await wait_for(lambda: accounted() == len(voices), timeout=5)
    after = a.serial_transport.link_stats()
    sent = after["datagrams_out"] - before["datagrams_out"]
    assert sent >= len(heard) >= 3
    config = await a.call_ice_config(b.identities["tcp"].hash_id)
    assert config is not None and config["narrow"] is True


@pytest.mark.slow
async def test_file_over_the_radio_shows_speed_and_time_left(
    radios: tuple[MessagingBackend, MessagingBackend], tmp_path: Any
) -> None:
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    assert await a.send_radio_beacon()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    updates: list[dict[str, Any]] = []

    async def progress(payload: dict[str, Any]) -> None:
        updates.append(payload)

    a._on_transfer_progress = progress
    src = tmp_path / "notes.bin"
    payload = os.urandom(24 * 1024)
    src.write_bytes(payload)
    result = await a.send_file(b.identities["tcp"].hash_id, src)
    assert result is not None
    tid = result["id"]
    assert await wait_for(lambda: b._transfers.get(tid) is not None
                          and b._transfers[tid].state.value == "complete", timeout=120)
    assert b._incoming_paths[tid].read_bytes() == payload
    moving = [u for u in updates if u["state"] == "transferring" and u["speed_bps"] > 0]
    assert moving, "no speed was ever shown"
    assert all(isinstance(u["eta_s"], int) for u in moving if u["offset"] < u["size"])


@pytest.mark.slow
async def test_files_over_the_radio_use_most_of_the_line(tmp_path: Any, monkeypatch: Any) -> None:
    """On a realistic 57600-baud radio pair (writes at the line's speed, USB
    packets of 62 bytes, 3 % of frames lost), a file moves at over 38 % of the
    line's 5760 B/s (0.13.5 managed ~30 %; 0.18 and 0.19 ~47 %, 2400-2900 B/s
    here), and pings stay short. (48 KiB: at ~2.7 KB/s, 64 KiB alone took ~24 s
    and the test went over 30 s; 32 KiB was too short for a steady average.)
    The floor leaves room for a slow shared CI machine: 2400 failed there at
    2391 B/s with the same speed as 0.19.0 here."""
    from scripts.bench_serial_file import RadioBridge

    SIZE = 48 * 1024  # noqa: N806

    monkeypatch.setattr(android_serial, "_bridge", lambda: bridge)
    bridge = RadioBridge(57600, 0.03)
    nodes = [
        make_node(tmp_path, name, enable_serial=True, serial_port=port, serial_baud=57600)
        for name, port in zip(("alice", "bob"), PORTS, strict=True)
    ]
    for node in nodes:
        await node.start()
    a, b = nodes
    try:
        _befriend(a, b)
        _befriend(b, a)
        assert await a.send_radio_beacon()
        assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
        await asyncio.sleep(3)  # (the new session's own messages go first)
        src = tmp_path / "video.bin"
        src.write_bytes(os.urandom(SIZE))
        started = time.monotonic()
        result = await a.send_file(b.identities["tcp"].hash_id, src)
        assert result is not None
        tid = result["id"]
        assert await wait_for(lambda: b._transfers.get(tid) is not None
                              and b._transfers[tid].state.value == "complete", timeout=120)
        speed = SIZE / (time.monotonic() - started)
        assert speed > 2200, f"{speed:.0f} B/s"
        link = a.get_link(b.identities["tcp"].hash_id)
        assert link is not None and (link.rtt_ms or 0) < 2000
    finally:
        for node in nodes:
            await node.stop()


@pytest.mark.slow
async def test_cancelling_a_radio_transfer_frees_the_link(
    radios: tuple[MessagingBackend, MessagingBackend], tmp_path: Any
) -> None:
    """Cancel a big file: its queued data is dropped at once, so pings and
    chat aren't stuck behind minutes of it."""
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    assert await a.send_radio_beacon()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    b.config.auto_download_radio_mb = 1024  # (above the 1 MB default: no tap needed)
    src = tmp_path / "big.bin"
    src.write_bytes(os.urandom(2 * 1024 * 1024))
    result = await a.send_file(b.identities["tcp"].hash_id, src)
    assert result is not None
    tid = result["id"]
    assert await wait_for(lambda: a._transfers[tid].offset > 0, timeout=60)
    assert await a.cancel_transfer(tid)
    assert a.serial_transport is not None
    link_layer = a.serial_transport._link
    assert link_layer is not None and not any(item.tag == tid for item in link_layer._bulk)
    bh = b.identities["tcp"].hash_id
    sent_at = time.monotonic()
    await a.send_message(bh, "after the cancel")
    assert await wait_for(
        lambda: any(m["text"] == "after the cancel" for m in b.get_messages()), timeout=15)
    assert time.monotonic() - sent_at < 10


def test_settings_say_which_way_each_contact_goes(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Settings → Serial says, per contact, radio or network and why."""
    from airgap.core.trusted import TrustedPeer
    from tests.test_e2e_nodes import make_node

    a = make_node(tmp_path, "alice", enable_serial=True)
    assert a.serial_status()["contacts"] == []
    a.trusted.add(TrustedPeer(hash_id="b" * 32, name="Bob"))  # (added by ID: no key)
    cat = make_node(tmp_path, "cat").identity_store.load_or_create("Cat", "tcp")
    dan = make_node(tmp_path, "dan").identity_store.load_or_create("Dan", "tcp")
    eve = make_node(tmp_path, "eve").identity_store.load_or_create("Eve", "tcp")
    for ident, on in ((cat, None), (dan, False), (eve, True)):
        a.trusted.add(TrustedPeer(hash_id=ident.hash_id, name=ident.name,
                                  public_key=ident.public_bytes().hex(), serial_on=on))
    states = {c["name"]: (c["state"], c["text"]) for c in a.serial_status()["contacts"]}
    assert states["Bob"][0] == "network" and "never connected" in states["Bob"][1]
    assert states["Cat"][0] == "both"
    assert states["Dan"] == ("network", "has serial off — using Wi-Fi or mobile data")
    assert states["Eve"][0] == "waiting" and "not in radio range" in states["Eve"][1]
    assert a.route(eve.hash_id) == "serial" and a.route(dan.hash_id) == "network"
    assert a.route(cat.hash_id) == "network" and a.radio_wanted(cat.hash_id)
    assert not a.radio_wanted(dan.hash_id) and not a.radio_wanted("b" * 32)


# ── The compact handshake on the radio ──


def _record_compact(monkeypatch: Any) -> list[bool]:
    """Every compact handshake sent: True if it carried the post-quantum key."""
    from airgap.core.protocol import compact_hello

    sent: list[bool] = []
    real = compact_hello.encode

    def encode(**kw: Any) -> bytes:
        sent.append(kw.get("pq_public") is not None)
        return real(**kw)

    monkeypatch.setattr(compact_hello, "encode", encode)
    return sent


@pytest.mark.slow
async def test_radio_handshakes_are_compact_and_skip_a_pinned_pq_key(
    radios: tuple[MessagingBackend, MessagingBackend], monkeypatch: Any
) -> None:
    sent = _record_compact(monkeypatch)
    a, b = radios
    _befriend(a, b)
    _befriend(b, a)
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    assert await a.send_radio_beacon()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    assert sent and all(sent)  # first meeting: the keys go along
    assert a.trusted.get(bh).pq_key and b.trusted.get(ah).pq_key  # …and are pinned
    assert await wait_for(lambda: not a._radio_dialing and not b._radio_dialing)

    # Both lose the session (restarted); next time the pinned keys stay home.
    a.remove_link(bh)
    b.remove_link(ah)
    sent.clear()
    await asyncio.sleep(1.1)  # (a newer beacon than the last one heard)
    await a.send_radio_beacon()  # (unless they're already reconnecting by themselves)
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    assert sent and not any(sent)
    await a.send_message(bh, "pinned")
    assert await wait_for(
        lambda: any(m["text"] == "pinned" for m in b.get_messages()), timeout=30)


@pytest.mark.slow
async def test_an_older_version_without_the_compact_handshake_still_connects(
    radios: tuple[MessagingBackend, MessagingBackend], monkeypatch: Any
) -> None:
    sent = _record_compact(monkeypatch)
    a, b = radios
    for node in radios:  # (as if neither beacon said it understands it)
        monkeypatch.setattr(node, "radio_compact", lambda hash_id: False)
    _befriend(a, b)
    _befriend(b, a)
    assert await a.send_radio_beacon()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    assert sent == []  # JSON both ways


# ── A call over the radio (the packets themselves: test_radio_calls.py) ──


def _rtp(seq: int, ts: int, payload: bytes) -> bytes:
    return bytes([0x80, 111]) + struct.pack(">HI", seq, ts) + b"SSRC" + payload


async def _connected(a: MessagingBackend, b: MessagingBackend) -> tuple[str, str]:
    _befriend(a, b)
    _befriend(b, a)
    await a.send_radio_beacon()
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=60)
    return a.identities["tcp"].hash_id, b.identities["tcp"].hash_id


def _compact(x: MessagingBackend, peer: str) -> bool:
    link = x.get_link(peer)
    return bool(link and x.compact_media(link))


@pytest.mark.slow
async def test_voice_crosses_the_radio_in_compact_packets(
    radios: tuple[MessagingBackend, MessagingBackend], monkeypatch: Any
) -> None:
    a, b = radios
    ah, bh = await _connected(a, b)
    # Each tells the other it takes compact media, by itself, once connected.
    assert await wait_for(lambda: _compact(a, bh) and _compact(b, ah), timeout=30)
    heard: list[tuple[str, int, int, bytes]] = []
    assert b.call_relay is not None and a.serial_transport is not None
    monkeypatch.setattr(b.call_relay, "deliver",
                        lambda h, src, dst, data: heard.append((h, src, dst, data)))
    await asyncio.sleep(1.0)  # (the line quiet again)
    before = a.serial_transport.link_stats()
    voices = [_rtp(500 + i, 960 * 3 * i, os.urandom(55)) for i in range(30)]
    for voice in voices:
        a._send_call_media(bh, 49152, 49153, voice)
        await asyncio.sleep(0.06)
    assert await wait_for(lambda: len(heard) >= 24, timeout=10)  # (3 % are lost on the air)
    assert all(h[:3] == (ah, 49152, 49153) and h[3] in voices for h in heard)
    after = a.serial_transport.link_stats()
    assert after["datagrams_out"] - before["datagrams_out"] == len(voices)
    # 67 bytes of voice packet (12 of them the header) in ~76 on the line;
    # sealed the old way it was 123. (Everything else sent meanwhile counts
    # too, a ping or an acknowledgement: hence the margin.)
    per_packet = (after["bytes_out"] - before["bytes_out"]) / len(voices)
    assert per_packet < 100, per_packet
    assert a.call_active(bh) and b.call_active(ah)
    config = await a.call_ice_config(bh)
    assert config is not None and config["narrow"] is True
    assert config["radio"]["voice"] is not None and config["radio"]["video"] is None
    assert a.call_link_plan(bh) == {"narrow": True, "radio": config["radio"], "path": "serial"}
    assert a.call_link_plan("0" * 32) == {"narrow": False, "path": "internet"}
    # The browsers' key exchange (too big for a radio packet) goes like a
    # message, and its copies (a browser resends after 1, 2, 4… s) don't.
    heard.clear()
    hello = b"\x16\xfe\xfd" + os.urandom(1197)
    for _ in range(3):
        a._send_call_media(bh, 49152, 49153, hello)
    assert await wait_for(lambda: len(heard) >= 1, timeout=30)
    await asyncio.sleep(3.0)
    assert [h[3] for h in heard if h[3] not in voices] == [hello]  # (a late voice packet aside)


@pytest.mark.slow
async def test_a_contact_on_an_older_version_gets_the_old_packets(
    radios: tuple[MessagingBackend, MessagingBackend], monkeypatch: Any
) -> None:
    a, b = radios
    monkeypatch.setattr(b, "_handle_media_hello", lambda _link, _body: None)  # (0.19.5: ignored)
    monkeypatch.setattr(b, "radio_media_hello", lambda _link: None)
    ah, bh = await _connected(a, b)
    await asyncio.sleep(2.0)
    assert not _compact(a, bh) and not _compact(b, ah)
    heard: list[bytes] = []
    signals: list[dict[str, Any]] = []
    assert b.call_relay is not None

    async def on_event(event: dict[str, Any]) -> None:
        if event.get("kind") == "call_signal":
            signals.append(event["signal"])

    b._on_event = on_event
    monkeypatch.setattr(b.call_relay, "deliver", lambda _h, _s, _d, data: heard.append(data))
    voices = [_rtp(i, 960 * 3 * i, os.urandom(55)) for i in range(12)]
    for voice in voices:
        a._send_call_media(bh, 49152, 49153, voice)
        await asyncio.sleep(0.06)
    assert await wait_for(lambda: len(heard) >= 8, timeout=10)
    assert all(h in voices for h in heard)
    offer = {"type": "offer", "call_id": "c1", "sdp": "v=0\r\n" + "a=candidate:1 1 udp\r\n" * 60}
    assert await a.send_call_signal(bh, offer)
    assert await wait_for(lambda: signals == [offer], timeout=30)


@pytest.mark.slow
async def test_call_setup_is_compressed_for_a_contact_that_reads_it(
    radios: tuple[MessagingBackend, MessagingBackend],
) -> None:
    a, b = radios
    ah, bh = await _connected(a, b)
    assert await wait_for(lambda: _compact(a, bh) and _compact(b, ah), timeout=30)
    signals: list[dict[str, Any]] = []

    async def on_event(event: dict[str, Any]) -> None:
        if event.get("kind") == "call_signal":
            signals.append(event["signal"])

    b._on_event = on_event
    assert a.serial_transport is not None
    await asyncio.sleep(1.0)
    before = a.serial_transport.link_stats()["bytes_out"]
    offer = {"type": "offer", "call_id": "c1",
             "sdp": "v=0\r\n" + "".join(f"a=rtpmap:{i} opus/48000/2\r\n" for i in range(60))}
    assert await a.send_call_signal(bh, offer)
    assert await a.send_call_signal(bh, {"type": "hangup", "call_id": "c1"})  # (short: as it is)
    assert await wait_for(lambda: len(signals) == 2, timeout=30)
    assert signals == [offer, {"type": "hangup", "call_id": "c1"}]
    assert a.serial_transport.link_stats()["bytes_out"] - before < 1300  # (the offer is 1.5 KB)
