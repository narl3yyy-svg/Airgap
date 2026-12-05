"""The serial device: opening and closing it with the setting, noticing an
adapter plugged in or out, and what Settings → Serial shows.

Serial uses the main identity: a contact is the same contact over Wi-Fi,
the internet or the radio.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from airgap.transports.serial import SerialTransport
from airgap.utils.logging import get_logger
from airgap.utils.platform import resolve_serial_port

if TYPE_CHECKING:
    from airgap.core.messaging.backend import MessagingBackend

log = get_logger(__name__)


class DeviceMixin:
    """Open or close the serial device as the settings say."""

    async def apply_serial_transport(
        self: MessagingBackend, *, ask: bool = True
    ) -> dict[str, str]:
        """Open, close or reopen the device to match the settings (port and
        baud rate included). ``ask``: on Android, ask for USB permission
        again (the watchdog doesn't: it would nag at every plug-in)."""
        if not self.serial_on():
            await self.close_serial_device()
            return {"serial": "stopped"}
        port = resolve_serial_port(self.config.serial_port)
        baud = self.config.serial_baud
        transport = self.serial_transport
        if transport is not None:
            if transport.port == port and transport.baudrate == baud:
                return {"serial": "running"}
            await self.close_serial_device()
        if not port:
            self._record_serial_failure("", FileNotFoundError("No serial adapter connected"))
            return {"serial": "failed", "error": self._serial_error or ""}
        transport = SerialTransport(port=port, baudrate=baud, ask=ask)
        self._wire_transport(transport)
        try:
            await transport.start()
        except Exception as exc:  # noqa: BLE001 - permissions, unplugged, busy: said in Settings
            self._record_serial_failure(port, exc)
            return {"serial": "failed", "error": self._serial_error or str(exc)}
        self.serial_transport = transport
        self._serial_error = None
        self.radio_eager()  # (just opened: let contacts in range know)
        return {"serial": "running"}

    async def ensure_serial_transport(self: MessagingBackend) -> dict[str, str]:
        """Open the device if serial is on and it isn't open yet."""
        if self.serial_transport is not None:
            return {"serial": "running"}
        if not self.serial_on():
            return {"serial": "disabled"}
        return await self.apply_serial_transport()

    async def close_serial_device(self: MessagingBackend) -> None:
        transport, self.serial_transport = self.serial_transport, None
        if transport is not None:
            log.info("Closing serial transport (%s)", transport.port)
            await transport.stop()

    async def serial_watchdog(self: MessagingBackend) -> None:
        """Serial on but the device isn't open (plugged in later, USB
        permission just granted, adapter unplugged and back): open it. With
        "Automatic" (or the saved adapter gone), move to a newly plugged one."""
        if not self.serial_on():
            return
        transport = self.serial_transport
        if transport is not None and transport.alive:
            wanted = resolve_serial_port(self.config.serial_port)
            if not wanted or wanted == transport.port:
                return
            log.info("Serial adapter %s plugged in — switching to it", wanted)
        await self.close_serial_device()
        await self.apply_serial_transport(ask=False)
        if self.serial_transport is not None:
            await self.radio_tick(now_open=True)

    def _record_serial_failure(self: MessagingBackend, port: str, exc: Exception) -> None:
        from airgap.transports.android_serial import PREFIX
        from airgap.utils.serial_access import format_serial_permission_help

        error = (
            str(exc) if port.startswith(PREFIX) or not port
            else format_serial_permission_help(port, exc)
        ) or "No serial device selected"
        if error != self._serial_error:  # (the watchdog retries: say it once)
            log.warning("%s", error)
        self._serial_error = error

    # ── Settings → Serial ──

    def serial_status(self: MessagingBackend) -> dict[str, Any]:
        """The device, the line's counters, and each contact's way in words."""
        transport = self.serial_transport
        return {
            "active": transport is not None and transport.alive,
            "port": transport.port if transport is not None else self.config.serial_port,
            "baud": self.config.serial_baud,
            "error": self._serial_error,
            "link": transport.link_stats() if transport is not None else {},
            "peers": [
                link.peer_name or link.hash_id[:8]
                for link in self._links.values()
                if link.transport == "serial" and link.up
            ],
            "contacts": self._contact_routes(),
        }

    def _contact_routes(self: MessagingBackend) -> list[dict[str, str]]:
        """Each contact: which way it is reached now, and why (newest first)."""
        out = []
        for peer in self.trusted.list_peers():
            if peer.blocked:
                continue
            link = self.get_link(peer.hash_id)
            on_radio = bool(link and link.up and link.transport == "serial")
            if on_radio:
                state, text = "radio", "over the radio"
            elif not peer.public_key:
                state, text = "network", "never connected yet: the first time goes over the network"
            elif peer.serial_on is False:
                state, text = "network", "has serial off — using Wi-Fi or mobile data"
            elif peer.serial_on is True:
                near = self.radio_contact_near(peer.hash_id)
                state = "waiting"
                text = ("both on — connecting over the radio" if near
                        else "both on — not in radio range yet")
            else:
                state, text = "both", "hasn't said yet — trying the radio and the network"
            out.append({
                "hash_id": peer.hash_id, "name": peer.name or peer.hash_id[:8],
                "state": state, "text": text,
            })
        return out[:16]
