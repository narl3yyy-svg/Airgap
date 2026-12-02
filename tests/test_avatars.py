"""Profile pictures go only to trusted contacts, and only real, small images."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from airgap.core.avatars import MAX_AVATAR, OWN, check_avatar
from airgap.core.protocol.messages import MessageType, encode_payload
from tests.test_e2e_nodes import make_node, trust, wait_for

JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF" + bytes(500) + b"\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(300)


def test_only_small_real_pictures() -> None:
    assert len(check_avatar(JPEG)) == 64
    check_avatar(PNG)
    for bad in (b"", b"<svg onload=alert(1)>", b"GIF89a" + bytes(10), JPEG[:3] + bytes(MAX_AVATAR)):
        with pytest.raises(ValueError):
            check_avatar(bad)


async def test_contacts_get_your_picture_and_its_removal(tmp_path: Path) -> None:
    a, b = make_node(tmp_path, "alice"), make_node(tmp_path, "bob")
    b_events: list[dict[str, Any]] = []

    async def on_b(e: dict[str, Any]) -> None:
        b_events.append(e)

    await a.start()
    await b.start()
    b._on_event = on_b
    trust(a, b)
    trust(b, a)
    try:
        ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
        sha = a.avatars.put(OWN, JPEG)
        await a.connect_to_peer(bh)
        assert await a.wait_for_handshake(bh, timeout=8)
        # On connecting, Bob learns the fingerprint and fetches the picture.
        assert await wait_for(lambda: b.avatars.sha(ah) == sha, timeout=8)
        assert b.avatars.get(ah) == JPEG
        assert next(p for p in b.get_trusted_peers() if p["hash_id"] == ah)["avatar"] == sha
        assert any(e.get("kind") == "avatar" for e in b_events)

        # A new picture, then none.
        sha2 = a.avatars.put(OWN, PNG)
        await a.avatar_changed()
        assert await wait_for(lambda: b.avatars.sha(ah) == sha2, timeout=8)
        a.avatars.drop(OWN)
        await a.avatar_changed()
        assert await wait_for(lambda: b.avatars.get(ah) is None, timeout=8)
    finally:
        await a.stop()
        await b.stop()


async def test_a_picture_that_isnt_one_or_doesnt_match_is_ignored(tmp_path: Path) -> None:
    a, b = make_node(tmp_path, "alice"), make_node(tmp_path, "bob")
    await a.start()
    await b.start()
    trust(a, b)
    trust(b, a)
    try:
        ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
        await a.connect_to_peer(bh)
        assert await a.wait_for_handshake(bh, timeout=8)
        link = a.get_link(bh)
        assert link is not None
        for body in (
            # (a hash that doesn't match)
            {"op": "avatar", "sha": "0" * 64, "data": base64.b64encode(JPEG).decode()},
            {"op": "avatar", "sha": check_avatar(JPEG),
             "data": base64.b64encode(b"<svg/>").decode()},  # not a picture
        ):
            packet = a._seal(link, MessageType.PAIR, encode_payload(body))
            await a._send_raw(link.transport_peer_id, link.transport, packet)
        await wait_for(lambda: False, timeout=1)
        assert b.avatars.get(ah) is None
    finally:
        await a.stop()
        await b.stop()
