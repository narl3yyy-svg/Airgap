"""Transfer stability and connection guard tests."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from airgap.core.messaging.backend import MessagingBackend, NodeConfig
from airgap.core.messaging.links import PeerLink
from airgap.core.messaging.models import FileTransfer, TransferState


@pytest.fixture
def backend() -> MessagingBackend:
    b = MessagingBackend(NodeConfig(name="test-node"))
    b._init_transfer()
    b._init_ping()
    b._init_connect()
    return b


@pytest.mark.asyncio
async def test_complete_handshake_skips_ping_during_transfer(
    backend: MessagingBackend,
) -> None:
    hash_id = "b" * 32
    link = PeerLink(
        hash_id=hash_id,
        transport_peer_id="peer-2",
        transport="tcp",
        address="127.0.0.1:7825",
        public_key=b"\x00" * 32,
        peer_name="peer",
        handshake_complete=False,
    )
    backend.register_link(link)
    backend.identities["tcp"] = backend.identity_store.load_or_create("test", "tcp")
    backend._transfers["t1"] = FileTransfer(
        id="t1",
        sender_hash="sender",
        recipient_hash=hash_id,
        filename="big.bin",
        path=Path("/tmp/big.bin"),
        size=1024,
        sha256="",
        transport="tcp",
        state=TransferState.TRANSFERRING,
    )
    backend.ping_peer = AsyncMock()
    backend._on_link_up = None
    backend._on_peer_metrics = None

    await backend._complete_handshake(hash_id, "peer")
    backend.ping_peer.assert_not_called()


def test_transfer_cooldown(backend: MessagingBackend) -> None:
    hash_id = "c" * 32
    assert backend.in_transfer_cooldown(hash_id) is False
    backend._mark_transfer_cooldown(hash_id)
    assert backend.in_transfer_cooldown(hash_id) is True
