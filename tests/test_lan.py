"""Contacts on the same Wi-Fi/LAN find each other at once with private local
beacons, even when the addresses they remembered are stale.

(The "network" here is loopback: a broadcast goes to every test node's
discovery port, the sender's own included, as on a real LAN.)"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from airgap.core.messaging import lan
from airgap.core.messaging.backend import MessagingBackend
from airgap.core.protocol import beacon
from airgap.core.protocol.messages import MessageType, build_header
from airgap.core.trusted import TrustedPeer
from airgap.transports.tcp import TCPTransport
from tests.test_e2e_nodes import make_node, wait_for


@pytest.fixture
def loopback_lan(monkeypatch: Any) -> list[int]:
    """Broadcasts reach every discovery port in the returned list."""
    ports: list[int] = []

    async def broadcast(self: TCPTransport, payload: bytes) -> bool:
        return bool(await self.unicast_discovery(payload, ["127.0.0.1"], set(ports)))

    monkeypatch.setattr(TCPTransport, "broadcast_discovery", broadcast)
    monkeypatch.setattr(lan, "broadcast_targets", lambda: ["127.0.0.1"])
    monkeypatch.setattr(lan, "on_our_network", lambda addr: True)
    return ports


async def _start(tmp_path: Path, name: str, ports: list[int]) -> MessagingBackend:
    node = make_node(tmp_path, name, lan_beacons=True)
    await node.start()
    assert node.tcp_transport is not None
    ports.append(node.tcp_transport.discovery_port)
    return node


def _stale_contact(x: MessagingBackend, y: MessagingBackend) -> None:
    """x knows y, at an address y isn't at any more (TEST-NET: goes nowhere)."""
    ident = y.identities["tcp"]
    x.trusted.add(TrustedPeer(hash_id=ident.hash_id, name=ident.name,
                              public_key=ident.public_bytes().hex(),
                              tcp_host="192.0.2.77", tcp_port=4999))


def _direct(x: MessagingBackend, y: MessagingBackend) -> bool:
    link = x.get_link(y.identities["tcp"].hash_id)
    return bool(link and link.handshake_complete and link.transport == "tcp")


@pytest.fixture
async def nodes(tmp_path: Path, loopback_lan: list[int]) -> AsyncIterator[list[MessagingBackend]]:
    started: list[MessagingBackend] = []
    try:
        yield started
    finally:
        for node in started:
            await node.stop()


async def test_contacts_at_new_addresses_connect_at_once(
    tmp_path: Path, loopback_lan: list[int], nodes: list[MessagingBackend]
) -> None:
    a = await _start(tmp_path, "alice", loopback_lan)
    b = await _start(tmp_path, "bob", loopback_lan)
    nodes += [a, b]
    _stale_contact(a, b)
    _stale_contact(b, a)
    t0 = time.monotonic()
    for node in (a, b):  # (as when Airgap starts)
        node.connect_known_contacts()
        node.lan_eager()
    assert await wait_for(lambda: _direct(a, b) and _direct(b, a), timeout=8)
    assert time.monotonic() - t0 < 6  # (a dial to the stale address alone takes 8 s)
    peer = a.trusted.get(b.identities["tcp"].hash_id)
    assert peer is not None and peer.tcp_host == "127.0.0.1"
    assert peer.tcp_port == b.config.tcp_port
    assert "192.0.2.77" in peer.alt_hosts  # (kept as a fallback)
    await a.send_message(b.identities["tcp"].hash_id, "found you")
    assert await wait_for(lambda: any(m["text"] == "found you" for m in b.get_messages()))


async def test_no_beacons_once_every_contact_is_connected(
    tmp_path: Path, loopback_lan: list[int], nodes: list[MessagingBackend]
) -> None:
    a = await _start(tmp_path, "alice", loopback_lan)
    nodes.append(a)
    assert not await a.send_lan_beacon()  # no contacts: nothing to say
    b = await _start(tmp_path, "bob", loopback_lan)
    nodes.append(b)
    _stale_contact(a, b)
    _stale_contact(b, a)
    assert await a.send_lan_beacon()
    assert await wait_for(lambda: _direct(a, b) and _direct(b, a), timeout=8)
    assert a._lan_wanted() == [] and not await a.send_lan_beacon()


async def test_strangers_own_beacons_replays_and_floods_are_ignored(
    tmp_path: Path, loopback_lan: list[int], nodes: list[MessagingBackend], monkeypatch: Any
) -> None:
    a = await _start(tmp_path, "alice", loopback_lan)
    b = await _start(tmp_path, "bob", loopback_lan)
    nodes += [a, b]
    _stale_contact(a, b)  # a knows b; b doesn't know a
    replies: list[bool] = []
    real_send = b.send_lan_beacon

    async def counting(*, reply: bool = False) -> bool:
        replies.append(reply)
        return await real_send(reply=reply)

    monkeypatch.setattr(b, "send_lan_beacon", counting)
    dials: list[str] = []
    for node in (a, b):
        monkeypatch.setattr(node, "_lan_dial", lambda h, host, port, d=dials: d.append(h))
        monkeypatch.setattr(node, "_lan_dial_later", lambda h, host, port, d=dials: d.append(h))

    # A stranger's beacon: b learns nothing and says nothing.
    assert await a.send_lan_beacon()
    await wait_for(lambda: False, timeout=0.5)
    assert b._lan_newest == {} and True not in replies and dials == []
    # a's own beacon came back to it (a broadcast): ignored.
    assert a._lan_newest == {}

    # Now a contact: one beacon, heard once; the same bytes again are a replay.
    _stale_contact(b, a)
    ah = a.identities["tcp"].hash_id
    keys, pinned = a._beacon_keys([b.identities["tcp"].hash_id])
    packet = build_header(MessageType.LAN_BEACON,
                          body=beacon.build(keys, pinned=pinned, port=a.config.tcp_port))
    await b._handle_lan_beacon("127.0.0.1", packet)
    assert ah in b._lan_newest and dials == [ah]
    await b._handle_lan_beacon("127.0.0.1", packet)
    assert dials == [ah]

    # A flood: beyond LAN_BEACONS_PER_SECOND nothing more is even parsed.
    for _ in range(lan.LAN_BEACONS_PER_SECOND + 5):
        fresh = build_header(MessageType.LAN_BEACON,
                             body=beacon.build(keys, port=a.config.tcp_port))
        await b._handle_lan_beacon("127.0.0.1", fresh)
    assert len(dials) <= lan.LAN_BEACONS_PER_SECOND


async def test_the_lower_hash_dials_and_the_other_waits(
    tmp_path: Path, loopback_lan: list[int], nodes: list[MessagingBackend], monkeypatch: Any
) -> None:
    a = await _start(tmp_path, "alice", loopback_lan)
    b = await _start(tmp_path, "bob", loopback_lan)
    nodes += [a, b]
    low, high = sorted((a, b), key=lambda n: n.identities["tcp"].hash_id)
    _stale_contact(low, high)
    _stale_contact(high, low)
    monkeypatch.setattr(lan, "LAN_DIAL_GRACE", 0.4)
    calls: list[tuple[str, str]] = []
    for node, name in ((low, "low"), (high, "high")):
        monkeypatch.setattr(node, "_lan_dial", lambda h, host, port, n=name: calls.append((n, h)))
    heard = beacon.parse(beacon.build([b"k" * 32], port=1234), lan=True)
    assert heard is not None
    low._lan_contact_heard(high.identities["tcp"].hash_id, "127.0.0.1", 1234, heard)
    high._lan_contact_heard(low.identities["tcp"].hash_id, "127.0.0.1", 1234, heard)
    assert [c[0] for c in calls] == ["low"]
    # Nothing came of it (the other side's dial lost): the higher one dials too.
    assert await wait_for(lambda: any(c[0] == "high" for c in calls), timeout=2)


async def test_a_session_over_tor_or_the_radio_moves_to_the_lan(
    tmp_path: Path, loopback_lan: list[int], nodes: list[MessagingBackend], monkeypatch: Any
) -> None:
    a = await _start(tmp_path, "alice", loopback_lan)
    nodes.append(a)
    b = await _start(tmp_path, "bob", [])  # (only its identity is needed)
    nodes.append(b)
    _stale_contact(a, b)
    bh = b.identities["tcp"].hash_id
    asked: list[str] = []
    monkeypatch.setattr(a, "request_direct_upgrade", lambda h: asked.append(h))
    monkeypatch.setattr(a, "check_paths_now", lambda h: None)

    class Link:
        handshake_complete = True
        transport = "serial"

    monkeypatch.setattr(a, "get_link", lambda h: Link() if h == bh else None)
    heard = beacon.parse(beacon.build([b"k" * 32], port=1234), lan=True)
    assert heard is not None
    a._lan_contact_heard(bh, "127.0.0.1", 1234, heard)
    assert asked == [bh]


def test_lan_beacons_can_be_turned_off(tmp_path: Path) -> None:
    node = make_node(tmp_path, "quiet")
    assert node.config.lan_beacons is False  # (tests: never onto the real LAN)
    assert make_node(tmp_path, "loud", lan_beacons=True).config.lan_beacons
