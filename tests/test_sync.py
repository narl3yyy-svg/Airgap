"""Folder sync: two-way, conflicts, deletes to trash, and what a contact can't do."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from airgap.core.messaging.sync import META_DIR, _vv_cmp, clean_rel
from airgap.core.protocol.messages import encode_payload
from tests.test_e2e_nodes import make_node, trust, wait_for


def files_in(root: Path) -> dict[str, bytes]:
    out = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root).as_posix()
        if path.is_file() and not rel.startswith(META_DIR):
            out[rel] = path.read_bytes()
    return out


def test_contact_paths_are_checked() -> None:
    assert clean_rel("a/b.txt") == "a/b.txt"
    for bad in ("../x", "a/../../x", "/etc/passwd", "C:/x", "a\\b", "", ".", "a//b/../c",
                f"{META_DIR}/trash/x", "a/ b", "x\x00y", "a" * 2000, 5, None):
        assert clean_rel(bad) is None, bad


def test_version_vectors() -> None:
    assert _vv_cmp({"a": 2}, {"a": 1}) == 1
    assert _vv_cmp({"a": 1}, {"a": 1, "b": 1}) == -1
    assert _vv_cmp({"a": 2, "b": 1}, {"a": 1, "b": 2}) == 2
    assert _vv_cmp({}, {}) == 0


@pytest.fixture
async def synced(tmp_path: Path):  # type: ignore[no-untyped-def]
    a, b = make_node(tmp_path, "alice"), make_node(tmp_path, "bob")
    await a.start()
    await b.start()
    trust(a, b)
    trust(b, a)
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    await a.connect_to_peer(bh)
    assert await a.wait_for_handshake(bh, timeout=8)
    root_a, root_b = tmp_path / "A", tmp_path / "B"
    (root_a / "docs").mkdir(parents=True)
    (root_a / "hello.txt").write_text("hello\n")
    (root_a / "docs" / "big.bin").write_bytes(os.urandom(300_000))
    sync = await a.create_sync(bh, root_a, "Shared")
    sid = sync["id"]
    assert await wait_for(lambda: sid in b._syncs and b._syncs[sid].state == "offered")
    assert b.list_syncs(ah)[0]["name"] == "Shared"
    await b.accept_sync(sid, root_b)
    assert await wait_for(lambda: files_in(root_b) == files_in(root_a), timeout=20)
    yield a, b, sid, root_a, root_b
    await a.stop()
    await b.stop()


async def test_changes_and_deletes_flow_both_ways(synced) -> None:  # type: ignore[no-untyped-def]
    a, b, sid, root_a, root_b = synced
    assert a._syncs[sid].state == "active" and b._syncs[sid].state == "active"
    (root_a / "hello.txt").write_text("hello again\n")
    (root_a / "new" / "deep").mkdir(parents=True)
    (root_a / "new" / "deep" / "n.txt").write_text("new file")
    await a.sync_now(sid)
    assert await wait_for(lambda: files_in(root_b) == files_in(root_a), timeout=20)
    # A delete on B: gone on A too, but kept in A's trash.
    (root_b / "docs" / "big.bin").unlink()
    await b.sync_now(sid)
    assert await wait_for(lambda: not (root_a / "docs" / "big.bin").exists(), timeout=20)
    assert list((root_a / META_DIR / "trash").rglob("big.bin"))
    assert (root_a / "docs").is_dir()  # (the folder itself still exists on B: kept)
    # Edits from B come back to A.
    (root_b / "hello.txt").write_text("from bob\n")
    await b.sync_now(sid)
    assert await wait_for(lambda: (root_a / "hello.txt").read_text() == "from bob\n", timeout=20)
    # Nothing changed: a sync round starts no transfer. (Compared by id:
    # finished transfers may be tidied away meanwhile.)
    before = set(a._transfers) | set(b._transfers)
    await a.sync_now(sid)
    await b.sync_now(sid)
    assert not (set(a._transfers) | set(b._transfers)) - before


async def test_conflicting_edits_keep_both_versions(synced) -> None:  # type: ignore[no-untyped-def]
    a, b, sid, root_a, root_b = synced
    (root_a / "hello.txt").write_text("alice's edit\n")
    (root_b / "hello.txt").write_text("bob's edit\n")
    await a._scan(a._syncs[sid])
    await b._scan(b._syncs[sid])
    await a.sync_now(sid)
    await b.sync_now(sid)

    def converged() -> bool:
        fa, fb = files_in(root_a), files_in(root_b)
        return fa == fb and len(fa) == 3

    for _ in range(4):
        if await wait_for(converged, timeout=6):
            break
        await a.sync_now(sid)
        await b.sync_now(sid)
    assert converged(), (sorted(files_in(root_a)), sorted(files_in(root_b)))
    contents = {v for k, v in files_in(root_a).items() if "hello" in k}
    assert contents == {b"alice's edit\n", b"bob's edit\n"}  # nothing lost
    assert any("conflict" in k for k in files_in(root_a))


async def test_a_contact_cannot_escape_the_folder_or_take_files(  # type: ignore[no-untyped-def]
    synced, tmp_path: Path
) -> None:
    a, b, sid, root_a, root_b = synced
    ah = a.identities["tcp"].hash_id
    evil = {"sha": "0" * 64, "size": 3, "mtime": 1, "vv": {ah: 99}, "del": False}
    tomb = {"sha": "", "size": 0, "mtime": 0, "vv": {ah: 99}, "del": True}
    outside = tmp_path / "outside.txt"
    outside.write_text("keep me")
    await b._merge_remote(b._syncs[sid], {
        "../outside.txt": tomb, "/etc/passwd": evil, f"{META_DIR}/x": evil, "a\\b": evil,
    })
    assert outside.read_text() == "keep me"
    assert not b._sync_queue.get(sid)
    # A file is only sent if it is in the index with exactly that hash.
    before = len(a._transfers)
    for path, sha in (("hello.txt", "1" * 64), ("../../etc/passwd", "1" * 64),
                      ("missing.txt", "2" * 64)):
        await a._handle_sync(
            b.identities["tcp"].hash_id,
            encode_payload({"op": "get", "id": sid, "path": path, "sha": sha}),
        )
    assert len(a._transfers) == before
    # An offer for a file B didn't ask for is refused.
    assert b.sync_offer_target(ah, {"id": sid, "path": "x.txt", "sha": "3" * 64}, 5) is None
    # Another contact can't touch this sync.
    c = make_node(tmp_path, "carol")
    c.identities["tcp"] = c.identity_store.load_or_create("carol", "tcp")
    await b._handle_sync(
        c.identities["tcp"].hash_id,
        encode_payload({"op": "index", "id": sid, "files": {"hello.txt": tomb}}),
    )
    assert (root_b / "hello.txt").exists()


async def test_stop_on_one_side_stops_the_other(synced) -> None:  # type: ignore[no-untyped-def]
    a, b, sid, root_a, root_b = synced
    assert await a.remove_sync(sid)
    assert await wait_for(lambda: b._syncs[sid].state == "stopped")
    assert files_in(root_b) and files_in(root_a)  # files stay


def test_a_link_inside_the_synced_folder_leads_nowhere(tmp_path: Path) -> None:
    from airgap.core.messaging.sync import inside_root

    root = tmp_path / "Sync"
    (root / "photos").mkdir(parents=True)
    outside = tmp_path / "home"
    outside.mkdir()
    (root / "docs").symlink_to(outside, target_is_directory=True)
    assert inside_root(root, "photos/a.jpg") == root / "photos" / "a.jpg"
    assert inside_root(root, "docs/.bashrc") is None  # (through the link: refused)
    assert inside_root(root, "docs") is None
    assert clean_rel(META_DIR.upper() + "/x") is None  # (case-insensitive disks)


async def test_an_invite_cant_take_over_another_contacts_folder(tmp_path: Path) -> None:
    from airgap.core.messaging.sync import SyncFolder

    node = make_node(tmp_path, "alice")
    family = tmp_path / "Sync" / "Family Photos"
    family.mkdir(parents=True)
    node._syncs["a" * 16] = SyncFolder(id="a" * 16, peer="b" * 32, name="Family Photos",
                                       root=str(family), state="active")
    node._syncs["c" * 16] = SyncFolder(id="c" * 16, peer="d" * 32, name="Family Photos",
                                       root="", state="offered")
    for path in (family, family / "inside", family.parent):
        with pytest.raises(ValueError, match="already synced"):
            await node.accept_sync("c" * 16, path)


async def test_who_changed_what_in_a_folder_shared_with_two_contacts(tmp_path: Path) -> None:
    """Bob shares "TEST" with Alice and John. John adds a photo: all three see
    John's change with its time, and Bob's own changes with theirs."""
    bob, alice, john = (make_node(tmp_path, n) for n in ("bob", "alice", "john"))
    for node in (bob, alice, john):
        await node.start()
    for member in (alice, john):
        trust(bob, member)
        trust(member, bob)
    bh, ah, jh = (n.identities["tcp"].hash_id for n in (bob, alice, john))
    try:
        for peer in (ah, jh):
            await bob.connect_to_peer(peer)
            assert await bob.wait_for_handshake(peer, timeout=8)
        test = tmp_path / "TEST"
        test.mkdir()
        (test / "readme.txt").write_text("from bob\n")
        sid_a = (await bob.create_sync(ah, test, "TEST"))["id"]
        sid_j = (await bob.create_sync(jh, test, "TEST"))["id"]
        roots = {alice: tmp_path / "A", john: tmp_path / "J"}
        for node, sid in ((alice, sid_a), (john, sid_j)):
            assert await wait_for(lambda n=node, s=sid: s in n._syncs, timeout=8)
            await node.accept_sync(sid, roots[node])
        assert await wait_for(lambda: all(
            files_in(r) == files_in(test) for r in roots.values()), timeout=20)

        def changes(node, sid):  # type: ignore[no-untyped-def]
            return next(s for s in node.list_syncs() if s["id"] == sid)["activity"]

        def listed(node, sid):  # type: ignore[no-untyped-def]
            return [(c["path"], c["by"], c["action"], c["name"]) for c in changes(node, sid)]

        # Bob's own file: everyone sees it with its time (Bob sees "You").
        assert listed(bob, sid_a) == [("readme.txt", bh, "added", "You")]
        for node, sid in ((alice, sid_a), (john, sid_j)):
            assert listed(node, sid) == [("readme.txt", bh, "added", "bob")]
            assert abs(changes(node, sid)[0]["at"] - time.time()) < 60

        # John adds a photo: it reaches Bob, then Alice (through Bob's device).
        (roots[john] / "photo.jpg").write_bytes(os.urandom(50_000))
        await john.sync_now(sid_j)
        assert await wait_for(lambda: (test / "photo.jpg").exists(), timeout=20)
        await bob.sync_now(sid_a)
        assert await wait_for(lambda: (roots[alice] / "photo.jpg").exists(), timeout=20)
        for node, sid, name in ((bob, sid_a, "john"), (bob, sid_j, "john"),
                                (alice, sid_a, "john"), (john, sid_j, "You")):
            got = [c for c in changes(node, sid) if c["path"] == "photo.jpg"]
            assert [(c["path"], c["by"], c["action"], c["name"]) for c in got] == [
                ("photo.jpg", jh, "added", name)], (node.config.name, got)
            assert abs(got[0]["at"] - time.time()) < 60

        # Bob adds a note and another photo: listed for everyone too.
        (test / "note.txt").write_text("bob's note\n")
        (test / "bob.jpg").write_bytes(os.urandom(10_000))
        for sid in (sid_a, sid_j):
            await bob.sync_now(sid)
        assert await wait_for(lambda: all(
            (r / "note.txt").exists() and (r / "bob.jpg").exists() for r in roots.values()),
            timeout=20)
        for node, sid in ((bob, sid_a), (alice, sid_a), (john, sid_j)):
            assert {c["path"] for c in changes(node, sid)} == {
                "readme.txt", "photo.jpg", "note.txt", "bob.jpg"}, node.config.name
    finally:
        for node in (bob, alice, john):
            await node.stop()


async def test_a_member_cannot_pass_off_a_change_as_someone_elses(tmp_path: Path) -> None:
    from airgap.core.messaging.sync import SyncFolder

    bob = make_node(tmp_path, "bob")
    alice, john, me = "a" * 32, "c" * 32, "e" * 32
    root = tmp_path / "TEST"
    root.mkdir()
    bob._syncs["1" * 16] = SyncFolder(id="1" * 16, peer=alice, name="TEST", root=str(root),
                                      state="active", owner=me)
    entry = {"sha": "", "size": 0, "mtime": 0, "vv": {alice: 1}, "del": True,
             "by": john, "who": "John", "at": int(time.time()) + 10**6}
    await bob._merge_locked(bob._syncs["1" * 16], {"x.txt": entry})
    stored = bob._index("1" * 16)["x.txt"]
    assert stored["by"] == alice  # (Alice can only report her own changes)
    assert stored["at"] <= time.time()  # (and not from the future)


async def test_folders_sync_even_when_empty(synced) -> None:  # type: ignore[no-untyped-def]
    """An empty folder made on either side appears on the other; deleting the
    last file in a folder keeps the folder; deleting a folder removes it."""
    a, b, sid, root_a, root_b = synced
    # Made on the invited side (a phone adding blank folders): reaches the owner.
    (root_b / "Photos" / "2026").mkdir(parents=True)
    (root_b / "Empty").mkdir()
    await b.sync_now(sid)
    assert await wait_for(
        lambda: (root_a / "Photos" / "2026").is_dir() and (root_a / "Empty").is_dir(), timeout=20)
    changes = next(s for s in a.list_syncs() if s["id"] == sid)["activity"]
    assert {(c["path"], c["action"], c.get("dir")) for c in changes} >= {
        ("Photos/2026", "added", True), ("Empty", "added", True)}

    # Made by the owner: reaches the other side too.
    (root_a / "Owner folder").mkdir()
    await a.sync_now(sid)
    assert await wait_for(lambda: (root_b / "Owner folder").is_dir(), timeout=20)

    # The last file in a folder deleted: the folder stays on both sides.
    (root_a / "Empty" / "note.txt").write_text("x")
    await a.sync_now(sid)
    assert await wait_for(lambda: (root_b / "Empty" / "note.txt").exists(), timeout=20)
    (root_b / "Empty" / "note.txt").unlink()
    await b.sync_now(sid)
    assert await wait_for(lambda: not (root_a / "Empty" / "note.txt").exists(), timeout=20)
    await a.sync_now(sid)
    await b.sync_now(sid)
    assert (root_a / "Empty").is_dir() and (root_b / "Empty").is_dir()

    # A folder deleted: gone on the other side as well.
    (root_b / "Photos" / "2026").rmdir()
    (root_b / "Photos").rmdir()
    await b.sync_now(sid)
    assert await wait_for(lambda: not (root_a / "Photos").exists(), timeout=20)
    assert next(s for s in a.list_syncs() if s["id"] == sid)["files"] == len(
        [p for p in root_a.rglob("*") if p.is_file() and META_DIR not in p.parts])


def test_folder_entries_from_a_contact_are_checked() -> None:
    from airgap.core.messaging.sync import _clean_entry

    vv = {"a" * 32: 1}
    assert _clean_entry({"vv": vv, "dir": True}) == {
        "sha": "", "size": 0, "mtime": 0, "vv": vv, "del": False, "dir": True}
    # (a file still needs its hash; "dir" must be exactly true)
    assert _clean_entry({"vv": vv}) is None
    assert _clean_entry({"vv": vv, "dir": "yes"}) is None


async def test_a_version_we_already_have_is_not_fetched_again(tmp_path: Path) -> None:
    """Their list can come twice while a file downloads (a sync round and a
    reconnect at once): the second copy in the queue must not fetch that
    version again (it showed as "changed" right after "added")."""
    from airgap.core.messaging.sync import SyncFolder

    node = make_node(tmp_path, "alice")
    peer = "b" * 32
    root = tmp_path / "F"
    root.mkdir()
    (root / "a.txt").write_text("x")
    sid = "1" * 16
    node._syncs[sid] = SyncFolder(id=sid, peer=peer, name="F", root=str(root), state="active",
                                  owner=peer)
    entry = {"sha": "c" * 64, "size": 1, "mtime": 1, "vv": {peer: 1}, "del": False,
             "by": peer, "who": "Bob", "at": 1}
    node._index(sid)["a.txt"] = dict(entry)
    node._sync_queue[sid] = {"a.txt": dict(entry)}
    asked: list[dict[str, object]] = []

    async def record(_peer: str, data: dict[str, object]) -> bool:
        asked.append(data)
        return True

    node._peer_ready = lambda _p: True  # type: ignore[method-assign]
    node._send_sync = record  # type: ignore[method-assign]
    await node._request_files(node._syncs[sid])
    assert asked == []  # (same version: not asked for)

    node._sync_queue[sid] = {"a.txt": {**entry, "vv": {peer: 2}, "sha": "d" * 64}}
    await node._request_files(node._syncs[sid])
    assert [a["op"] for a in asked] == ["get"]  # (a newer one is)
