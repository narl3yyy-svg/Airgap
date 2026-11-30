"""Pytest fixtures — keep unit tests out of ~/.airgap."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AIRGAP_DATA_DIR", str(tmp_path))


@pytest.fixture(autouse=True)
def offline_network(monkeypatch, request):
    """Tests never use this computer's real internet presence: no real STUN
    server, and none of its global IPv6 addresses. On a computer with a public
    IPv4 or IPv6 address a real punch would race the paths a test sets up.
    (Tests of those functions themselves are marked ``real_network``.)"""
    if request.node.get_closest_marker("real_network"):
        return
    import airgap.utils.network as network
    from airgap.transports.udp import UdpEndpoint

    async def offline(self, timeout: float = 1.5):  # type: ignore[no-untyped-def]
        return {}

    monkeypatch.setattr(UdpEndpoint, "refresh_mapping", offline)
    monkeypatch.setattr(network, "global_ipv6_addresses", lambda: [])
