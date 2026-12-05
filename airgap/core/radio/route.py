"""Which way a contact is reached: the serial radio or the network.

The rule, from the serial setting on both devices (Settings → Serial):

    me on,  contact on   →  the serial device only (even with Wi-Fi there)
    me on,  contact off  →  the network (Wi-Fi/LAN first, then the internet)
    me off               →  the network

Each side tells each contact its setting inside the encrypted session
(``MessageType.ROUTE``): when a session comes up, and whenever the setting
changes. The last one heard is kept with the contact (``TrustedPeer.serial_on``).
A session on the radio, or a beacon of theirs naming us, also says theirs is
on. Until a contact has said (one on 0.19.8 or older never does), both ways
are tried: the network as usual, and the radio's beacons name it.

Nothing is refused because of the route. A session that came up the wrong
way moves once both sides know (:meth:`RouteMixin.reroute`), which happens
when a ROUTE message arrives or the setting changes. That is what keeps two
devices whose news about each other crossed from locking each other out:
the one with serial off always dials over the network, and is let in.

A contact that never connected has no key the radio could recognise it by:
pairing and its first session are always over the network.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Literal

from airgap.core.protocol.messages import MessageType, decode_payload, encode_payload
from airgap.utils.logging import get_logger

if TYPE_CHECKING:
    from airgap.core.messaging.backend import MessagingBackend
    from airgap.core.messaging.links import PeerLink

log = get_logger(__name__)

Route = Literal["serial", "network"]

# s: after telling contacts on the radio that serial is now off, before the
# device closes (the message has to get across a slow line first).
ROUTE_SETTLE = 3.0


class RouteMixin:
    """The one place that decides between the radio and the network."""

    def serial_on(self: MessagingBackend) -> bool:
        """Serial is on in this device's Settings."""
        return bool(self.config.enable_serial)

    def peer_serial(self: MessagingBackend, hash_id: str) -> bool | None:
        """The contact's serial setting, as it last told us (None: unknown)."""
        peer = self.trusted.get(hash_id)
        return peer.serial_on if peer else None

    def _radio_capable(self: MessagingBackend, hash_id: str) -> bool:
        """Serial is on here, and the radio can recognise this contact."""
        if not self.serial_on():
            return False
        peer = self.trusted.get(hash_id)
        return bool(peer and not peer.blocked and peer.public_key)

    def route(self: MessagingBackend, hash_id: str) -> Route:
        """``serial`` (only the radio) or ``network`` (Wi-Fi, mobile data, Tor)."""
        if self._radio_capable(hash_id) and self.peer_serial(hash_id) is True:
            return "serial"
        return "network"

    def radio_only(self: MessagingBackend, hash_id: str) -> bool:
        """Both have serial on: this contact is reached over the radio and
        nothing else (no network dialing, no path upgrades)."""
        return self.route(hash_id) == "serial"

    def radio_wanted(self: MessagingBackend, hash_id: str) -> bool:
        """The radio looks for this contact: both on, or theirs unknown."""
        return self._radio_capable(hash_id) and self.peer_serial(hash_id) is not False

    def note_peer_serial(self: MessagingBackend, hash_id: str, on: bool) -> bool:
        """Remember the contact's setting; True if it changed."""
        peer = self.trusted.get(hash_id)
        if peer is None or peer.serial_on is on:
            return False
        self.trusted.update(hash_id, serial_on=on)
        log.info("%s has serial %s", hash_id[:8], "on" if on else "off")
        return True

    # ── Telling each other ──

    async def send_route(self: MessagingBackend, link: PeerLink) -> None:
        """Tell the contact our serial setting (inside the session)."""
        if not link.handshake_complete:
            return
        packet = self._seal(link, MessageType.ROUTE, encode_payload({"serial": self.serial_on()}))
        try:
            await self._send_raw(link.transport_peer_id, link.transport, packet)
        except (OSError, ConnectionError, RuntimeError, KeyError) as exc:
            log.debug("Route not sent to %s: %s", link.hash_id[:8], exc)

    async def _handle_route(self: MessagingBackend, link: PeerLink, body: bytes) -> None:
        try:
            data = decode_payload(body)
        except Exception:  # noqa: BLE001 - malformed: ignored
            return
        on = data.get("serial") if isinstance(data, dict) else None
        if not isinstance(on, bool):
            return
        self.note_peer_serial(link.hash_id, on)
        await self.reroute(link.hash_id)

    # ── Moving sessions ──

    async def reroute(self: MessagingBackend, hash_id: str) -> None:
        """The session with this contact goes the way :meth:`route` says:
        a network session of two devices with serial on moves to the radio;
        a radio session of a contact whose serial is off moves to the network."""
        link = self.get_link(hash_id)
        if link is None or not link.handshake_complete:
            if not self.radio_only(hash_id):
                self._kick_connect(hash_id)
            return
        if link.transport == "serial":
            if not self.radio_wanted(hash_id):
                log.info("Moving %s from the radio to the network", hash_id[:8])
                await self._close_session(hash_id)
                self._kick_connect(hash_id)
            return
        if self.radio_only(hash_id):
            log.info("Both have serial on — moving %s to the radio", hash_id[:8])
            await self._close_session(hash_id)
            self.radio_eager()

    async def _close_session(self: MessagingBackend, hash_id: str) -> None:
        link = self.get_link(hash_id)
        name, was_up = (link.peer_name, link.up) if link else ("", False)
        await self._teardown_link(hash_id)
        if was_up and self._on_link_down:
            await self._on_link_down(hash_id, name)

    async def serial_setting_changed(self: MessagingBackend, was_on: bool) -> None:
        """Settings were saved (``config`` holds the new serial setting):
        tell every contact if it flipped, open or close the device, and move
        every session the way the rule now says."""
        now_on = self.serial_on()
        if was_on != now_on:
            links = [link for link in self._links.values() if link.handshake_complete]
            for link in links:
                await self.send_route(link)
            if was_on and any(link.transport == "serial" for link in links):
                # (On the radio, "serial off" must get across before it closes.)
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.sleep(ROUTE_SETTLE)
        await self.apply_serial_transport()
        if was_on == now_on:
            return
        for peer in self.trusted.list_peers():
            if not peer.blocked:
                await self.reroute(peer.hash_id)
        if now_on and self.serial_transport is not None:
            await self.radio_tick(now_open=True)
