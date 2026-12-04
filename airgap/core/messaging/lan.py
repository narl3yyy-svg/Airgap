"""Finding contacts on the same Wi-Fi/LAN at once: private local beacons.

Airgap remembers where each contact was last time and dials that first. When
a contact's address changed (a new DHCP lease, another Wi-Fi) that dial goes
nowhere, and until now the two only found each other over Tor (tens of
seconds, and not at all without internet). So, like on a serial radio
(``radio.py``), a device sends private beacons on its local network (a UDP
broadcast to the discovery port) while it has contacts it isn't connected to
directly:

- a beacon carries no identity: a timestamp, a random nonce, the TCP port it
  listens on, and one short tag per contact it wants, that only that contact
  can recognise (``airgap.core.protocol.beacon``, version 2). Strangers on the
  network learn nothing but that some Airgap device is there; beacons can't
  be linked to each other or to a person;
- a contact that finds its tag dials the address the beacon came from (the
  lower identity hash at once; the other one answers with a beacon of its
  own, and dials itself only if nothing happened after ``LAN_DIAL_GRACE``). The
  session is the normal signed, quantum-safe handshake: a copied beacon
  re-sent from elsewhere gets nowhere;
- a session over Tor moves to the LAN (with serial on in Settings, contacts
  are reached over the serial device only: no beacons name them, and theirs
  aren't answered); a beacon naming us from a
  contact we have a LAN session with means theirs is gone (restarted): ours
  is checked at once;
- beacons go out often for ``LAN_EAGER_FOR`` after Airgap starts, the network
  changes or a contact's session drops, then rarely; never while every
  contact is connected directly, and never on mobile data.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections import OrderedDict
from typing import TYPE_CHECKING

from airgap.core.protocol import beacon
from airgap.core.protocol.messages import HEADER_SIZE, MessageType, build_header, parse_header
from airgap.utils.logging import get_logger
from airgap.utils.network import broadcast_targets, on_our_network

if TYPE_CHECKING:
    from airgap.core.messaging.backend import MessagingBackend

log = get_logger(__name__)

LAN_TICK = 0.25
LAN_FIRST_BEACON = (0.05, 0.4)  # s after a start / network change (random: devices out of step)
LAN_BEACON_EAGER = 3.0  # while eager…
LAN_EAGER_FOR = 30.0  # …this long after a start, a network change or a dropped session
LAN_BEACON_EVERY = 60.0  # then this often (each ±30 %), only while a contact is missing
LAN_REPLY_EVERY = 1.0  # answer beacons at most this often
LAN_DIAL_GRACE = 1.5  # s: the higher hash dials too when the lower one hasn't
LAN_BEACONS_PER_SECOND = 20  # beyond this, beacons heard are ignored (a flood)
LAN_SETTLE = 5.0  # s: a beacon this soon after our session came up may predate it


def is_lan_beacon(payload: bytes) -> bool:
    return len(payload) > HEADER_SIZE and payload[0] == MessageType.LAN_BEACON


class LanMixin:
    """Private beacons on the local network: contacts find each other at once."""

    def _init_lan(self: MessagingBackend) -> None:
        self._lan_beacon_due = 0.0
        self._lan_eager_until = 0.0
        self._lan_replied_at = 0.0
        self._lan_sent: OrderedDict[bytes, None] = OrderedDict()  # heads we sent (we hear them too)
        self._lan_seen: OrderedDict[bytes, None] = OrderedDict()  # heads heard (replays)
        self._lan_newest: dict[str, int] = {}  # hash -> newest beacon time naming us
        self._lan_heard_at = 0.0
        self._lan_heard_count = 0
        self._lan_grace: dict[str, asyncio.TimerHandle] = {}

    def lan_eager(self: MessagingBackend) -> None:
        """Airgap started, the network changed or a session dropped: beacon
        often for a while, the first one in a moment."""
        now = time.monotonic()
        self._lan_eager_until = now + LAN_EAGER_FOR
        self._lan_beacon_due = min(
            self._lan_beacon_due or now + 1.0, now + random.uniform(*LAN_FIRST_BEACON)
        )

    def _lan_wanted(self: MessagingBackend) -> list[str]:
        """Contacts with no direct session on our network or the internet
        (none, or only over Tor). None of those reached over the serial
        device only (serial on in Settings)."""
        out = []
        for peer in self.trusted.list_peers():
            if peer.blocked or self.serial_only(peer.hash_id):
                continue
            link = self.get_link(peer.hash_id)
            if (
                link and link.handshake_complete and link.transport == "tcp"
                and not self._link_on_tor(link)
            ):
                continue
            out.append(peer.hash_id)
        return out

    async def lan_loop(self: MessagingBackend) -> None:
        while self._running:
            await asyncio.sleep(LAN_TICK)
            try:
                await self.lan_tick()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                log.debug("LAN beacon check failed: %s", exc)

    async def lan_tick(self: MessagingBackend) -> None:
        now = time.monotonic()
        if now < self._lan_beacon_due:
            return
        every = LAN_BEACON_EAGER if now < self._lan_eager_until else LAN_BEACON_EVERY
        self._lan_beacon_due = now + every * random.uniform(0.7, 1.3)
        await self.send_lan_beacon()

    async def send_lan_beacon(self: MessagingBackend, *, reply: bool = False) -> bool:
        transport = self.tcp_transport
        if transport is None or not self.config.lan_beacons:
            return False
        keys, pinned = self._beacon_keys(self._lan_wanted())
        if not keys:
            return False
        targets = await asyncio.to_thread(broadcast_targets)
        if not targets:
            return False  # (no Wi-Fi/LAN: mobile data only, or offline)
        body = beacon.build(keys, reply=reply, pinned=pinned, port=self.config.tcp_port)
        self._lan_sent[body[: beacon.HEAD.size + beacon.PORT.size]] = None
        while len(self._lan_sent) > 64:
            self._lan_sent.popitem(last=False)
        sent = await transport.broadcast_discovery(build_header(MessageType.LAN_BEACON, body=body))
        if sent:
            log.debug("LAN beacon sent (%d contact tag(s)%s)", len(keys),
                      ", answer" if reply else "")
        return bool(sent)

    def _lan_flooded(self: MessagingBackend) -> bool:
        now = time.monotonic()
        if now - self._lan_heard_at >= 1.0:
            self._lan_heard_at, self._lan_heard_count = now, 0
        self._lan_heard_count += 1
        return self._lan_heard_count > LAN_BEACONS_PER_SECOND

    async def _handle_lan_beacon(self: MessagingBackend, src: str, payload: bytes) -> None:
        try:
            msg_type, _flags, _s, _q, body = parse_header(payload)
        except Exception:  # noqa: BLE001 - junk
            return
        if (
            msg_type != MessageType.LAN_BEACON or not self.config.lan_beacons
            or self._lan_flooded()
        ):
            return
        heard = beacon.parse(body, lan=True)
        if heard is None or heard.head in self._lan_seen or heard.head in self._lan_sent:
            return  # malformed, stale, a replay, or our own (we hear our broadcasts)
        if not on_our_network(src):
            return  # (only our own Wi-Fi/LAN)
        self._lan_seen[heard.head] = None
        while len(self._lan_seen) > 256:
            self._lan_seen.popitem(last=False)
        named = []
        for peer in self.trusted.list_peers():
            if peer.blocked:
                continue
            key = self._radio_key(peer.hash_id)
            newest = self._lan_newest.get(peer.hash_id, 0)
            if key and heard.names(key) and heard.timestamp >= newest:
                named.append(peer.hash_id)
                self._note_beacon_caps(peer.hash_id, heard, key)
        if not named:
            return  # not for us (or not a contact): no answer, nothing learnt
        for hash_id in named:
            self._lan_newest[hash_id] = heard.timestamp
            self._lan_contact_heard(hash_id, src, heard.port, heard)
        now = time.monotonic()
        if not heard.reply and now - self._lan_replied_at >= LAN_REPLY_EVERY:
            self._lan_replied_at = now
            with contextlib.suppress(OSError, ConnectionError, RuntimeError):
                await self.send_lan_beacon(reply=True)

    def _lan_contact_heard(
        self: MessagingBackend, hash_id: str, host: str, port: int, heard: beacon.Beacon
    ) -> None:
        if self.serial_only(hash_id):
            return  # serial is on in Settings: this contact, only over it
        log.debug("LAN beacon from %s at %s:%d", hash_id[:8], host, port)
        self._remember_lan_address(hash_id, host, port)
        link = self.get_link(hash_id)
        if link and link.handshake_complete:
            if link.transport == "tcp" and not self._link_on_tor(link):
                # Connected directly, yet they name us: their side lost it.
                if (
                    time.monotonic() - link.established > LAN_SETTLE
                    and heard.timestamp > link.established_wall + 1
                ):
                    log.info("%s lost our session on their side — checking it", hash_id[:8])
                    self._verify_link_soon(hash_id, wait=2.0)
                return
            # Over Tor: the LAN is better.
            self.check_paths_now(hash_id)
            self.request_direct_upgrade(hash_id)
            return
        self.resume_reaching(hash_id)
        if self._me_hash() < hash_id:
            self._lan_dial(hash_id, host, port)
        else:
            self._lan_dial_later(hash_id, host, port)

    def _remember_lan_address(self: MessagingBackend, hash_id: str, host: str, port: int) -> None:
        peer = self.trusted.get(hash_id)
        if not peer or (peer.tcp_host == host and peer.tcp_port == port):
            return
        alts = [h for h in [peer.tcp_host, *peer.alt_hosts] if h and h != host]
        self.trusted.update(hash_id, tcp_host=host, tcp_port=port, alt_hosts=alts)
        log.info("%s is at %s:%d on this network", peer.name or hash_id[:8], host, port)

    def _lan_dial_later(self: MessagingBackend, hash_id: str, host: str, port: int) -> None:
        """Their turn to dial (our answer is on its way): if nothing happened
        after a moment (our answer lost, they can't dial us), we dial."""
        if hash_id in self._lan_grace:
            return

        def fire() -> None:
            self._lan_grace.pop(hash_id, None)
            link = self.get_link(hash_id)
            if self._running and not (link and link.handshake_complete):
                self._lan_dial(hash_id, host, port)

        self._lan_grace[hash_id] = asyncio.get_running_loop().call_later(LAN_DIAL_GRACE, fire)

    def _lan_dial(self: MessagingBackend, hash_id: str, host: str, port: int) -> None:
        """Dial a contact where its beacon came from, now."""
        link = self.get_link(hash_id)
        if link and not link.handshake_complete and hash_id in self._pending_handshakes:
            return  # a handshake is under way already
        held = self.__dict__.get("_dial_held")
        if held:
            held.pop((host, port), None)  # (heard just now: it's there)
        existing = self._dial_tasks.get(hash_id)
        if existing and not existing.done():
            if link is not None:
                return  # (connected, handshaking: let it finish)
            existing.cancel()  # a dial to an old address: this one is where they are

        async def dial() -> None:
            try:
                await self.connect_to_peer(hash_id, host=host, port=port)
            except (OSError, TimeoutError, ConnectionError, KeyError, RuntimeError) as exc:
                log.debug("LAN dial to %s failed: %s", hash_id[:8], exc)
            finally:
                if self._dial_tasks.get(hash_id) is task:
                    self._dial_tasks.pop(hash_id, None)

        log.info("Contact %s is on this network — connecting to %s:%d", hash_id[:8], host, port)
        task = asyncio.create_task(dial())
        self._dial_tasks[hash_id] = task

    def stop_lan(self: MessagingBackend) -> None:
        for handle in self._lan_grace.values():
            handle.cancel()
        self._lan_grace.clear()
