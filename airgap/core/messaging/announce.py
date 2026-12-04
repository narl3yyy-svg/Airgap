"""Announce and discovery mixin."""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING

from airgap.core.messaging.constants import DISCOVERY_PORT
from airgap.core.messaging.lan import is_lan_beacon
from airgap.core.protocol.signed import sign_payload
from airgap.utils.logging import get_logger
from airgap.utils.network import on_our_network, primary_ipv4
from airgap.utils.tasks import spawn

if TYPE_CHECKING:
    from airgap.core.messaging.backend import MessagingBackend

log = get_logger(__name__)

ANNOUNCE_BURSTS = 3
ANNOUNCE_BURST_DELAY = 0.12
REPLY_INTERVAL = 20.0  # answer a given address at most this often
# Devices are only ever found by hand: pressing Announce (or Find by IP) makes
# this device visible, and it answers other devices' announces, for 10 minutes.
# Nothing is announced on a timer, at startup or when the network changes.
DISCOVERABLE_AFTER_MANUAL = 600.0


class AnnounceError(Exception):
    """Raised when a manual announce cannot be sent on the requested transport."""

    def __init__(self, transport: str, reason: str) -> None:
        self.transport = transport
        self.reason = reason
        super().__init__(reason)


async def resolve_peer_address(host: str) -> str:
    """Accept a LAN/VPN/public IP or hostname; return an IP to send to."""
    import ipaddress
    import socket

    cleaned = (host or "").strip().strip("[]")
    if not cleaned or len(cleaned) > 253:
        raise AnnounceError("tcp", "Enter an IP address or hostname")
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                cleaned, None, family=socket.AF_INET, type=socket.SOCK_DGRAM
            )
        except OSError as exc:
            raise AnnounceError("tcp", f"Cannot resolve {cleaned}") from exc
        if not infos:  # pragma: no cover - getaddrinfo raises instead
            raise AnnounceError("tcp", f"Cannot resolve {cleaned}") from None
        ip = ipaddress.ip_address(infos[0][4][0])
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        raise AnnounceError("tcp", "That address cannot be a peer")
    return str(ip)


class AnnounceMixin:
    """Broadcast node presence on enabled transports."""

    _announce_tasks: list[asyncio.Task[None]]

    def _init_announce(self: MessagingBackend) -> None:
        self._announce_tasks = []
        self._last_manual_announce = 0.0
        self._announce_replies: dict[str, float] = {}

    def is_discoverable(self: MessagingBackend) -> bool:
        """Answer other devices' announces only shortly after you pressed Announce."""
        return (
            self._last_manual_announce > 0
            and time.monotonic() - self._last_manual_announce < DISCOVERABLE_AFTER_MANUAL
        )

    def build_announce_payload(
        self: MessagingBackend, transport: str, *, reply: bool = False
    ) -> bytes:
        identity = self.identities.get(transport) or self.identities.get("tcp")
        if not identity:
            raise AnnounceError(transport, f"No identity for transport: {transport}")
        discovery_port = (
            self.tcp_transport.discovery_port
            if self.tcp_transport
            else DISCOVERY_PORT
        )
        payload = {
            "type": "announce",
            "hash_id": identity.hash_id,
            "name": identity.name,
            "public_key": identity.public_bytes().hex(),
            "transport": transport,
            "tcp_host": self._lan_ip(),
            "tcp_port": self.config.tcp_port,
            "discovery_port": discovery_port,
            "ts": int(time.time()),
        }
        if reply:
            payload["reply"] = True  # receivers never answer a reply (no ping-pong)
        return sign_payload(payload, identity.private_key)

    def _lan_ip(self: MessagingBackend) -> str:
        if self.config.lan_ip:
            return self.config.lan_ip
        return primary_ipv4()

    def _own_ips(self: MessagingBackend) -> set[str]:
        from airgap.utils.network import list_interfaces

        return {str(i.get("ip", "")) for i in list_interfaces()}

    async def announce_to(self: MessagingBackend, host: str) -> None:
        """Announce directly to one address (Find by IP)."""
        if not self.tcp_transport:
            raise AnnounceError("tcp", "TCP transport is not enabled")
        host = await resolve_peer_address(host)
        if not on_our_network(host):
            raise AnnounceError(
                "tcp",
                "Find by IP only reaches devices on your own network (the same Wi-Fi/LAN or "
                "your VPN). To add someone elsewhere, use a pairing code or link.",
            )
        self._last_manual_announce = time.monotonic()
        payload = self.build_announce_payload("tcp")
        for _ in range(ANNOUNCE_BURSTS):
            await self.tcp_transport.unicast_discovery(payload, [host])
            await asyncio.sleep(ANNOUNCE_BURST_DELAY)
        self._dial_contacts_at(host)

    def _dial_contacts_at(self: MessagingBackend, host: str) -> None:
        """Find by IP named an address a contact has used (its VPN address,
        say): dial that contact there now, whether or not it answers the
        announce — we had maybe stopped trying, or Tor is off here."""
        held = self.__dict__.get("_dial_held")
        for peer in self.trusted.list_peers():
            if peer.blocked or host not in (peer.tcp_host, *peer.alt_hosts):
                continue
            link = self.get_link(peer.hash_id)
            if link and link.handshake_complete:
                continue
            self.resume_reaching(peer.hash_id)
            if held:
                held.pop((host, peer.tcp_port or self.config.tcp_port), None)
            self._kick_connect(peer.hash_id)

    def _verify_link_soon(self: MessagingBackend, hash_id: str, wait: float = 6.0) -> None:
        """Ping a link now; if no answer arrives within ``wait`` s, replace it."""
        link = self.get_link(hash_id)
        if not link:
            return
        started = time.monotonic()

        async def _check() -> None:
            with contextlib.suppress(KeyError, OSError, ConnectionError):
                await self.ping_peer(hash_id)
            await asyncio.sleep(wait)
            current = self.get_link(hash_id)
            if current is link and link.last_seen < started:
                log.info("Link to %s did not answer after address change — redialing", hash_id[:8])
                await self._teardown_link(hash_id)
                self._kick_connect(hash_id)

        spawn(_check())

    async def _reply_to_announce(
        self: MessagingBackend, address: str, discovery_port: object
    ) -> None:
        if not self.tcp_transport or ":" not in address:
            return
        ip = address.rsplit(":", 1)[0]
        now = time.monotonic()
        if now - self._announce_replies.get(ip, 0.0) < REPLY_INTERVAL:
            return
        self._announce_replies[ip] = now
        if len(self._announce_replies) > 512:
            cutoff = now - REPLY_INTERVAL
            self._announce_replies = {k: v for k, v in self._announce_replies.items() if v > cutoff}
        ports = {DISCOVERY_PORT, self.tcp_transport.discovery_port}
        try:
            port = int(discovery_port)  # type: ignore[call-overload]
            if 1 <= port <= 65535:
                ports.add(port)
        except (TypeError, ValueError):
            pass
        payload = self.build_announce_payload("tcp", reply=True)
        await self.tcp_transport.unicast_discovery(payload, [ip], ports)

    async def _send_announce(self: MessagingBackend, transport_name: str) -> None:
        transport_name = transport_name.lower()
        if transport_name not in ("tcp", "serial"):
            raise AnnounceError(transport_name, f"Unknown transport: {transport_name}")

        if transport_name == "tcp":
            if not self.tcp_transport:
                raise AnnounceError(transport_name, "TCP transport is not enabled")
            else:
                payload = self.build_announce_payload(transport_name)
                if not await self.tcp_transport.broadcast_discovery(payload):
                    raise AnnounceError(
                        transport_name,
                        "UDP discovery socket is not available — restart the node",
                    )
        elif transport_name == "serial":
            if not self.serial_transport and self.config.enable_serial:
                result = await self.ensure_serial_transport()
                if result.get("serial") != "running":
                    err = (
                        result.get("error")
                        or getattr(self, "_serial_error", None)
                        or "Serial transport is not open — check port and permissions"
                    )
                    raise AnnounceError(transport_name, err)
            if not self.serial_transport:
                raise AnnounceError(
                    transport_name,
                    "Serial is disabled — enable it in Settings → Serial",
                )
            # Never our identity on the air: a private beacon only contacts can read.
            await self.send_radio_beacon(force=True)
        log.info("Announced on %s", transport_name)

    async def announce(
        self: MessagingBackend, transport: str | None = None, *, manual: bool = True
    ) -> list[str]:
        transports: list[str] = []
        if transport:
            transports = [transport.strip().lower()]
        else:
            if self.tcp_transport:
                transports.append("tcp")
            if self.serial_transport:
                transports.append("serial")

        if not transports:
            raise AnnounceError("all", "No transports are available to announce on")

        if manual:
            self._last_manual_announce = time.monotonic()
        announced: list[str] = []
        for t in transports:
            for _ in range(ANNOUNCE_BURSTS):
                await self._send_announce(t)
                await asyncio.sleep(ANNOUNCE_BURST_DELAY)
            announced.append(t)
        return announced

    async def stop_announce_loop(self: MessagingBackend) -> None:
        """(No announce loop any more: devices are found by hand only.)"""
        tasks = list(self._announce_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._announce_tasks.clear()

    async def _handle_discovered(
        self: MessagingBackend, address: str, transport: str, payload: bytes
    ) -> None:
        if transport != "tcp":
            return  # nobody is discovered over the radio
        src = address.rsplit(":", 1)[0] if ":" in address else address
        if is_lan_beacon(payload):
            await self._handle_lan_beacon(src, payload)  # (a contact's private beacon)
            return
        if not on_our_network(src):
            log.debug("Ignoring an announce from outside our networks (%s)", src)
            return  # discovery stays on our own Wi-Fi/LAN and VPN
        own_hashes = {i.hash_id for i in self.identities.values()}
        peer, _is_new = self.discovery.upsert_from_announce(address, transport, payload)
        if not peer or peer.hash_id in own_hashes:
            if peer and peer.hash_id in own_hashes:
                self.discovery.remove(peer.hash_id)
            return
        # Keep trusted contacts reachable when their IP changes (DHCP, VPN, roaming).
        trusted = self.trusted.get(peer.hash_id)
        ann_ts = float(peer.metadata.get("ts") or 0)
        fresh = abs(time.time() - ann_ts) < 300
        # Only an announce newer than any we have seen from this identity may
        # move it: a captured copy re-sent from another IP is never newer.
        seen_ts = self.__dict__.setdefault("_announce_seen_ts", {})
        newer = ann_ts > seen_ts.get(peer.hash_id, 0.0)
        if fresh and newer:
            seen_ts[peer.hash_id] = ann_ts
            if len(seen_ts) > 4096:  # bounded against floods of fresh identities
                for key in sorted(seen_ts, key=seen_ts.__getitem__)[:2048]:
                    if not self.trusted.get(key):
                        del seen_ts[key]
        if (
            trusted
            and fresh  # a replayed old announce must not redirect a contact
            and newer
            and peer.transport == "tcp"
            and peer.tcp_host
            and (trusted.tcp_host != peer.tcp_host or trusted.tcp_port != peer.tcp_port)
        ):
            alts = [h for h in [trusted.tcp_host, *trusted.alt_hosts] if h and h != peer.tcp_host]
            self.trusted.update(
                peer.hash_id, tcp_host=peer.tcp_host, tcp_port=peer.tcp_port, alt_hosts=alts
            )
            log.info("Updated address for %s to %s:%d", trusted.name, peer.tcp_host, peer.tcp_port)
            link = self.get_link(peer.hash_id)
            if (
                link
                and link.transport == "tcp"
                and link.address
                and not link.address.startswith(f"{peer.tcp_host}:")
                and not self.has_active_transfer_for(peer.hash_id)
            ):
                # Our session points at the old address: check it still answers.
                self._verify_link_soon(peer.hash_id)
        if trusted and fresh and peer.transport == "tcp" and peer.tcp_host:
            self.request_direct_upgrade(peer.hash_id)  # same Wi-Fi again: leave Tor
            link = self.get_link(peer.hash_id)
            if newer and not trusted.blocked and not (link and link.handshake_complete):
                # A contact just told us, signed, where it is on our own
                # network (Find by IP over the VPN, Announce on the Wi-Fi):
                # dial it now, even if we had stopped trying, and even with no
                # Tor to find each other with.
                self.resume_reaching(peer.hash_id)
                held = self.__dict__.get("_dial_held")
                if held:  # (it answers now: no 5-minute rest for that address)
                    held.pop((peer.tcp_host, peer.tcp_port or self.config.tcp_port), None)
                self._kick_connect(peer.hash_id)
            if link and link.up and link.transport == "serial" and newer:
                self.check_paths_now(peer.hash_id)  # on our Wi-Fi: it beats the radio
        # Answer (so the sender finds us too) only if we pressed Announce
        # ourselves in the last few minutes: never automatically.
        if peer.transport == "tcp" and not peer.metadata.get("reply") and self.is_discoverable():
            try:
                await self._reply_to_announce(address, peer.metadata.get("discovery_port"))
            except OSError as exc:
                log.debug("Announce reply to %s failed: %s", address, exc)
        if self._on_peer_discovered:
            await self._on_peer_discovered(peer.to_dict())