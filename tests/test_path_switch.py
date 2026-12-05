"""The serial setting decides the path: on, contacts are reached over the
serial device only; off, over the network. Nothing switches by itself."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any

import pytest

import airgap.core  # noqa: F401  (import order: core before transports)
from airgap.core.messaging.backend import MessagingBackend
from airgap.core.protocol.crypto import CryptoBox, SessionKeys
from airgap.transports import android_serial
from tests.test_e2e_nodes import make_node, wait_for
from tests.test_radio import PORTS, _befriend, _on_radio


@pytest.fixture
async def radio_pair(tmp_path: Any, monkeypatch: Any) -> AsyncIterator[Any]:
    """Two phones on a realistic 57600-baud radio pair (3 % of frames lost)."""
    from scripts.bench_serial_file import RadioBridge

    bridge = RadioBridge(57600, 0.03)
    monkeypatch.setattr(android_serial, "_bridge", lambda: bridge)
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
        yield a, b, bridge
    finally:
        for node in nodes:
            await node.stop()


def _learn_addresses(a: MessagingBackend, b: MessagingBackend) -> None:
    for x, y in ((a, b), (b, a)):
        assert y.tcp_transport is not None
        x.trusted.update(y.identities["tcp"].hash_id, tcp_host="127.0.0.1",
                         tcp_port=y.tcp_transport.port)


def _on_tcp(x: MessagingBackend, y: MessagingBackend) -> bool:
    link = x.get_link(y.identities["tcp"].hash_id)
    return bool(link and link.up and link.transport == "tcp")


async def _serial(node: MessagingBackend, on: bool) -> None:
    """What saving Settings → Serial does (``AirgapNode.apply_settings``)."""
    was_on = node.config.enable_serial
    node.config.enable_serial = on
    await node.serial_setting_changed(was_on)


@pytest.mark.slow
async def test_a_file_moving_on_the_radio_finishes_on_wifi_once_serial_is_off(
    radio_pair: Any, tmp_path: Any
) -> None:
    """Both turn serial off in the middle of a file: it finishes over the
    network, complete (0.13.7: the receiver had every byte but the file never
    finished; the sender's hash had skipped the part resent on the new path)."""
    a, b, _bridge = radio_pair
    src = tmp_path / "shot.png"
    payload = os.urandom(132 * 1024)
    src.write_bytes(payload)
    tid = (await b.send_file(a.identities["tcp"].hash_id, src))["id"]
    assert await wait_for(lambda: tid in a._transfers and a._transfers[tid].offset > 16 * 1024,
                          timeout=120)
    _learn_addresses(a, b)
    for node in (a, b):
        await _serial(node, False)
    for node in (a, b):
        await node.addresses_changed()
    assert await wait_for(lambda: a._transfers[tid].state.value == "complete", timeout=40)
    assert a._transfers[tid].path.read_bytes() == payload
    assert await wait_for(lambda: b._transfers[tid].state.value == "complete", timeout=10)
    assert _on_tcp(a, b) and _on_tcp(b, a)


@pytest.mark.slow
async def test_serial_on_both_is_the_radio_and_off_on_one_is_the_network(
    radio_pair: Any,
) -> None:
    """The rule: both on → the radio only; one off → the network (each tells
    the other); both on again → back to the radio, and the network session
    closes."""
    a, b, _bridge = radio_pair
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    assert a.radio_only(bh) and b.radio_only(ah)  # (a radio session: both on)
    _learn_addresses(a, b)
    await _serial(a, False)  # (b still on)
    assert a.serial_transport is None and not a.radio_only(bh)
    assert await wait_for(lambda: b.peer_serial(ah) is False, timeout=20)  # (told over the radio)
    assert not b.radio_only(ah)
    assert await wait_for(lambda: _on_tcp(a, b) and _on_tcp(b, a), timeout=30)
    await a.send_message(bh, "over the network")
    assert await wait_for(
        lambda: any(m["text"] == "over the network" for m in b.get_messages()), timeout=20)
    await _serial(a, True)  # (both on again)
    assert await wait_for(lambda: b.peer_serial(ah) is True and a.peer_serial(bh) is True,
                          timeout=20)
    assert await wait_for(lambda: _on_radio(a, b) and _on_radio(b, a), timeout=90)
    await b.send_message(ah, "over serial")
    assert await wait_for(
        lambda: any(m["text"] == "over serial" for m in a.get_messages()), timeout=30)
    assert not any(link.transport == "tcp" for n in (a, b) for link in n._links.values())


@pytest.mark.slow
async def test_a_contact_with_serial_off_is_let_in_over_the_network(radio_pair: Any) -> None:
    """Their "serial off" never arrived (b still thinks they're on): their
    network session is let in all the same, and says it once it is up."""
    a, b, _bridge = radio_pair
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    _learn_addresses(a, b)
    send_route = a.send_route

    async def lost(link: Any) -> None:  # (a's "serial off" is lost on the air)
        return None

    a.send_route = lost  # type: ignore[method-assign]
    await _serial(a, False)
    a.send_route = send_route  # type: ignore[method-assign]
    for link in list(b._links.values()):
        await b._teardown_link(link.hash_id)  # (b's radio session gone, too)
    assert b.peer_serial(ah) is True and b.serial_on()
    assert b.tcp_transport is not None
    await a.connect_to_peer(bh, host="127.0.0.1", port=b.tcp_transport.port, force=True)
    assert await wait_for(lambda: _on_tcp(a, b) and _on_tcp(b, a), timeout=30)
    assert await wait_for(lambda: b.peer_serial(ah) is False, timeout=20)
    await asyncio.sleep(2)
    assert _on_tcp(a, b) and _on_tcp(b, a)  # (and it stays)


async def test_a_session_over_the_internet_moves_to_a_shared_wifi(
    tmp_path: Any, monkeypatch: Any
) -> None:
    """Serial off: Wi-Fi first, the internet second. Two phones connected
    over the internet (mobile data) join the same Wi-Fi: the session moves
    there by itself, and stays."""
    a, b = make_node(tmp_path, "alice"), make_node(tmp_path, "bob")
    for node in (a, b):
        await node.start()
    try:
        _befriend(a, b)
        _befriend(b, a)
        ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
        assert b.tcp_transport is not None
        assert await a.connect_to_peer(bh, host="127.0.0.1", port=b.tcp_transport.port)
        assert await wait_for(lambda: _on_tcp(a, b) and _on_tcp(b, a), timeout=15)
        _learn_addresses(a, b)
        low, high = sorted((a, b), key=lambda n: n.identities["tcp"].hash_id)
        hh, link = high.identities["tcp"].hash_id, low.get_link(high.identities["tcp"].hash_id)
        assert link is not None and not low._link_over_internet(link)  # (loopback: "our LAN")
        first = link.transport_peer_id
        await low.maintain_paths()
        await asyncio.sleep(1)
        assert low.get_link(hh) is link  # on the Wi-Fi already: nothing to do
        # The same session, had it come over the internet:
        for node in (a, b):
            monkeypatch.setattr(node, "_link_over_internet",
                                lambda lk, first=first: lk.transport_peer_id == first)
        low.check_paths_now()
        assert await wait_for(
            lambda: (now := low.get_link(hh)) is not None and now.up
            and now.transport_peer_id != first, timeout=15)
        await a.send_message(bh, "on the wifi")
        assert await wait_for(
            lambda: any(m["text"] == "on the wifi" for m in b.get_messages()), timeout=15)
        assert _on_tcp(a, b) and _on_tcp(b, a) and ah
    finally:
        for node in (a, b):
            await node.stop()


def test_installing_the_same_keys_again_never_reuses_a_nonce() -> None:
    keys = SessionKeys(send_key=os.urandom(32), recv_key=os.urandom(32), salt=b"")
    box = CryptoBox(keys)
    first, _ = box.reserve()
    box.set_keys(keys)  # (a repeated handshake answer)
    second, _ = box.reserve()
    assert first != second and box.epoch == 1
    box.set_keys(SessionKeys(send_key=os.urandom(32), recv_key=os.urandom(32), salt=b""))
    assert box.epoch == 2  # new keys: the counter may start over
