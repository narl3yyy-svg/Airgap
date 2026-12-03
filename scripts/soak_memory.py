#!/usr/bin/env python3
"""Memory soak test: two real nodes busy for a while; what keeps growing?

Each round, both ways: chat messages, a file, a burst of call media, pings;
every few rounds the connection is dropped and made again. After a warm-up,
it compares Python's allocations (tracemalloc) at the start and the end,
lists every container on the node that grew, and samples the process's
memory (RSS).

    python3 scripts/soak_memory.py --rounds 60
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import os
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import airgap.web.server  # noqa: E402,F401  (the app's import order)
from airgap.core.messaging.backend import MessagingBackend, NodeConfig  # noqa: E402
from airgap.core.trusted import TrustedPeer  # noqa: E402


def rss_mb() -> float:
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


def make_node(work: Path, name: str) -> MessagingBackend:
    data = work / name
    data.mkdir(parents=True, exist_ok=True)
    os.environ["AIRGAP_DATA_DIR"] = str(data)
    return MessagingBackend(NodeConfig(
        name=name, bind_host="127.0.0.1", tcp_port=0, discovery_port=0, strict_ports=True,
        incoming_dir=str(data / "incoming"), verified_only=False, direct_internet=False,
    ))


def trust(a: MessagingBackend, b: MessagingBackend) -> None:
    ident = b.identities["tcp"]
    a.trusted.add(TrustedPeer(
        hash_id=ident.hash_id, name=ident.name, public_key=ident.public_bytes().hex(),
        tcp_host="127.0.0.1", tcp_port=b.config.tcp_port,
    ))


def sizes(obj: Any, prefix: str = "") -> dict[str, int]:
    """Lengths of the dicts, lists, sets and deques held by an object (one
    level, plus its transports)."""
    out: dict[str, int] = {}
    for name, value in vars(obj).items():
        if hasattr(value, "__len__") and not isinstance(value, (str, bytes, bytearray)):
            try:
                out[prefix + name] = len(value)
            except TypeError:
                pass
    return out


def all_sizes(node: MessagingBackend) -> dict[str, int]:
    out = sizes(node)
    for attr in ("tcp_transport", "udp", "call_relay"):
        sub = getattr(node, attr, None)
        if sub is not None:
            out.update(sizes(sub, attr + "."))
    return out


async def wait_for(pred: Any, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rounds", type=int, default=60)
    ap.add_argument("--warmup", type=int, default=8)
    ap.add_argument("--no-files", action="store_true")
    ap.add_argument("--no-messages", action="store_true")
    ap.add_argument("--no-media", action="store_true")
    ap.add_argument("--no-reconnect", action="store_true")
    args = ap.parse_args()

    if os.environ.get("SOAK_TRIM") == "1":  # (experiment: give freed heap back after each save)
        import ctypes

        from airgap.core.messaging.store import MessageStore

        libc = ctypes.CDLL("libc.so.6")
        real_write = MessageStore.write

        def write_and_trim(self: Any, seq: int, items: Any) -> None:
            real_write(self, seq, items)
            libc.malloc_trim(0)

        MessageStore.write = write_and_trim  # type: ignore[method-assign]
    if os.environ.get("SOAK_CAP"):  # (experiment: a smaller history cap, to see memory level off)
        from airgap.core.messaging import backend as backend_mod
        from airgap.core.messaging import store as store_mod

        backend_mod.MAX_STORED_MESSAGES = store_mod.MAX_STORED_MESSAGES = int(os.environ["SOAK_CAP"])
    work = Path(tempfile.mkdtemp(prefix="airgap-soak-"))
    a, b = make_node(work, "alice"), make_node(work, "bob")
    await a.start()
    await b.start()
    trust(a, b)
    trust(b, a)
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    blob = work / "file.bin"
    blob.write_bytes(os.urandom(256 * 1024))

    async def connect() -> None:
        await a.connect_to_peer(bh)
        assert await a.wait_for_handshake(bh, timeout=15), "no session"
        await wait_for(lambda: b.get_link(ah) is not None and b.get_link(ah).handshake_complete, 10)

    await connect()
    media = os.urandom(1000)

    async def one_round(i: int) -> None:
        for n in range(0 if args.no_messages else 25):
            await a.send_message(bh, f"hello {i}/{n}")
            await b.send_message(ah, f"hi {i}/{n}")
        sent = [] if args.no_files else [await a.send_file(bh, blob), await b.send_file(ah, blob)]
        for _ in range(0 if args.no_media else 300):  # a burst of call media, as the relay sends it
            a._send_call_media(bh, 50000, 50001, media)
            b._send_call_media(ah, 50001, 50000, media)
        await a.ping_peer(bh)
        # (each file lands on the other side: wait until both are complete)
        want = [(b, sent[0]), (a, sent[1])] if sent else []

        def arrived() -> bool:
            for node, info in want:
                t = node._transfers.get(info["id"]) if info else None
                if t is None or t.state != "complete":
                    return False
            return True

        await wait_for(arrived, 30)
        if i % 6 == 5 and not args.no_reconnect:  # the network drops, and comes back
            await a.disconnect_peer(bh)
            await b.disconnect_peer(ah)
            await asyncio.sleep(0.3)
            await connect()

    for i in range(args.warmup):
        await one_round(i)
    gc.collect()
    tracemalloc.start(12)
    before = tracemalloc.take_snapshot()
    size0 = {"alice." + k: v for k, v in all_sizes(a).items()}
    rss0, t0 = rss_mb(), time.monotonic()
    lags: list[float] = []

    async def lag_monitor() -> None:
        """How late a 10 ms timer fires: the event loop being blocked (what
        makes a call stutter)."""
        while True:
            start = time.perf_counter()
            await asyncio.sleep(0.01)
            lags.append((time.perf_counter() - start - 0.01) * 1000)

    monitor = asyncio.ensure_future(lag_monitor())
    rss = []
    for i in range(args.warmup, args.warmup + args.rounds):
        await one_round(i)
        if i % 5 == 0:
            gc.collect()
            rss.append(round(rss_mb(), 1))
    monitor.cancel()
    await asyncio.sleep(2)
    gc.collect()
    after = tracemalloc.take_snapshot()
    size1 = {"alice." + k: v for k, v in all_sizes(a).items()}

    print(f"{args.rounds} rounds in {time.monotonic() - t0:.0f} s; "
          f"RSS {rss0:.1f} -> {rss_mb():.1f} MB; samples {rss}")
    lags.sort()
    if lags:
        print(f"event loop lag: p50 {lags[len(lags) // 2]:.1f} ms, p99 {lags[int(len(lags) * 0.99)]:.1f} ms, "
              f"max {lags[-1]:.1f} ms ({len(lags)} samples)")
    cur, peak = tracemalloc.get_traced_memory()
    print(f"traced Python memory now {cur / 1e6:.1f} MB (peak {peak / 1e6:.1f} MB)")
    print("\nContainers that grew (start -> end):")
    for k in sorted(size1):
        if size1[k] > size0.get(k, 0):
            print(f"  {k}: {size0.get(k, 0)} -> {size1[k]}")
    print("\nTop allocation growth (by line):")
    for stat in after.compare_to(before, "lineno")[:15]:
        if stat.size_diff <= 0:
            continue
        frame = stat.traceback[0]
        print(f"  +{stat.size_diff / 1024:8.1f} KiB  +{stat.count_diff:6d} objs  "
              f"{Path(frame.filename).name}:{frame.lineno}")
    await a.stop()
    await b.stop()


if __name__ == "__main__":
    if os.environ.get("SOAK_SLOW"):  # (name every callback that blocks the loop this long, ms)
        import logging

        logging.basicConfig(level=logging.WARNING)
        loop = asyncio.new_event_loop()
        loop.set_debug(True)
        loop.slow_callback_duration = int(os.environ["SOAK_SLOW"]) / 1000
        loop.run_until_complete(main())
    else:
        asyncio.run(main())
