"""USB Serial transport using pyserial + asyncio (on Android: the app's USB
host bridge, see android_serial.py)."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any

from airgap.transports.base import Transport, TransportEvent, TransportPeer
from airgap.transports.serial_link import SerialLink
from airgap.utils.logging import get_logger
from airgap.utils.platform import default_serial_port

log = get_logger(__name__)


class SerialTransport(Transport):
    name = "serial"

    def __init__(
        self,
        port: str | None = None,
        baudrate: int = 115200,
        *,
        timeout: float = 0.1,
        ask: bool = True,
    ) -> None:
        super().__init__()
        self.port = port or default_serial_port()
        self.ask = ask  # (Android) show the USB permission question again
        self.baudrate = baudrate
        self.timeout = timeout
        self._serial: Any = None
        self._peer: TransportPeer | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._link: SerialLink | None = None
        self._running = False
        self._write_lock = asyncio.Lock()
        self._frame_errors = 0
        self._ping_ok = 0
        self._ping_fail = 0
        self._last_rtt_ms: float | None = None
        self._last_link_quality_pct: float | None = None

    async def start(self) -> None:
        if self._running:
            return
        from airgap.transports.android_serial import PREFIX, AndroidSerial

        if not self.port:
            raise FileNotFoundError("No serial adapter connected")
        if self.port.startswith(PREFIX):
            loop = asyncio.get_running_loop()
            self._serial = await loop.run_in_executor(
                None,
                lambda: AndroidSerial(self.port, self.baudrate, self.timeout, ask=self.ask),
            )
        else:
            try:
                import serial
            except ImportError as exc:
                raise RuntimeError("pyserial is required for serial transport") from exc

            self._serial = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                timeout=self.timeout,
            )
        self._running = True
        self._link = SerialLink(self._write_raw, self._on_message, self.baudrate)
        self._link.start()
        peer_id = str(uuid.uuid4())
        self._peer = TransportPeer(
            peer_id=peer_id,
            address=self.port,
            transport="serial",
        )
        self._reader_task = asyncio.create_task(self._read_loop())
        await self._emit_event(TransportEvent(kind="connected", peer=self._peer))
        log.info("Serial transport open on %s @ %d baud", self.port, self.baudrate)

    async def stop(self) -> None:
        self._running = False
        if self._link:
            await self._link.stop()
        if self._reader_task:
            self._reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader_task
            self._reader_task = None
        if self._serial and self._serial.is_open:
            with contextlib.suppress(Exception):
                self._serial.close()
            self._serial = None
        if self._peer:
            await self._emit_event(TransportEvent(kind="disconnected", peer=self._peer))
        self._peer = None
        self._link = None

    @property
    def alive(self) -> bool:
        """Open and reading (False once the device was unplugged)."""
        return bool(self._running and self._serial and self._serial.is_open)

    async def _read_loop(self) -> None:
        loop = asyncio.get_running_loop()
        errors_in_a_row = 0
        while self._running and self._serial and self._serial.is_open:
            try:
                data = await loop.run_in_executor(None, self._serial.read, 4096)
                errors_in_a_row = 0
                if not data:
                    await asyncio.sleep(0.01)
                    continue
                if self._link:
                    await self._link.feed(data)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self._running:
                    break
                self._frame_errors += 1
                log.warning("Serial read error on %s: %s", self.port, exc)
                await self._emit_event(
                    TransportEvent(kind="error", error=str(exc), peer=self._peer)
                )
                errors_in_a_row += 1
                if not self._serial or not self._serial.is_open or errors_in_a_row >= 5:
                    break  # (on a PC an unplugged adapter often still reads as open)
                await asyncio.sleep(0.5)
        if self._running:  # the device went away (unplugged)
            log.info("Serial device %s is gone", self.port)
            self._running = False

    async def _write_raw(self, data: bytes) -> None:
        if not self._serial or not self._serial.is_open:
            raise RuntimeError("serial port not open")
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._serial.write, data)
        await loop.run_in_executor(None, self._serial.flush)

    async def _on_message(self, message: bytes) -> None:
        if self._peer:
            await self._emit_frame(self._peer, message)

    async def send(self, peer_id: str, payload: bytes) -> None:
        """Reliable (acknowledged, resent until it arrives), ahead of file data."""
        if not self._link or not self.alive:
            raise RuntimeError("serial port not open")
        await self._link.send(payload)

    async def send_bulk(self, peer_id: str, payload: bytes, *, tag: str = "") -> None:
        """Reliable, in the turns urgent messages leave (file data); ``tag``
        (the transfer) lets :meth:`cancel_bulk` drop what is still queued."""
        if not self._link or not self.alive:
            raise RuntimeError("serial port not open")
        await self._link.send(payload, bulk=True, tag=tag)

    def bulk_delivered(self, tag: str) -> int:
        """Bytes of ``tag``'s queued data the other side has confirmed so far."""
        return self._link.tag_delivered(tag) if self._link else 0

    def forget_bulk(self, tag: str) -> None:
        if self._link:
            self._link.forget_tag(tag)

    def cancel_bulk(self, tag: str) -> int:
        """Drop the queued file data with ``tag`` (cancelled, or resent from
        an earlier point): otherwise it would still take minutes of radio time."""
        return self._link.cancel_bulk(tag) if self._link else 0

    def send_datagram(
        self, peer_id: str, payload: bytes, *, short: bool = False, low: bool = False
    ) -> bool:
        """At once, unacknowledged (call audio). False: too large for one
        radio packet, or the port is closed. ``short``: the compact packet
        (0.19.7 and later on the other side); ``low``: not voice (the call's
        keep-alives and reports: after the voice)."""
        if not self._link or not self.alive:
            return False
        return self._link.send_datagram(payload, short=short, low=low)

    def line_rate(self) -> float:
        """Bytes a second the line carries to the other side (measured)."""
        return self._link.line_rate() if self._link else 0.0

    def our_share(self) -> float:
        """Bytes a second of the line that are ours right now (the other
        side's voice takes its part of a shared air)."""
        return self._link.our_share() if self._link else 0.0

    async def broadcast(self, payload: bytes) -> None:
        """Once, unacknowledged (announces: maybe nobody is listening)."""
        if not self._link or not self.alive:
            raise RuntimeError("serial port not open")
        await self._link.send(payload, reliable=False)

    def link_stats(self) -> dict[str, float | int]:
        return self._link.stats.to_dict() if self._link else {}

    def peers(self) -> list[TransportPeer]:
        return [self._peer] if self._peer else []

    def has_peer(self, peer_id: str) -> bool:
        return self._peer is not None and self._peer.peer_id == peer_id

    def record_ping_success(self, rtt_ms: float) -> None:
        self._ping_ok += 1
        smoothed = (
            rtt_ms
            if self._last_rtt_ms is None
            else (self._last_rtt_ms * 0.75) + (rtt_ms * 0.25)
        )
        self._last_rtt_ms = smoothed

    def link_quality_pct(self) -> float:
        """Estimate serial link quality from smoothed RTT and errors (not true RF RSSI)."""
        ping_total = self._ping_ok + self._ping_fail
        ping_score = 100.0
        if ping_total > 0:
            ping_score = (self._ping_ok / ping_total) * 100.0
        rtt_score = 100.0
        if self._last_rtt_ms is not None:
            # Continuous RTT estimate (not RF RSSI) — avoids bucket jumps at 200/400 ms
            rtt_score = max(15.0, min(95.0, 100.0 - (self._last_rtt_ms / 12.0)))
        error_penalty = min(self._frame_errors * 8, 40)
        combined = min(ping_score, rtt_score) - error_penalty
        raw = max(0.0, min(100.0, round(combined / 5.0) * 5.0))
        if self._last_link_quality_pct is None:
            smoothed = raw
        else:
            smoothed = (self._last_link_quality_pct * 0.8) + (raw * 0.2)
        smoothed = max(0.0, min(100.0, round(smoothed / 5.0) * 5.0))
        self._last_link_quality_pct = smoothed
        return smoothed