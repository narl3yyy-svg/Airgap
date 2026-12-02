"""0.18.3: files to a contact, the "they verified you" notice, and synced
folders that pass a change on to everyone within seconds."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Any

from tests.test_e2e_nodes import make_node, trust, wait_for
from tests.test_sync import files_in


async def test_file_arrives_when_the_download_folder_was_deleted(tmp_path: Path) -> None:
    """A download folder that no longer exists (deleted since it was chosen)
    used to make every file look like "no room" and be refused."""
    a, b = make_node(tmp_path, "alice"), make_node(tmp_path, "bob")
    await a.start()
    await b.start()
    trust(a, b)
    trust(b, a)
    try:
        bh = b.identities["tcp"].hash_id
        gone = tmp_path / "deleted" / "INCOMING"
        b._transfer_dir = gone  # (as if the folder was removed after it was chosen)
        await a.connect_to_peer(bh)
        assert await a.wait_for_handshake(bh, timeout=8)
        src = tmp_path / "photo.jpg"
        src.write_bytes(os.urandom(80_000))
        tid = (await a.send_file(bh, src))["id"]
        assert await wait_for(lambda: a._transfers[tid].state == "complete", timeout=15)
        assert (gone / "photo.jpg").read_bytes() == src.read_bytes()
    finally:
        await a.stop()
        await b.stop()
        shutil.rmtree(tmp_path / "deleted", ignore_errors=True)


async def test_each_side_learns_who_verified_them(tmp_path: Path) -> None:
    a = make_node(tmp_path, "alice", verified_only=True)
    b = make_node(tmp_path, "bob", verified_only=True)
    b_events: list[dict[str, Any]] = []

    async def b_event(e: dict[str, Any]) -> None:
        b_events.append(e)

    await a.start()
    await b.start()
    b._on_event = b_event
    trust(a, b)
    trust(b, a)
    try:
        ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
        await a.connect_to_peer(bh)
        assert await a.wait_for_handshake(bh, timeout=8)
        assert not b.trusted.get(ah).verified_me  # type: ignore[union-attr]

        # Alice verifies Bob: Bob's app is told, and asks Bob to check too.
        a.verify_contact(bh, confirm=True)
        assert await wait_for(lambda: b.trusted.get(ah).verified_me)  # type: ignore[union-attr]
        assert any(e.get("kind") == "verify_status" and e["verified_me"] and not e["verified"]
                   for e in b_events)
        assert not b.contact_verified(ah)  # (a hint only: never verifies anyone by itself)
        assert next(p for p in b.get_trusted_peers() if p["hash_id"] == ah)["verified_me"]

        # Bob checks the numbers too: now files go both ways.
        b.verify_contact(ah, confirm=True)
        assert await wait_for(lambda: a.trusted.get(bh).verified_me)  # type: ignore[union-attr]
        src = tmp_path / "doc.pdf"
        src.write_bytes(os.urandom(40_000))
        for sender, receiver in ((a, bh), (b, ah)):
            tid = (await sender.send_file(receiver, src))["id"]
            assert await wait_for(lambda s=sender, t=tid: s._transfers[t].state == "complete",
                                  timeout=15)

        # Alice takes it back: Bob's app learns that as well.
        a.unverify_contact(bh)
        assert await wait_for(lambda: not b.trusted.get(ah).verified_me)  # type: ignore[union-attr]
    finally:
        await a.stop()
        await b.stop()


async def test_a_file_put_in_a_synced_folder_reaches_everyone_by_itself(tmp_path: Path) -> None:
    """Bob syncs "Team" with Alice and John. John drops a file in his copy:
    without anyone tapping Sync now it reaches Bob and then Alice in seconds,
    and everyone sees who added it and when."""
    bob, alice, john = (make_node(tmp_path, n) for n in ("bob", "alice", "john"))
    for node in (bob, alice, john):
        await node.start()
    for member in (alice, john):
        trust(bob, member)
        trust(member, bob)
    ah, jh = (n.identities["tcp"].hash_id for n in (alice, john))
    try:
        for peer in (ah, jh):
            await bob.connect_to_peer(peer)
            assert await bob.wait_for_handshake(peer, timeout=8)
        team = tmp_path / "Team"
        team.mkdir()
        sid_a = (await bob.create_sync(ah, team, "Team"))["id"]
        sid_j = (await bob.create_sync(jh, team, "Team"))["id"]
        roots = {alice: tmp_path / "A", john: tmp_path / "J"}
        for node, sid in ((alice, sid_a), (john, sid_j)):
            assert await wait_for(lambda n=node, s=sid: s in n._syncs, timeout=8)
            await node.accept_sync(sid, roots[node])

        started = time.monotonic()
        (roots[john] / "plan.txt").write_text("from john\n")
        (roots[john] / "New folder").mkdir()
        assert await wait_for(
            lambda: (roots[alice] / "plan.txt").exists() and (roots[alice] / "New folder").is_dir(),
            timeout=20)
        assert time.monotonic() - started < 15
        assert files_in(roots[alice]) == files_in(team) == files_in(roots[john])
        for node, sid in ((alice, sid_a), (bob, sid_j)):
            got = {c["path"]: c for c in next(
                s for s in node.list_syncs() if s["id"] == sid)["activity"]}
            assert got["plan.txt"]["by"] == jh and got["plan.txt"]["name"] == "john"
            assert abs(got["plan.txt"]["at"] - time.time()) < 60

        # Alice deletes it: gone for John too, by itself.
        (roots[alice] / "plan.txt").unlink()
        assert await wait_for(lambda: not (roots[john] / "plan.txt").exists(), timeout=20)
    finally:
        for node in (bob, alice, john):
            await node.stop()


def test_an_update_installed_while_running_is_noticed(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import airgap
    from airgap.utils import update_check

    assert update_check.installed_version() == airgap.__version__
    fake = tmp_path / "__init__.py"
    fake.write_text('"""Airgap."""\n\n__version__ = "9.9.9"\n')
    monkeypatch.setattr(airgap, "__file__", str(fake))
    assert update_check.installed_version() == "9.9.9"


def test_call_video_too_big_for_one_datagram_goes_in_two(tmp_path: Path) -> None:
    """A ~1200-byte video packet didn't fit one direct-UDP datagram and fell
    back to the ordered stream (the screen share froze): now it's split."""
    import struct as _struct

    node = make_node(tmp_path, "alice")
    sent: list[bytes] = []

    class FakeUdp:
        def send_datagram(self, _peer: str, body: bytes) -> bool:
            if len(body) > 1100:
                return False
            sent.append(body)
            return True

    node.tcp_transport = FakeUdp()  # type: ignore[assignment]
    packet = _struct.pack(">HH", 50000, 51000) + os.urandom(1196)
    assert node._send_media_halves("p", packet)
    assert len(sent) == 2

    got: list[tuple[int, int, bytes]] = []

    class FakeRelay:
        def deliver(self, _h: str, src: int, dst: int, payload: bytes) -> bool:
            got.append((src, dst, payload))
            return True

    node.call_relay = FakeRelay()
    node._handle_call_media("c" * 32, sent[1])  # (out of order is fine)
    assert not got
    node._handle_call_media("c" * 32, sent[0])
    assert got == [(50000, 51000, packet[4:])]
    node._handle_call_media("c" * 32, packet)  # (an ordinary one still works)
    assert len(got) == 2


async def test_big_folder_goes_as_lode_and_is_unpacked(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Where Lode is installed, a folder over the limit travels as .lode and
    the receiving side (with Lode) unpacks it and removes the archive."""
    import pytest

    from airgap.utils import lode

    if not lode.find_lode():
        pytest.skip("Lode isn't installed here")
    monkeypatch.setattr(lode, "LODE_OVER", 10)  # ("big" for the test)
    a, b = make_node(tmp_path, "alice"), make_node(tmp_path, "bob")
    await a.start()
    await b.start()
    trust(a, b)
    trust(b, a)
    try:
        bh = b.identities["tcp"].hash_id
        await a.connect_to_peer(bh)
        assert await a.wait_for_handshake(bh, timeout=8)
        src = tmp_path / "Holiday"
        (src / "day 1").mkdir(parents=True)
        (src / "day 1" / "beach.jpg").write_bytes(os.urandom(50_000))
        (src / "empty").mkdir()
        result = await a.send_folder(bh, src)
        assert result is not None and result["filename"] == "Holiday.lode"
        incoming = b._transfer_dir
        ok = await wait_for(lambda: (incoming / "Holiday" / "day 1" / "beach.jpg").is_file(),
                            timeout=30)
        assert ok, (sorted(str(p) for p in incoming.rglob("*")),
                    {t.filename: (t.state, t.metadata) for t in b._transfers.values()},
                    {t.filename: (t.state, t.metadata) for t in a._transfers.values()})
        assert (incoming / "Holiday" / "day 1" / "beach.jpg").read_bytes() == (
            src / "day 1" / "beach.jpg").read_bytes()
        assert (incoming / "Holiday" / "empty").is_dir()
        assert await wait_for(lambda: not (incoming / "Holiday.lode").exists(), timeout=5)
        tb = b._transfers[result["id"]]
        assert tb.metadata.get("unpacked_to", "").endswith("Holiday")
    finally:
        await a.stop()
        await b.stop()


async def test_a_lode_that_unpacks_bigger_than_the_free_space_stays_packed(
    tmp_path: Path, monkeypatch  # type: ignore[no-untyped-def]
) -> None:
    """A few KB of .lode can unpack to gigabytes (an archive bomb): it's only
    unpacked if that fits on the disk with room to spare."""
    import asyncio as _asyncio
    import collections

    import pytest

    from airgap.utils import lode

    cmd = lode.find_lode()
    if not cmd:
        pytest.skip("Lode isn't installed here")
    src = tmp_path / "Zeros"
    src.mkdir()
    (src / "zeros.bin").write_bytes(bytes(64 * 1024 * 1024))
    archive = await lode.create_archive(cmd, src, tmp_path / "work")
    assert archive.stat().st_size < 1024 * 1024  # (64 MB of zeros packs tiny)
    assert await lode.unpacked_size(cmd, archive) >= 64 * 1024 * 1024
    dest = tmp_path / "in"
    dest.mkdir()
    usage = collections.namedtuple("usage", "total used free")
    monkeypatch.setattr(lode.shutil, "disk_usage", lambda _p: usage(10**9, 10**9, 100 * 1024**2))
    with pytest.raises(lode.LodeError, match="more than this disk has free"):
        await lode.extract_archive(cmd, archive, dest)
    assert list(dest.iterdir()) == []  # (nothing written)
    monkeypatch.undo()
    made = await lode.extract_archive(cmd, archive, dest)
    assert [p.name for p in made] == ["Zeros"]
    await _asyncio.sleep(0)
