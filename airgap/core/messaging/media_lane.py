"""A UDP lane for call media next to a LAN/VPN (TCP) session.

On the same Wi-Fi or a VPN, contacts talk over TCP. Call media sent through
it waits behind every lost packet (TCP resends in order), and TCP's own
congestion control fights the call's: the picture freezes and the delay
grows. So when a call starts on a TCP link, the two nodes open an extra,
media-only UDP connection between the same two addresses:

- keys: a fresh key share from each side, swapped inside the established
  end-to-end encrypted session (``PUNCH`` messages, phases "m"/"n"; "mq"
  asks the other side to offer), as for a hole-punched connection. Every
  packet is authenticated (AES-GCM) and the media inside is DTLS-SRTP;
- where: only the address the contact's TCP connection comes from (never an
  address the contact names), on the UDP port it tells us;
- what: unreliable datagrams of call media only. Messages, files and call
  signalling stay on the session. If the lane can't be opened (a firewall,
  an older version that ignores the offer), media keeps using the session.
"""

from __future__ import annotations

import ipaddress
import secrets
import socket
import time
from typing import TYPE_CHECKING, Any

from airgap.transports.udp import UdpConnection, combine_secrets, derive_keys
from airgap.utils.logging import get_logger
from airgap.utils.tasks import spawn

if TYPE_CHECKING:
    from airgap.core.messaging.backend import MessagingBackend

log = get_logger(__name__)

LANE_WINDOW = 4.0  # seconds both sides probe
LANE_RETRY = 30.0  # after a failed attempt, wait this long before another
LANE_OFFER_TIMEOUT = 10.0
LANE_ANSWER_EVERY = 5.0  # a contact gets at most one answer (one new UDP connection) this often


def _hex(value: object, size: int) -> bytes | None:
    if not isinstance(value, str) or len(value) != size * 2:
        return None
    try:
        return bytes.fromhex(value)
    except ValueError:
        return None


class MediaLaneMixin:
    def _init_media_lanes(self: MessagingBackend) -> None:
        self._media_lanes: dict[str, UdpConnection] = {}
        self._lane_offers: dict[str, tuple[bytes, bytes, float]] = {}
        self._lane_busy: set[str] = set()
        self._lane_next: dict[str, float] = {}
        self._lane_answered: dict[str, float] = {}

    def media_lane(self: MessagingBackend, hash_id: str) -> UdpConnection | None:
        conn = self._media_lanes.get(hash_id)
        if conn is None:
            return None
        link = self.get_link(hash_id)
        if conn._closed or not link or not link.handshake_complete or link.transport != "tcp":
            self._media_lanes.pop(hash_id, None)
            if not conn._closed:
                conn._shutdown()
            return None
        return conn

    def close_media_lanes(self: MessagingBackend) -> None:
        for conn in self._media_lanes.values():
            conn._abort("stopping", tell=True)
        self._media_lanes.clear()

    def _lane_host(self: MessagingBackend, hash_id: str) -> str | None:
        """The contact's IP address as their TCP connection shows it (a LAN
        or VPN address; not over Tor, not a UDP link)."""
        link = self.get_link(hash_id)
        tcp = self.tcp_transport
        if not link or not link.handshake_complete or link.transport != "tcp" or tcp is None:
            return None
        if tcp.is_tor(link.transport_peer_id):
            return None
        conn = tcp._connections.get(link.transport_peer_id)
        if conn is None or getattr(conn, "send_datagram", None):
            return None  # (gone, or already UDP: media goes as datagrams anyway)
        host = conn.peer.address.rsplit(":", 1)[0].strip("[]")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return None
        if ip.is_multicast or ip.is_unspecified:
            return None
        return host

    def _lane_ports(self: MessagingBackend) -> dict[str, int]:
        udp = self.udp
        if udp is None:
            return {}
        out = {}
        if udp.ports.get(socket.AF_INET):
            out["4"] = udp.ports[socket.AF_INET]
        if udp.ports.get(socket.AF_INET6):
            out["6"] = udp.ports[socket.AF_INET6]
        return out

    def ensure_media_lane(self: MessagingBackend, hash_id: str) -> None:
        """A call is starting: open the lane if the link is TCP (the lower
        identity hash offers; the other side asks it to)."""
        if self.media_lane(hash_id) or hash_id in self._lane_busy or self.udp is None:
            return
        if self._lane_host(hash_id) is None or not self._lane_ports():
            return
        if time.monotonic() < self._lane_next.get(hash_id, 0.0):
            return
        if self._me_hash() < hash_id:
            spawn(self._offer_lane(hash_id))
        else:
            spawn(self._send_punch(hash_id, "mq", []))

    async def _offer_lane(self: MessagingBackend, hash_id: str) -> None:
        secret, my_id = secrets.token_bytes(32), secrets.token_bytes(8)
        self._lane_offers[hash_id] = (secret, my_id, time.monotonic())
        self._lane_next[hash_id] = time.monotonic() + LANE_OFFER_TIMEOUT
        await self._send_punch(hash_id, "m", [], {
            "k": secret.hex(), "i": my_id.hex(), "p": self._lane_ports(),
        })

    def _lane_target(
        self: MessagingBackend, hash_id: str, data: dict[str, Any]
    ) -> tuple[str, int] | None:
        host = self._lane_host(hash_id)
        ports = data.get("p")
        if host is None or not isinstance(ports, dict):
            return None
        port = ports.get("6" if ":" in host else "4")
        if not isinstance(port, int) or not 0 < port < 65536:
            return None
        return host, port

    async def handle_lane_message(
        self: MessagingBackend, hash_id: str, phase: str, data: dict[str, Any]
    ) -> None:
        if self.udp is None or not self.is_trusted(hash_id):
            return
        if phase == "mq":
            if self._me_hash() < hash_id:
                self.ensure_media_lane(hash_id)
            return
        their_key, their_id = _hex(data.get("k"), 32), _hex(data.get("i"), 8)
        target = self._lane_target(hash_id, data)
        if their_key is None or their_id is None or target is None:
            return
        if phase == "m":
            if self._me_hash() < hash_id or hash_id in self._lane_busy:
                return  # (offers come from the lower hash)
            now = time.monotonic()
            if now - self._lane_answered.get(hash_id, -LANE_ANSWER_EVERY) < LANE_ANSWER_EVERY:
                return  # (a flood of offers opens nothing more)
            self._lane_answered[hash_id] = now
            secret, my_id = secrets.token_bytes(32), secrets.token_bytes(8)
            l2f, f2l = derive_keys(combine_secrets(their_key, secret), hash_id, self._me_hash())
            conn = self.udp.new_connection(their_id, send_key=f2l, recv_key=l2f, my_id=my_id)
            if conn is None:
                return
            conn.expected_hash = hash_id
            await self._send_punch(hash_id, "n", [], {
                "k": secret.hex(), "i": my_id.hex(), "p": self._lane_ports(),
            })
            spawn(self._open_lane(hash_id, conn, target))
        elif phase == "n":
            offer = self._lane_offers.pop(hash_id, None)
            if offer is None or time.monotonic() - offer[2] > LANE_OFFER_TIMEOUT:
                return
            secret, my_id, _when = offer
            l2f, f2l = derive_keys(combine_secrets(secret, their_key), self._me_hash(), hash_id)
            conn = self.udp.new_connection(their_id, send_key=l2f, recv_key=f2l, my_id=my_id)
            if conn is None:
                return
            conn.expected_hash = hash_id
            spawn(self._open_lane(hash_id, conn, target))

    async def _open_lane(
        self: MessagingBackend, hash_id: str, conn: UdpConnection, target: tuple[str, int]
    ) -> None:
        if self.udp is None:
            conn._shutdown()
            return
        self._lane_busy.add(hash_id)
        try:
            ok = await self.udp.punch(conn, [target], LANE_WINDOW, hops=(64,))
            if not ok:
                self._lane_next[hash_id] = time.monotonic() + LANE_RETRY
                log.info("No UDP lane for call media to %s (media stays on the session)",
                         hash_id[:8])
                return
            conn.set_datagram_handler(lambda _peer, body: self._on_lane_datagram(hash_id, body))
            await conn.start_reading()
            old = self._media_lanes.pop(hash_id, None)
            if old is not None and old is not conn:
                old._shutdown()
            self._media_lanes[hash_id] = conn
            log.info("UDP lane for call media to %s via %s", hash_id[:8], conn.address)
        finally:
            self._lane_busy.discard(hash_id)

    def _on_lane_datagram(self: MessagingBackend, hash_id: str, body: bytes) -> None:
        if self.is_trusted(hash_id) and self._media_lanes.get(hash_id) is not None:
            self._handle_call_media(hash_id, body)
