"""What the link counts (Settings → Serial shows it)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class LinkStats:
    bytes_out: int = 0
    bytes_in: int = 0
    packets_in: int = 0
    bad_packets: int = 0  # CRC errors and stretches of garbage
    junk_bytes: int = 0  # bytes that weren't part of any good packet
    resent: int = 0
    messages_out: int = 0
    messages_in: int = 0
    given_up: int = 0
    datagrams_out: int = 0
    datagrams_in: int = 0
    datagrams_dropped: int = 0  # too many waiting: the oldest (stale) went
    last_rx: float = 0.0  # time.time() of the last good packet
    rate: float = 0.0  # current pacing rate, bytes/s
    rtt: float = 0.0  # measured answer time for a round, s
    delivery: float = 0.0  # rate the other side receives our packets at (from its answers)
    loss: float = 0.0  # share of our packets lost (smoothed)

    def to_dict(self) -> dict[str, float | int]:
        return dict(self.__dict__)
