"""Simulated USB serial radio modems for two phones (stands in for the Android
``UsbSerialBridge``), close to real hardware:

- **Adapter** (FTDI / CP210x / CDC on the phone): bytes leave at the serial
  line's speed (baud / 10 bytes a second), a write blocks while the adapter's
  small buffer is full, each write costs a USB transfer, and reads return USB
  packets of at most 62 bytes.
- **Radio**: gathers serial bytes into air packets (full, or after a short
  pause in the serial stream), sends them at its *air* rate with a per-packet
  overhead (preamble, sync, header), and has a buffer that overflows when the
  serial side is faster than the air (no flow control: bytes are lost).
- **Air**: ``full`` (both ways at once: a cable, a full-duplex link),
  ``tdm`` (one way at a time, the radio's own MAC takes turns, like SiK
  telemetry radios: no collisions but a turnaround gap), or ``raw`` (one way
  at a time with no MAC, like LoRa serial bridges: two transmissions at once
  destroy each other).
- Air packets are lost at random (``loss``), and in **fades** (``fade_every``,
  ``fade_len``, ``fade_loss``): a hill, a building, a vehicle passing, or
  interference blocks the link for a while and most packets in that time are
  lost (a two-state Gilbert-Elliott channel, each direction on its own).
- A radio without its own checksum passes **damaged** packets on
  (``corrupt``: a few bytes changed).
- A radio that forwards over a network of its own (mesh radios) adds a
  varying delay (``jitter``), but keeps the order.

Adapters can be plugged in and out while the app runs (``plug`` / ``unplug``).
"""

from __future__ import annotations

import json
import random
import threading
import time
from dataclasses import dataclass, field

PORTS = ["usb:0403:6015#0", "usb:303a:1001#0"]


@dataclass
class Radio:
    """One kind of radio modem pair."""

    name: str
    baud: int = 57600
    air_rate: float = 8000.0  # payload bytes a second on the air
    air_overhead: float = 0.004  # seconds per air packet (preamble, sync, header)
    max_packet: int = 252  # payload bytes per air packet
    gather: float = 0.002  # send a partial packet after this much serial silence
    duplex: str = "tdm"  # full | tdm | raw
    turnaround: float = 0.010  # tdm/raw: switching between sending and receiving
    buffer: int = 2048  # radio's serial-to-air buffer (bytes); overflow is lost
    loss: float = 0.02  # air packets lost
    latency: float = 0.005  # extra delay to the other adapter
    jitter: float = 0.0  # up to this much more, at random (order is kept)
    fade_every: float = 0.0  # s between fades, on average (0: none)
    fade_len: float = 0.3  # s a fade lasts, on average
    fade_loss: float = 0.9  # air packets lost during a fade
    corrupt: float = 0.0  # air packets that arrive with bytes changed


RADIOS = {
    # A USB serial cable between the phones (null modem): the line is the limit.
    "cable": Radio("cable", air_rate=1e9, air_overhead=0.0, max_packet=64, duplex="full",
                   turnaround=0.0, buffer=1 << 20, loss=0.0, latency=0.001),
    # SiK / 3DR telemetry radios at their defaults: 64 kbps air, its own TDM.
    "sik": Radio("sik", air_rate=7000.0, air_overhead=0.006, max_packet=252, duplex="tdm",
                 turnaround=0.012, buffer=2048, loss=0.02, latency=0.004),
    # SiK with error correction on (halves the air rate), more loss.
    "sik-ecc": Radio("sik-ecc", air_rate=3500.0, air_overhead=0.008, max_packet=252,
                     duplex="tdm", turnaround=0.015, buffer=2048, loss=0.05, latency=0.004),
    # A LoRa serial bridge at a fast setting: no MAC, collisions, long packets.
    "lora": Radio("lora", air_rate=2700.0, air_overhead=0.025, max_packet=240, gather=0.004,
                  duplex="raw", turnaround=0.008, buffer=1000, loss=0.03, latency=0.004),
    # A radio that gets 2 KB/s across, both ways together (long-range settings).
    "slow": Radio("slow", air_rate=2000.0, air_overhead=0.004, max_packet=200, duplex="tdm",
                  turnaround=0.010, buffer=1024, loss=0.01, latency=0.004),
    # The same line speed with no radio: a 19,200 baud cable (1.9 KB/s each way).
    "cable-19k": Radio("cable-19k", baud=19200, air_rate=1e9, air_overhead=0.0, max_packet=64,
                       duplex="full", turnaround=0.0, buffer=1 << 20, loss=0.0, latency=0.001),
    # A fast USB serial cable or bridge (460,800 baud: 46 KB/s), enough for video.
    "cable-fast": Radio("cable-fast", baud=460800, air_rate=1e9, air_overhead=0.0,
                        max_packet=64, duplex="full", turnaround=0.0, buffer=1 << 20, loss=0.0,
                        latency=0.001),
    # A LoRa serial bridge at the edge of its range: one packet in six is lost.
    "lora-noisy": Radio("lora-noisy", air_rate=4200.0, air_overhead=0.020, max_packet=240,
                        gather=0.004, duplex="raw", turnaround=0.008, buffer=2048, loss=0.16,
                        latency=0.004),
    # The same losses on a radio that takes turns by itself.
    "tdm-noisy": Radio("tdm-noisy", air_rate=4200.0, air_overhead=0.010, max_packet=240,
                       duplex="tdm", turnaround=0.010, buffer=2048, loss=0.16, latency=0.004),
    # A radio that takes turns by itself (64 kbps air), out in the field:
    # every few seconds something blocks the path for a moment.
    "tdm-fade": Radio("tdm-fade", air_rate=7000.0, air_overhead=0.006, max_packet=252,
                      duplex="tdm", turnaround=0.012, buffer=2048, loss=0.03, latency=0.004,
                      fade_every=4.0, fade_len=0.35, fade_loss=0.95),
    # The same at the edge of its range, with interference: one packet in ten
    # lost, short fades often, and a few damaged packets passed on.
    "tdm-edge": Radio("tdm-edge", air_rate=7000.0, air_overhead=0.006, max_packet=252,
                      duplex="tdm", turnaround=0.012, buffer=2048, loss=0.10, latency=0.004,
                      fade_every=2.0, fade_len=0.2, fade_loss=0.9, corrupt=0.02),
    # A mesh / IP radio with a serial port: fast, full duplex, but every
    # packet crosses the radio's own network (varying delay), some lost.
    "mesh": Radio("mesh", air_rate=30000.0, air_overhead=0.002, max_packet=252,
                  duplex="full", turnaround=0.0, buffer=8192, loss=0.03, latency=0.02,
                  jitter=0.06, fade_every=6.0, fade_len=0.25, fade_loss=0.8),
    # A LoRa bridge (no MAC) out in the field: fades as well as collisions.
    "lora-fade": Radio("lora-fade", air_rate=2700.0, air_overhead=0.025, max_packet=240,
                       gather=0.004, duplex="raw", turnaround=0.008, buffer=1000, loss=0.03,
                       latency=0.004, fade_every=5.0, fade_len=0.4, fade_loss=0.95),
    # A noisy full-duplex link (ESP-NOW / Bluetooth bridges at the edge of range).
    "noisy": Radio("noisy", air_rate=20000.0, air_overhead=0.002, max_packet=200,
                   duplex="full", turnaround=0.0, buffer=4096, loss=0.10, latency=0.02),
}


@dataclass
class _Side:
    port: str
    plugged: bool = True
    gen: int = 0
    to_radio: list[tuple[float, bytes]] = field(default_factory=list)  # (arrives, bytes)
    serial_free: float = 0.0  # when the adapter's line is free again
    radio_buf: bytearray = field(default_factory=bytearray)
    last_in: float = 0.0  # when the last serial byte reached the radio
    rx: list[tuple[float, bytes]] = field(default_factory=list)  # to the phone
    rx_free: float = 0.0
    on_air_until: float = 0.0
    sending: bytes = b""
    overflow: int = 0
    sent_packets: int = 0
    lost_packets: int = 0
    collided: int = 0
    corrupted: int = 0
    fade_until: float = 0.0  # this direction is in a fade until then
    next_fade: float = 0.0


class RadioBridge:
    """Two phones' adapters and radios (the Android UsbSerialBridge API)."""

    def __init__(self, radio: Radio | str = "sik", *, seed: int = 7,
                 write_cost: float = 0.0015, plugged: tuple[bool, bool] = (True, True)) -> None:
        self.radio = RADIOS[radio] if isinstance(radio, str) else radio
        self.byte_time = 10.0 / self.radio.baud
        self.write_cost = write_cost
        self.rnd = random.Random(seed)
        self.sides = {p: _Side(p, plugged=pl) for p, pl in zip(PORTS, plugged, strict=True)}
        self.gens: dict[int, str] = {}
        self.cond = threading.Condition()
        self._turn = 0  # tdm: whose turn is next when both want the air
        self._stop = False
        self._thread = threading.Thread(target=self._air_loop, daemon=True)
        self._thread.start()

    # ── Test controls ──

    def plug(self, port: str) -> None:
        with self.cond:
            self.sides[port].plugged = True

    def unplug(self, port: str) -> None:
        with self.cond:
            side = self.sides[port]
            side.plugged = False
            for gen, p in list(self.gens.items()):
                if p == port:
                    del self.gens[gen]

    def stop(self) -> None:
        self._stop = True

    def stats(self) -> dict[str, dict[str, int]]:
        return {p: {"overflow": s.overflow, "air_packets": s.sent_packets,
                    "lost": s.lost_packets, "collided": s.collided,
                    "corrupted": s.corrupted}
                for p, s in self.sides.items()}

    # ── UsbSerialBridge API ──

    def listPorts(self) -> str:  # noqa: N802 - Java names
        return json.dumps([{"device": p, "description": p, "accessible": True, "attached": i}
                           for i, (p, s) in enumerate(self.sides.items()) if s.plugged])

    def requestPermission(self, port: str) -> bool:  # noqa: N802
        return True

    def open(self, port: str, baud: int, ask: bool) -> int:
        with self.cond:
            side = self.sides.get(port)
            if side is None or not side.plugged:
                return -2
            gen = max(self.gens, default=0) + 1
            self.gens[gen] = port
            side.gen = gen
            return gen

    def getLastError(self) -> str:  # noqa: N802
        return ""

    def isOpen(self, gen: int) -> bool:  # noqa: N802
        return gen in self.gens

    def close(self, gen: int) -> None:
        with self.cond:
            self.gens.pop(gen, None)

    def write(self, gen: int, data: bytes, timeout_ms: int) -> None:
        with self.cond:
            port = self.gens.get(gen)
            if port is None:
                raise OSError("device gone")
            side = self.sides[port]
        time.sleep(self.write_cost)  # (one USB transfer)
        with self.cond:
            now = time.monotonic()
            start = max(now, side.serial_free)
            side.serial_free = start + len(data) * self.byte_time
            side.to_radio.append((side.serial_free, bytes(data)))
            done = side.serial_free
            self.cond.notify_all()
        wait = done - time.monotonic() - 256 * self.byte_time  # (adapter buffer)
        if wait > 0:
            time.sleep(wait)

    def read(self, gen: int, size: int, timeout_ms: int) -> bytes:
        deadline = time.monotonic() + timeout_ms / 1000
        with self.cond:
            while True:
                port = self.gens.get(gen)
                if port is None:
                    raise OSError("device gone")
                ready = self.sides[port].rx
                now = time.monotonic()
                if ready and ready[0][0] <= now:
                    out = bytearray()
                    while ready and ready[0][0] <= now and len(out) < 62:
                        at, chunk = ready[0]
                        take = chunk[: 62 - len(out)]
                        out += take
                        if len(take) == len(chunk):
                            ready.pop(0)
                        else:
                            ready[0] = (at, chunk[len(take):])
                    return bytes(out)
                if now >= deadline:
                    return b""
                wake = deadline if not ready else min(deadline, ready[0][0])
                self.cond.wait(max(0.0005, wake - now))

    # ── The air ──

    def _air_loop(self) -> None:
        r = self.radio
        a, b = self.sides.values()
        while not self._stop:
            with self.cond:
                now = time.monotonic()
                for side in (a, b):
                    self._serial_in(side, now)
                for side, other in ((a, b), (b, a)):
                    if side.sending and now >= side.on_air_until:
                        self._land(side, other, now)
                for side, other in self._order(a, b):
                    if side.sending or not side.radio_buf:
                        continue
                    full = len(side.radio_buf) >= r.max_packet
                    if not full and now - side.last_in < r.gather:
                        continue
                    if r.duplex == "tdm" and (other.sending or now < other.on_air_until
                                              + r.turnaround):
                        continue  # the radio's MAC waits for the other side's slot
                    if (r.duplex == "tdm" and other.radio_buf
                            and side.on_air_until > other.on_air_until):
                        continue  # (slots alternate while both have something to send)
                    payload = bytes(side.radio_buf[: r.max_packet])
                    del side.radio_buf[: r.max_packet]
                    side.sending = payload
                    side.on_air_until = now + r.air_overhead + len(payload) / r.air_rate
                    side.sent_packets += 1
                    if r.duplex == "raw" and other.sending:
                        side.collided += 1
                        other.collided += 1
                        side.sending = other.sending = b"\0"  # both lost
                self.cond.notify_all()
            time.sleep(0.0005)

    def _order(self, a: _Side, b: _Side) -> list[tuple[_Side, _Side]]:
        self._turn ^= 1  # (fair when both want the air)
        return [(a, b), (b, a)] if self._turn else [(b, a), (a, b)]

    def _serial_in(self, side: _Side, now: float) -> None:
        while side.to_radio and side.to_radio[0][0] <= now:
            _at, data = side.to_radio.pop(0)
            room = self.radio.buffer - len(side.radio_buf)
            if room < len(data):
                side.overflow += len(data) - max(room, 0)
            side.radio_buf += data[: max(room, 0)]
            side.last_in = now

    def _land(self, side: _Side, other: _Side, now: float) -> None:
        payload, side.sending = side.sending, b""
        if payload == b"\0" or not other.plugged:
            return
        r = self.radio
        if r.fade_every:
            # (Fades come on their own clock, whether anything is sent or not.)
            if not side.next_fade:
                side.next_fade = now + self.rnd.expovariate(1 / r.fade_every)
            while now >= side.next_fade:
                side.fade_until = side.next_fade + self.rnd.expovariate(1 / r.fade_len)
                side.next_fade = side.fade_until + self.rnd.expovariate(1 / r.fade_every)
        fading = now < side.fade_until
        if self.rnd.random() < (r.fade_loss if fading else r.loss):
            side.lost_packets += 1
            return
        if r.corrupt and self.rnd.random() < r.corrupt:
            damaged = bytearray(payload)
            for _ in range(self.rnd.randint(1, 3)):
                damaged[self.rnd.randrange(len(damaged))] ^= 1 << self.rnd.randrange(8)
            payload = bytes(damaged)
            side.corrupted += 1
        arrive = max(now + r.latency + self.rnd.uniform(0, r.jitter), other.rx_free)
        arrive += len(payload) * self.byte_time  # into the phone at the line's speed
        other.rx_free = arrive
        other.rx.append((arrive, payload))
