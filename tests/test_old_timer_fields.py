"""Messages and files saved by versions that still had disappearing-message
timers load as ordinary ones: the old fields are ignored, nothing expires."""

from __future__ import annotations

import time
from pathlib import Path

from airgap.core.messaging.models import ChatMessage
from tests.test_e2e_nodes import make_node


async def test_messages_with_an_old_timer_are_kept(tmp_path: Path) -> None:
    node = make_node(tmp_path, "alice")
    peer = "b" * 32
    msg = ChatMessage.create(sender_hash=peer, recipient_hash="c" * 32,
                             text="from 0.17", transport="tcp")
    msg.metadata.update({"ttl": 60, "expires_at": time.time() - 3600})  # (ran out an hour ago)
    node._messages.append(msg)
    node.save_message_history()

    again = make_node(tmp_path, "alice")
    again.load_message_history()
    texts = [m["text"] for m in again.get_messages(peer=peer)]
    assert texts == ["from 0.17"]
