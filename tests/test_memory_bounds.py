"""Memory that only grew (found with scripts/soak_memory.py), and the chat
history written off the event loop."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from airgap.core.messaging import store as store_mod
from airgap.core.messaging.models import ChatMessage, FileTransfer, TransferState
from airgap.core.messaging.store import MessageStore
from tests.test_e2e_nodes import make_node


def _msg(text: str, *, age_h: float = 0.0, tid: str = "") -> ChatMessage:
    return ChatMessage(
        id=uuid.uuid4().hex, sender_hash="a" * 32, recipient_hash="b" * 32, text=text,
        transport="tcp", timestamp=time.time() - age_h * 3600,
        metadata={"transfer_id": tid} if tid else {},
    )


def _transfer(tid: str, state: TransferState, tmp_path: Path) -> FileTransfer:
    return FileTransfer(
        id=tid, sender_hash="a" * 32, recipient_hash="b" * 32, filename="f.bin",
        path=tmp_path / "f.bin", size=1, sha256="", transport="tcp", state=state,
    )


def test_expired_messages_take_their_finished_transfers_along(tmp_path: Path) -> None:
    node = make_node(tmp_path, "alice")
    node.config.message_retention_hours = 24
    old_done, old_running, new_done = "t-old-done", "t-old-running", "t-new-done"
    states = (
        (old_done, TransferState.COMPLETE), (old_running, TransferState.TRANSFERRING),
        (new_done, TransferState.COMPLETE),
    )
    for tid, state in states:
        node._transfers[tid] = _transfer(tid, state, tmp_path)
        node._incoming_paths[tid] = tmp_path / tid
    node._messages = [
        _msg("old file", age_h=48, tid=old_done),
        _msg("old, still sending", age_h=48, tid=old_running),
        _msg("new file", tid=new_done),
        _msg("hello"),
    ]
    node._prune_messages()
    assert [m.text for m in node._messages] == ["new file", "hello"]
    assert old_done not in node._transfers and old_done not in node._incoming_paths
    assert old_running in node._transfers  # (not finished: never dropped)
    assert new_done in node._transfers  # (its message is still there)


def test_history_in_memory_is_capped(tmp_path: Path, monkeypatch: Any) -> None:
    from airgap.core.messaging import backend as backend_mod

    monkeypatch.setattr(backend_mod, "MAX_STORED_MESSAGES", 50)
    node = make_node(tmp_path, "alice")
    node._messages = [_msg(f"m{i}") for i in range(120)]
    node._prune_messages()
    assert len(node._messages) == 50
    assert node._messages[-1].text == "m119"  # (the newest kept)


def test_an_older_snapshot_never_replaces_a_newer_one(tmp_path: Path) -> None:
    store = MessageStore(tmp_path / "messages.json")
    seq_old, old = store.snapshot([_msg("old")])
    seq_new, new = store.snapshot([_msg("old"), _msg("new")])
    store.write(seq_new, new)
    store.write(seq_old, old)  # (a slower worker thread finishing late)
    assert [m.text for m in store.load()] == ["old", "new"]


def test_clearing_drops_a_write_in_flight(tmp_path: Path) -> None:
    store = MessageStore(tmp_path / "messages.json")
    seq, items = store.snapshot([_msg("secret")])
    store.clear()  # ("Keep messages: until restart", or chats deleted)
    store.write(seq, items)
    assert store.load() == []
    assert not (tmp_path / "messages.json").exists()


async def test_saving_while_chatting_happens_off_the_event_loop(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import asyncio
    import threading

    node = make_node(tmp_path, "alice")
    threads: list[str] = []
    real = store_mod.save_json

    def record(path: Path, data: Any, **kw: Any) -> bool:
        threads.append(threading.current_thread().name)
        return bool(real(path, data, **kw))

    monkeypatch.setattr(store_mod, "save_json", record)
    node._messages = [_msg("hello")]
    node._persist_messages()
    for _ in range(60):
        await asyncio.sleep(0.05)
        if threads and node._message_store.path.exists():  # (written by an atomic replace)
            break
    assert threads and threads[0] != threading.main_thread().name
    assert [m.text for m in node._message_store.load()] == ["hello"]


def test_the_throttle_never_delays_a_new_keep_messages_setting(tmp_path: Path) -> None:
    node = make_node(tmp_path, "alice")
    node.config.message_retention_hours = 24 * 365
    node._messages = [_msg("a week old", age_h=24 * 7), _msg("new")]
    node._prune_messages(throttle=True)  # (a check just happened)
    assert len(node._messages) == 2
    node.config.message_retention_hours = 24  # Settings: keep 1 day
    node._prune_messages(throttle=True)  # within the minute, yet applied at once
    assert [m.text for m in node._messages] == ["new"]
