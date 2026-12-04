"""Peer link management mixin."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from airgap.core.protocol.crypto import CryptoBox, SessionKeys

if TYPE_CHECKING:
    from airgap.core.messaging.backend import MessagingBackend


RTT_SAMPLES = 5
# A round trip measured longer ago than this says nothing about the line now
# (on a radio only one side pings: the other keeps what it measured while the
# session was set up, seconds long, unless it is dropped).
RTT_FRESH = 45.0


@dataclass
class PeerLink:
    hash_id: str
    transport_peer_id: str
    transport: str
    address: str
    public_key: bytes
    crypto: CryptoBox = field(default_factory=CryptoBox)
    connected: bool = False
    handshake_complete: bool = False
    # Shown ping: our median of the last RTT_SAMPLES round trips, averaged with
    # the contact's own figure (sent with their pings) so both phones agree.
    rtt_ms: float | None = None
    own_rtt_ms: float | None = None
    peer_rtt_ms: float | None = None
    rtt_samples: list[float] = field(default_factory=list)
    own_rtt_at: float = 0.0  # monotonic time of our last measurement, and of theirs
    peer_rtt_at: float = 0.0
    link_quality_pct: float | None = None
    peer_name: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    # Working state of the session that is never shown or stored (to_dict
    # leaves it out): call media packers, what was sent when.
    scratch: dict[str, Any] = field(default_factory=dict)
    link_up_announced: bool = False
    # monotonic time of the last authenticated frame or pong from this peer
    last_seen: float = field(default_factory=time.monotonic)
    # Their ML-DSA-65 key, proven in this session's handshake.
    pq_public: bytes = b""
    # Their addresses (RENDEZVOUS) arrived on this session.
    have_their_addresses: bool = False
    # monotonic time the session keys were (last) set, and the same as wall time
    established: float = 0.0
    established_wall: float = 0.0
    # They proved they have the keys too. Always, once we got their handshake
    # answer; as the answering side on a radio, only once something they
    # encrypted arrives (our answer may have been lost on the air).
    confirmed: bool = True

    def add_rtt(self, rtt_ms: float) -> float:
        """Record one round trip; the shown ping is the median of the last few,
        so one ping that waited behind other traffic doesn't make it jump."""
        now = time.monotonic()
        if now - self.own_rtt_at > RTT_FRESH:
            self.rtt_samples = []  # (old ones: the line was another then)
        self.rtt_samples = [*self.rtt_samples[-(RTT_SAMPLES - 1):], rtt_ms]
        ordered = sorted(self.rtt_samples)
        mid = len(ordered) // 2
        self.own_rtt_ms = (
            ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
        )
        self.own_rtt_at = now
        return self._shown_rtt(now)

    def add_peer_rtt(self, rtt_ms: float) -> float:
        """The contact's own figure for this link (it came with its ping)."""
        now = time.monotonic()
        self.peer_rtt_ms, self.peer_rtt_at = rtt_ms, now
        return self._shown_rtt(now)

    def fresh_own_rtt(self) -> float | None:
        """Our measurement, if it is recent enough to tell the contact."""
        if self.own_rtt_ms is None or time.monotonic() - self.own_rtt_at > RTT_FRESH:
            return None
        return self.own_rtt_ms

    def _shown_rtt(self, now: float) -> float:
        """Both sides' figures averaged (so both show the same); one alone
        when the other is missing or old."""
        if self.own_rtt_ms is not None and now - self.own_rtt_at > RTT_FRESH:
            self.own_rtt_ms, self.rtt_samples = None, []
        if self.peer_rtt_ms is not None and now - self.peer_rtt_at > RTT_FRESH:
            self.peer_rtt_ms = None
        figures = [x for x in (self.own_rtt_ms, self.peer_rtt_ms) if x is not None]
        self.rtt_ms = sum(figures) / len(figures)
        return self.rtt_ms

    @property
    def up(self) -> bool:
        return self.handshake_complete and self.confirmed

    def to_dict(self) -> dict[str, Any]:
        return {
            "hash_id": self.hash_id,
            "transport_peer_id": self.transport_peer_id,
            "transport": self.transport,
            "address": self.address,
            "connected": self.connected,
            "handshake_complete": self.up,  # (what the UI shows as connected)
            "rtt_ms": self.rtt_ms,
            "link_quality_pct": self.link_quality_pct,
            "peer_name": self.peer_name,
            "metadata": self.metadata,
        }


class PeerLinkMixin:
    """Manage active peer links keyed by identity hash."""

    _links: dict[str, PeerLink]
    _peer_id_to_hash: dict[str, str]

    def _init_links(self: MessagingBackend) -> None:
        self._links = {}
        self._peer_id_to_hash = {}

    def get_link(self: MessagingBackend, hash_id: str) -> PeerLink | None:
        return self._links.get(hash_id)

    def data_link(self: MessagingBackend, hash_id: str) -> PeerLink | None:
        """The contact's session if it may carry data. Tor is only the
        doorbell (contacts find each other and set up a direct connection
        over it): a session over Tor returns None, and messages, files and
        calls wait for the direct connection."""
        link = self._links.get(hash_id)
        if not link or not link.handshake_complete or self._link_on_tor(link):
            return None
        return link

    def get_link_by_peer_id(self: MessagingBackend, peer_id: str) -> PeerLink | None:
        hash_id = self._peer_id_to_hash.get(peer_id)
        if hash_id:
            return self._links.get(hash_id)
        return None

    def register_link(self: MessagingBackend, link: PeerLink) -> None:
        old = self._links.get(link.hash_id)
        if old and old.transport_peer_id != link.transport_peer_id:
            self._peer_id_to_hash.pop(old.transport_peer_id, None)
        self._links[link.hash_id] = link
        self._peer_id_to_hash[link.transport_peer_id] = link.hash_id

    def remove_link(self: MessagingBackend, hash_id: str) -> None:
        link = self._links.pop(hash_id, None)
        if link:
            self._peer_id_to_hash.pop(link.transport_peer_id, None)
            if link.up and self.tcp_transport is not None:
                self.lan_eager()  # (they may be back on this network in a moment)
            if link.up and self.serial_transport is not None:
                # A session ended (Wi-Fi off, out of range): if the contact is
                # in radio range, find out now rather than at the next beacon.
                self.radio_eager()

    def remove_link_for_peer(self: MessagingBackend, peer_id: str) -> str | None:
        """Remove link only if peer_id is still the active transport peer. Returns hash_id."""
        link = self.get_link_by_peer_id(peer_id)
        if not link or link.transport_peer_id != peer_id:
            return None
        current = self.get_link(link.hash_id)
        if not current or current.transport_peer_id != peer_id:
            return None
        self.remove_link(link.hash_id)
        return link.hash_id

    def list_links(self: MessagingBackend) -> list[dict[str, Any]]:
        return [link.to_dict() for link in self._links.values()]

    def set_link_keys(self: MessagingBackend, hash_id: str, keys: SessionKeys) -> None:
        link = self._links.get(hash_id)
        if link:
            link.crypto.set_keys(keys)
            link.handshake_complete = True
            link.connected = True
            link.last_seen = link.established = time.monotonic()
            link.established_wall = time.time()
