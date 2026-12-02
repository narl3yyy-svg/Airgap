"""Long sessions get new keys (an hour or 64 GiB), without losing anything."""

from __future__ import annotations

import asyncio
import os
import struct
import time
from pathlib import Path
from typing import Any

import pytest

import airgap.core.protocol.crypto as cr
from airgap.core.protocol.crypto import CryptoBox, ReplayError, SessionKeys
from tests.test_e2e_nodes import make_node, trust, wait_for
from tests.test_transfer_engine import pace


def keys(n: int) -> tuple[SessionKeys, SessionKeys]:
    k1, k2 = bytes([n]) * 32, bytes([n + 100]) * 32
    return SessionKeys(send_key=k1, recv_key=k2, salt=b"s"), SessionKeys(k2, k1, b"s")


def test_rekey_is_due_after_an_hour_or_64_gib() -> None:
    box = CryptoBox(keys(1)[0])
    assert not box.rekey_due()
    box.keyed_at -= cr.REKEY_AFTER_SECONDS
    assert box.rekey_due()
    box = CryptoBox(keys(1)[0])
    box.count(cr.REKEY_AFTER_BYTES)
    assert box.rekey_due()
    box.set_keys(keys(2)[0])  # (new keys: the clock and the count start over)
    assert not box.rekey_due() and box.volume == 0


def test_messages_sealed_just_before_a_rekey_still_open(monkeypatch: pytest.MonkeyPatch) -> None:
    a1, b1 = keys(1)
    a2, b2 = keys(2)
    alice, bob = CryptoBox(a1), CryptoBox(b1)
    in_flight = [alice.encrypt(f"m{i}".encode()) for i in range(3)]
    alice.set_keys(a2)
    bob.set_keys(b2)  # (re-keyed while those were on their way)
    assert [bob.decrypt(m) for m in in_flight] == [b"m0", b"m1", b"m2"]
    with pytest.raises(ReplayError):
        bob.decrypt(in_flight[0])  # (the old key's replay window still holds)
    new = alice.encrypt(b"after")
    assert bob.decrypt(new) == b"after"
    # The new key starts its counter at 0: a different key, so no nonce is reused.
    assert struct.unpack(">Q", new[4:12])[0] == 0
    # After the grace period the old key is gone.
    late = CryptoBox(a1).encrypt(b"late")
    real = time.monotonic
    monkeypatch.setattr(cr.time, "monotonic", lambda: real() + cr.PREVIOUS_KEY_GRACE + 1)
    with pytest.raises(Exception):  # noqa: B017 - InvalidTag
        bob.decrypt(late)


async def _paired(tmp_path: Path) -> tuple[Any, Any]:
    a, b = make_node(tmp_path, "alice"), make_node(tmp_path, "bob")
    await a.start()
    await b.start()
    trust(a, b)
    trust(b, a)
    bh = b.identities["tcp"].hash_id
    await a.connect_to_peer(bh)
    assert await a.wait_for_handshake(bh, timeout=8)
    return a, b


def _starter(a: Any, b: Any) -> tuple[Any, Any]:
    """The side that starts the re-key (the tie-break), and the other one."""
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    return (a, b) if ah < bh else (b, a)


async def test_rekey_during_a_transfer_and_with_messages_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = await _paired(tmp_path)
    try:
        bh, ah = b.identities["tcp"].hash_id, a.identities["tcp"].hash_id
        pace(a, monkeypatch)
        src = tmp_path / "f.bin"
        payload = os.urandom(3 * 1024 * 1024)
        src.write_bytes(payload)
        tid = (await a.send_file(bh, src))["id"]
        assert await wait_for(lambda: tid in b._transfers and b._transfers[tid].offset > 256 * 1024)
        starter, other = _starter(a, b)
        peer = other.identities["tcp"].hash_id
        link = starter.get_link(peer)
        epoch = link.crypto.epoch
        link.crypto.keyed_at -= cr.REKEY_AFTER_SECONDS  # (an hour later)
        # Messages both ways right as the keys change.
        for i in range(5):
            await a.send_message(bh, f"to bob {i}")
            await b.send_message(ah, f"to alice {i}")
        await starter.maintain_session_keys()
        assert await wait_for(lambda: starter.get_link(peer).crypto.epoch > epoch, timeout=8)
        assert await wait_for(lambda: other.get_link(starter.identities["tcp"].hash_id)
                              .crypto.epoch > epoch, timeout=8)
        assert await wait_for(lambda: b._transfers[tid].state == "complete", timeout=30)
        assert b._incoming_paths[tid].read_bytes() == payload
        assert await wait_for(lambda: {f"to bob {i}" for i in range(5)}
                              <= {m["text"] for m in b.get_messages()}, timeout=8)
        assert await wait_for(lambda: {f"to alice {i}" for i in range(5)}
                              <= {m["text"] for m in a.get_messages()}, timeout=8)
        assert not starter.get_link(peer).crypto.rekey_due()
        # Done once: the next tick doesn't start another one.
        epoch2 = starter.get_link(peer).crypto.epoch
        await starter.maintain_session_keys()
        assert starter.get_link(peer).crypto.epoch == epoch2
    finally:
        await a.stop()
        await b.stop()


async def test_rekey_during_a_call_keeps_the_media_flowing(tmp_path: Path) -> None:
    """Call media sealed in the session (the TCP path; the direct UDP path has
    its own keys) keeps arriving across a re-key."""
    a, b = await _paired(tmp_path)
    try:
        heard: list[bytes] = []

        class Relay:
            def deliver(self, _h: str, _s: int, _d: int, data: bytes) -> bool:
                heard.append(data)
                return True

            def close(self) -> None:
                pass

        b.call_relay = Relay()
        bh = b.identities["tcp"].hash_id
        sent = [os.urandom(120) for _ in range(40)]
        starter, other = _starter(a, b)
        peer = other.identities["tcp"].hash_id
        starter.get_link(peer).crypto.keyed_at -= cr.REKEY_AFTER_SECONDS
        epoch = starter.get_link(peer).crypto.epoch
        for i, pkt in enumerate(sent):
            await a._send_call_media(bh, 50000, 50001, pkt)
            if i == 10:
                await starter.maintain_session_keys()  # (re-keyed mid-call)
            await asyncio.sleep(0.02)
        assert await wait_for(lambda: starter.get_link(peer).crypto.epoch > epoch, timeout=8)
        assert await wait_for(lambda: len(heard) == len(sent), timeout=8), len(heard)
        assert heard == sent
    finally:
        await a.stop()
        await b.stop()
