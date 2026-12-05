#!/usr/bin/env python3
"""Video call benchmark: real WebRTC video through Airgap's real call path.

Two Airgap nodes run here, paired and connected. A page (in Electron, the
desktop app's engine) makes a two-way 720p video call between them: each
side's browser talks only to its own node's TURN relay, and the nodes carry
the media over their encrypted link, as in the app. The link between the two
nodes can be made worse, like a real network:

    clean      nothing added (loopback)
    wifi       15 ms each way (±8 ms jitter), 0.5 % loss
    mobile     50 ms each way (±25 ms jitter), 3 % loss
    congested  20 ms, 0.5 % loss, and only 1.2 Mbit/s each way (a queue that
               drops when it holds over 150 ms)

    python3 scripts/bench_call/run.py --net wifi --profile tuned
    python3 scripts/bench_call/run.py --mode direct          # plain WebRTC, no Airgap

Needs Electron: --electron PATH, or $ELECTRON (npm install electron@44.9.2).
Prints one JSON result; --out FILE appends it to a JSON-lines file.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from aiohttp import web  # noqa: E402

import airgap.web.server  # noqa: E402,F401  (the app's import order)
from airgap.core.messaging.backend import MessagingBackend, NodeConfig  # noqa: E402
from airgap.core.trusted import TrustedPeer  # noqa: E402

NETS: dict[str, dict[str, float]] = {
    "clean": {},
    "wifi": {"delay": 0.015, "jitter": 0.008, "loss": 0.005},
    "mobile": {"delay": 0.050, "jitter": 0.025, "loss": 0.03},
    "congested": {"delay": 0.020, "loss": 0.005, "rate": 1_200_000, "queue": 0.150},
}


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


class Impairment:
    """Delay, jitter, loss and a rate limit on one node's outgoing call media
    (datagrams and stream sends alike). Order is kept, as on a real link."""

    def __init__(self, net: dict[str, float], seed: int) -> None:
        self.net = net
        self.rng = random.Random(seed)
        self.busy_until = 0.0
        self.last_out = 0.0
        self.sent = self.dropped = 0

    def schedule(self, size: int, deliver: Any, reliable: bool = False) -> None:
        """``reliable`` (the ordered stream, as TCP): a lost packet isn't
        lost but resent after a timeout, and everything after it waits."""
        loop = asyncio.get_running_loop()
        now = loop.time()
        self.sent += 1
        extra = 0.0
        if self.rng.random() < self.net.get("loss", 0):
            self.dropped += 1
            if not reliable:
                return
            extra = 0.2 + 2 * self.net.get("delay", 0)  # (TCP's minimum retransmit timeout + a round trip)
        at = now
        rate = self.net.get("rate")
        if rate:
            start = max(now, self.busy_until)
            if start - now > self.net.get("queue", 0.15) and not reliable:
                self.dropped += 1
                return
            self.busy_until = start + size * 8 / rate
            at = self.busy_until
        delay = self.net.get("delay", 0) + self.rng.uniform(-1, 1) * self.net.get("jitter", 0)
        out = max(at + max(0.0, delay) + extra, self.last_out)  # (no reordering)
        self.last_out = out
        if out <= now:
            deliver()
        else:
            loop.call_at(out, deliver)


def impair(node: MessagingBackend, imp: Impairment, counts: dict[str, int]) -> None:
    tcp = node.tcp_transport
    assert tcp is not None
    orig_dgram = tcp.send_datagram
    orig_raw = node._send_raw

    def send_datagram(peer_id: str, payload: bytes) -> bool:
        conn = tcp._connections.get(peer_id)
        if not getattr(conn, "send_datagram", None):
            return False  # (no UDP on this connection: the stream path is used)
        counts["datagrams"] += 1
        imp.schedule(len(payload), lambda: orig_dgram(peer_id, payload))
        return True

    async def send_raw(peer_id: str, transport: str, packet: bytes) -> None:
        counts["stream"] += 1
        imp.schedule(len(packet), lambda: asyncio.ensure_future(orig_raw(peer_id, transport, packet)), reliable=True)

    tcp.send_datagram = send_datagram  # type: ignore[method-assign]
    node._send_raw = send_raw  # type: ignore[method-assign]

    # The UDP lane for call media (LAN/VPN links, 0.19.0 on)
    lane_of = getattr(node, "media_lane", None)
    if lane_of is not None:
        from airgap.transports.udp import DGRAM_HDR, HEADER, TAG

        class Lane:
            def __init__(self, conn: Any) -> None:
                self.conn = conn

            def send_datagram(self, body: bytes) -> bool:
                if len(body) > self.conn._max_datagram - HEADER.size - TAG - DGRAM_HDR.size:
                    return False
                counts["lane"] += 1
                imp.schedule(len(body), lambda: self.conn.send_datagram(body))
                return True

        def media_lane(hash_id: str) -> Any:
            conn = lane_of(hash_id)
            return Lane(conn) if conn is not None else None

        node.media_lane = media_lane  # type: ignore[method-assign]


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["airgap", "direct"], default="airgap")
    ap.add_argument("--profile", choices=["baseline", "tuned"], default="tuned")
    ap.add_argument("--net", choices=sorted(NETS), default="clean")
    ap.add_argument("--secs", type=int, default=30)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--opts", default="", help="JSON overrides for call_tuning.js CAMERA (experiments)")
    ap.add_argument("--relay", choices=["current", "task-per-packet"], default="current",
                    help="task-per-packet: the relay as it was up to 0.18.9")
    ap.add_argument("--no-lane", action="store_true",
                    help="no UDP lane for media on the TCP link (as up to 0.18.9)")
    ap.add_argument("--electron", default=os.environ.get("ELECTRON", "electron"))
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--relay-ip", default=os.environ.get("BENCH_RELAY_IP", ""),
                    help="an address of this machine the browser reaches the relays at "
                         "(when the app can't see the interfaces itself: a network namespace)")
    ap.add_argument("--out", default="")
    ap.add_argument("--label", default="")
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="airgap-bench-"))
    a, b = make_node(work, "alice"), make_node(work, "bob")
    await a.start()
    await b.start()
    trust(a, b)
    trust(b, a)
    ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
    await a.connect_to_peer(bh)
    assert await a.wait_for_handshake(bh, timeout=15), "nodes didn't connect"
    await asyncio.sleep(1.0)
    if args.no_lane:
        for node in (a, b):
            node.ensure_media_lane = lambda _h: None  # type: ignore[method-assign]

    if args.relay == "task-per-packet":
        from airgap.core.messaging import turn
        from airgap.utils.tasks import spawn

        def old_forward(self: Any, alloc: Any, peer: tuple[str, int], payload: bytes) -> None:
            if peer[0] != turn.virtual_ip(alloc.peer_hash):
                return
            self.relayed_out += 1

            async def send() -> None:  # (a task for every packet, as before)
                self._send_media(alloc.peer_hash, alloc.relay_port, peer[1], payload)

            spawn(send())

        turn.LocalTurnServer._forward = old_forward  # type: ignore[method-assign]

    net = NETS[args.net]
    counts = {"datagrams": 0, "lane": 0, "stream": 0}
    imps = [Impairment(net, 1), Impairment(net, 2)]
    if net:
        impair(a, imps[0], counts)
        impair(b, imps[1], counts)
    else:  # count only
        for node in (a, b):
            impair(node, Impairment({}, 0), counts)

    result: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    page = (Path(__file__).parent / "page.html").read_text()
    static = ROOT / "airgap" / "web" / "static"

    async def index(_r: web.Request) -> web.Response:
        return web.Response(text=page, content_type="text/html")

    async def static_file(r: web.Request) -> web.Response:
        name = r.match_info["name"]
        if name != "call_tuning.js":
            raise web.HTTPNotFound()
        return web.FileResponse(static / name, headers={"Content-Type": "application/javascript"})

    async def ice(r: web.Request) -> web.Response:
        side = r.query.get("side")
        node, peer = (a, bh) if side == "a" else (b, ah)
        if args.relay_ip and node.call_relay is not None:
            await node.call_relay.ensure_interface_endpoints([args.relay_ip])
            node.call_relay._is_local = (  # type: ignore[method-assign]
                lambda ip: ip == args.relay_ip or ip.startswith("127."))
        return web.json_response(await node.call_ice_config(peer))

    async def post_result(r: web.Request) -> web.Response:
        if not result.done():
            result.set_result(json.loads(await r.text()))
        return web.json_response({"ok": True})

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/static/{name}", static_file)
    app.router.add_get("/ice", ice)
    app.router.add_post("/result", post_result)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", args.port).start()

    query = f"mode={args.mode}&profile={args.profile}&secs={args.secs}&fps={args.fps}"
    if args.opts:
        from urllib.parse import quote

        query += "&o=" + quote(args.opts)
    url = f"http://127.0.0.1:{args.port}/?{query}"
    proc = subprocess.Popen([args.electron, "--ozone-platform=x11", str(Path(__file__).parent / "runner.js"), url],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    cpu0, t0 = resource.getrusage(resource.RUSAGE_SELF), time.monotonic()
    relay0 = (a.call_relay.relayed_out + b.call_relay.relayed_out) if a.call_relay and b.call_relay else 0
    try:
        res = await asyncio.wait_for(result, timeout=args.secs + 90)
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            out = ""
    cpu1, t1 = resource.getrusage(resource.RUSAGE_SELF), time.monotonic()
    relayed = (a.call_relay.relayed_out + b.call_relay.relayed_out) - relay0 if a.call_relay and b.call_relay else 0
    res.update({
        "label": args.label, "net": args.net, "relay": args.relay,
        "nodes_cpu_pct_of_one_core": round(100 * ((cpu1.ru_utime + cpu1.ru_stime) - (cpu0.ru_utime + cpu0.ru_stime)) / (t1 - t0), 1),
        "relayed_packets_per_s": round(relayed / (t1 - t0)),
        "link": dict(counts), "dropped_by_emulation": sum(i.dropped for i in imps),
        "lane": bool(getattr(a, "_media_lanes", {}).get(bh)),
    })
    if not res.get("a_to_b"):
        print(out[-3000:], file=sys.stderr)
    await runner.cleanup()
    await a.stop()
    await b.stop()
    line = json.dumps(res)
    print(line)
    if args.out:
        with open(args.out, "a") as f:
            f.write(line + "\n")


if __name__ == "__main__":
    asyncio.run(main())
