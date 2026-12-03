"""Call media on a LAN/VPN (TCP) link goes over a UDP lane, not the TCP
stream (where one lost packet held up the picture)."""

from __future__ import annotations

import asyncio
import struct
from pathlib import Path
from typing import Any

import pytest

from tests.test_e2e_nodes import make_node, trust, wait_for


async def _pair(tmp_path: Path) -> tuple[Any, Any, str, str]:
    a = make_node(tmp_path, "alice", direct_internet=False)
    b = make_node(tmp_path, "bob", direct_internet=False)
    await a.start()
    await b.start()
    trust(a, b)
    trust(b, a)
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    await a.connect_to_peer(bh)
    assert await a.wait_for_handshake(bh, timeout=10)
    assert await wait_for(lambda: b.get_link(ah) and b.get_link(ah).handshake_complete, timeout=10)
    return a, b, ah, bh


async def test_call_media_takes_the_udp_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, ah, bh = await _pair(tmp_path)
    try:
        got: list[tuple[str, bytes]] = []
        monkeypatch.setattr(b, "_handle_call_media", lambda h, body: got.append((h, body)))
        stream: list[bytes] = []
        orig = a._send_call_media_sealed

        async def sealed(link: Any, body: bytes) -> None:
            stream.append(body)
            await orig(link, body)

        monkeypatch.setattr(a, "_send_call_media_sealed", sealed)
        # Either side starting the call opens it (here the higher hash asks).
        starter = b if b._me_hash() > ah else a
        starter.ensure_media_lane(ah if starter is b else bh)
        assert await wait_for(
            lambda: a.media_lane(bh) is not None and b.media_lane(ah) is not None, timeout=10
        )
        packets = [bytes([i]) * 900 for i in range(20)] + [b"x" * 1300]  # (one needs two halves)
        for p in packets:
            a._send_call_media(bh, 50000, 50001, p)
        assert await wait_for(lambda: len(got) == len(packets), timeout=5), len(got)
        assert sorted(body[4:] for _h, body in got) == sorted(packets)
        assert all(h == ah and body[:4] == struct.pack(">HH", 50000, 50001) for h, body in got)
        assert stream == []  # (nothing went into the TCP stream)
    finally:
        await a.stop()
        await b.stop()


async def test_the_lane_dials_only_the_contacts_own_address(tmp_path: Path) -> None:
    a, b, ah, bh = await _pair(tmp_path)
    try:
        host = a._lane_host(bh)
        assert host == "127.0.0.1"
        # Whatever the contact puts in its offer, the target is the address
        # its TCP connection comes from (only the port is theirs).
        target = a._lane_target(bh, {"p": {"4": 40000}, "h": "192.168.1.1"})
        assert target == ("127.0.0.1", 40000)
        assert a._lane_target(bh, {"p": {"4": 0}}) is None
        assert a._lane_target(bh, {"p": "nope"}) is None
    finally:
        await a.stop()
        await b.stop()


async def test_without_an_answer_media_stays_on_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older version ignores the offer: no lane, media still arrives."""
    a, b, ah, bh = await _pair(tmp_path)
    try:
        async def ignore(*_args: Any) -> None:
            return None

        monkeypatch.setattr(a, "handle_lane_message", ignore)
        monkeypatch.setattr(b, "handle_lane_message", ignore)
        a.ensure_media_lane(bh)
        b.ensure_media_lane(ah)
        await asyncio.sleep(0.5)
        assert a.media_lane(bh) is None
        got: list[bytes] = []
        monkeypatch.setattr(b, "_handle_call_media", lambda _h, body: got.append(body))
        a._send_call_media(bh, 50000, 50001, b"rtp")
        assert await wait_for(lambda: got == [struct.pack(">HH", 50000, 50001) + b"rtp"], timeout=5)
    finally:
        await a.stop()
        await b.stop()


async def test_a_flood_of_offers_opens_one_connection(tmp_path: Path) -> None:
    a, b, ah, bh = await _pair(tmp_path)
    try:
        follower, leader_hash = (a, bh) if a._me_hash() > bh else (b, ah)
        assert follower.udp is not None
        before = len(follower.udp._conns)
        offer = {"k": "11" * 32, "i": "22" * 8, "p": {"4": 40000}}
        for _ in range(20):
            await follower.handle_lane_message(leader_hash, "m", offer)
        assert len(follower.udp._conns) - before <= 1
    finally:
        await a.stop()
        await b.stop()
