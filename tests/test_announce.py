"""Manual announce transport validation tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from airgap.core.identity import Identity
from airgap.core.messaging.announce import AnnounceError, AnnounceMixin


class _AnnounceBackend(AnnounceMixin):
    def __init__(self) -> None:
        self._init_announce()
        self.tcp_transport = MagicMock()
        self.tcp_transport.discovery_port = 7826
        self.tcp_transport.broadcast_discovery = AsyncMock(return_value=True)
        self.serial_transport = MagicMock()
        self.serial_transport.broadcast = AsyncMock()
        self.serial_transport.send = AsyncMock()
        self.serial_transport.peers = MagicMock(
            return_value=[MagicMock(peer_id="serial-peer-1")]
        )
        self.identities = {"tcp": Identity.generate("node-a", "tcp")}
        self.config = MagicMock(tcp_port=7825, lan_ip="10.0.0.5")
        self.discovery = MagicMock()
        self._on_peer_discovered = None
        self._running = True

    def serial_on(self) -> bool:
        return bool(self.config.enable_serial)


@pytest.mark.asyncio
async def test_announce_tcp_broadcasts() -> None:
    backend = _AnnounceBackend()
    announced = await backend.announce("tcp")
    assert announced == ["tcp"]
    assert backend.tcp_transport.broadcast_discovery.await_count == 3


@pytest.mark.asyncio
async def test_announce_serial_sends_private_beacons_only() -> None:
    """Announce on the radio sends private beacons (unacknowledged broadcasts),
    never our identity."""
    backend = _AnnounceBackend()
    backend.send_radio_beacon = AsyncMock(return_value=True)  # type: ignore[attr-defined]
    announced = await backend.announce("serial")
    assert announced == ["serial"]
    assert backend.send_radio_beacon.await_count == 3  # type: ignore[attr-defined]
    backend.send_radio_beacon.assert_awaited_with(force=True)  # type: ignore[attr-defined]
    assert backend.serial_transport.broadcast.await_count == 0
    assert backend.serial_transport.send.await_count == 0


@pytest.mark.asyncio
async def test_announce_tcp_requires_discovery_socket() -> None:
    backend = _AnnounceBackend()
    backend.tcp_transport.broadcast_discovery = AsyncMock(return_value=False)
    with pytest.raises(AnnounceError, match="UDP discovery socket"):
        await backend.announce("tcp")


@pytest.mark.asyncio
async def test_announce_serial_requires_transport() -> None:
    backend = _AnnounceBackend()
    backend.identities["serial"] = Identity.generate("node-b", "serial")
    backend.serial_transport = None
    backend.config.enable_serial = False
    with pytest.raises(AnnounceError, match="Serial is disabled"):
        await backend.announce("serial")


@pytest.mark.asyncio
async def test_announce_rejects_unknown_transport() -> None:
    backend = _AnnounceBackend()
    with pytest.raises(AnnounceError, match="Unknown transport"):
        await backend.announce("bluetooth")