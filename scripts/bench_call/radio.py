#!/usr/bin/env python3
"""Voice call benchmark over a (simulated) serial radio: real WebRTC voice
through Airgap's real call path, as scripts/bench_call/run.py does for video.

Two Airgap nodes run here, connected only by simulated radio modems
(scripts/radio_sim.py). A page in Electron makes a voice call between them
the way the app does; side A talks in spurts and the page measures the delay
from mouth to ear, what is lost, and how many bytes a second the call puts
on the line.

    python3 scripts/bench_call/radio.py slow              # a 2 KB/s radio
    python3 scripts/bench_call/radio.py slow --legacy     # the call as 0.19.5 made it
    python3 scripts/bench_call/radio.py cable sik --both  # both sides talking

Needs Electron: --electron PATH, or $ELECTRON (npm install electron@44.9.2).
Prints one JSON result per radio; --out FILE appends them to a JSON-lines file.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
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
from airgap.transports import android_serial  # noqa: E402
from scripts.radio_sim import PORTS, RADIOS, RadioBridge  # noqa: E402


def make_node(work: Path, name: str, port: str, baud: int) -> MessagingBackend:
    data = work / name
    data.mkdir(parents=True, exist_ok=True)
    os.environ["AIRGAP_DATA_DIR"] = str(data)
    return MessagingBackend(NodeConfig(
        name=name, bind_host="127.0.0.1", tcp_port=0, discovery_port=0, strict_ports=True,
        incoming_dir=str(data / "incoming"), verified_only=False, direct_internet=False,
        lan_beacons=False, enable_serial=True, serial_port=port, serial_baud=baud,
    ))


def on_radio(x: MessagingBackend, y: MessagingBackend) -> bool:
    link = x.get_link(y.identities["tcp"].hash_id)
    return bool(link and link.up and link.transport == "serial")


async def wait_for(cond: Any, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        await asyncio.sleep(0.05)
    return bool(cond())


async def run(radio: str, args: argparse.Namespace) -> dict[str, Any]:
    bridge = RadioBridge(radio, seed=args.seed)
    android_serial._bridge = lambda: bridge  # type: ignore[assignment]
    work = Path(tempfile.mkdtemp(prefix="airgap-radio-call-"))
    baud = RADIOS[radio].baud
    a = make_node(work, "alice", PORTS[0], baud)
    b = make_node(work, "bob", PORTS[1], baud)
    await a.start()
    await b.start()
    runner: web.AppRunner | None = None
    proc: subprocess.Popen[str] | None = None
    try:
        for x, y in ((a, b), (b, a)):
            ident = y.identities["tcp"]
            x.trusted.add(TrustedPeer(hash_id=ident.hash_id, name=ident.name,
                                      public_key=ident.public_bytes().hex()))
        ah, bh = a.identities["tcp"].hash_id, b.identities["tcp"].hash_id
        await a.radio_tick(now_open=True)
        await b.radio_tick(now_open=True)
        assert await wait_for(lambda: on_radio(a, b) and on_radio(b, a), 180), "no radio session"
        await asyncio.sleep(3.0)  # (pings, the media hello)
        if args.legacy:
            for node, peer in ((a, bh), (b, ah)):
                link = node.get_link(peer)
                assert link is not None
                link.scratch.pop("compact_media", None)
                node._handle_media_hello = lambda _l, _b: None  # type: ignore[method-assign]
                node._legacy_media = True  # type: ignore[attr-defined]

        result: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        kinds: dict[str, dict[str, list[int]]] = {"a": {}, "b": {}}
        arrived: dict[str, dict[str, list[int]]] = {"a": {}, "b": {}}
        # (--trace: every packet; RTP ones with their sequence number)
        trace: list[tuple[float, str, str, str, int, int]] = []

        def count(node: MessagingBackend, side: str) -> None:
            send = getattr(node, "_send_radio_media", None)
            if send is None:  # (0.19.5 and earlier)
                return

            def counted(link: Any, src: int, dst: int, payload: bytes) -> None:
                first, second = payload[0], payload[1] if len(payload) > 1 else 0
                if first < 4:
                    kind = "stun"
                elif 20 <= first < 64:
                    kind = "dtls"
                elif 64 <= second & 0x7F <= 95:
                    kind = "rtcp"
                else:
                    kind = "voice" if len(payload) > 30 else "silence"
                got = kinds[side].setdefault(kind, [0, 0])
                got[0] += 1
                got[1] += len(payload)
                seq = int.from_bytes(payload[2:4], "big") if kind in ("voice", "silence") else -1
                trace.append((time.monotonic(), side, "out", kind, len(payload), seq))
                send(link, src, dst, payload)

            node._send_radio_media = counted  # type: ignore[method-assign]
            relay = node.call_relay
            if relay is not None:
                deliver = relay.deliver

                def delivered(hash_id: str, src: int, dst: int, packet: bytes) -> Any:
                    first = packet[0] if packet else 255
                    kind = ("stun-req" if packet[:2] == b"\x00\x01" else "stun" if first < 4
                            else "dtls" if 20 <= first < 64 else "media")
                    got = arrived[side].setdefault(kind, [0, 0])
                    got[0] += 1
                    got[1] += len(packet)
                    seq = int.from_bytes(packet[2:4], "big") if kind == "media" else -1
                    trace.append((time.monotonic(), side, "in", kind, len(packet), seq))
                    return deliver(hash_id, src, dst, packet)

                relay.deliver = delivered  # type: ignore[method-assign]

        count(a, "a")
        count(b, "b")
        marks: dict[str, tuple[float, dict[str, float | int], dict[str, float | int]]] = {}
        kinds_at: dict[str, str] = {}
        static = ROOT / "airgap" / "web" / "static"
        page = (Path(__file__).parent / "radio.html").read_text()

        def line_stats(node: MessagingBackend) -> dict[str, float | int]:
            assert node.serial_transport is not None
            return node.serial_transport.link_stats()

        async def index(_r: web.Request) -> web.Response:
            return web.Response(text=page, content_type="text/html")

        async def static_file(r: web.Request) -> web.Response:
            if r.match_info["name"] != "call_tuning.js":
                raise web.HTTPNotFound()
            return web.FileResponse(static / "call_tuning.js",
                                    headers={"Content-Type": "application/javascript"})

        async def ice(r: web.Request) -> web.Response:
            node, peer = (a, bh) if r.query.get("side") == "a" else (b, ah)
            if args.relay_ip and node.call_relay is not None:
                await node.call_relay.ensure_interface_endpoints([args.relay_ip])
                node.call_relay._is_local = (  # type: ignore[method-assign]
                    lambda ip: ip == args.relay_ip or ip.startswith("127."))
            return web.json_response(await node.call_ice_config(peer))

        async def mark(r: web.Request) -> web.Response:
            marks[r.query.get("what", "")] = (time.monotonic(), line_stats(a), line_stats(b))
            kinds_at[r.query.get("what", "")] = json.dumps(kinds)
            return web.json_response({"ok": True})

        async def post_result(r: web.Request) -> web.Response:
            if not result.done():
                result.set_result(json.loads(await r.text()))
            return web.json_response({"ok": True})

        app = web.Application()
        app.router.add_get("/", index)
        app.router.add_get("/static/{name}", static_file)
        app.router.add_get("/ice", ice)
        app.router.add_get("/mark", mark)
        app.router.add_post("/result", post_result)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", args.port).start()
        query = (f"secs={args.secs}&both={int(args.both)}&legacy={int(args.legacy)}"
                 f"&video={int(args.video)}")
        url = f"http://127.0.0.1:{args.port}/?{query}"
        proc = subprocess.Popen(
            [args.electron, "--ozone-platform=x11", str(Path(__file__).parent / "runner.js"), url],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            res = await asyncio.wait_for(result, timeout=args.secs + 150)
        except TimeoutError:
            res = {"error": "no result from the page"}
        res["radio"] = radio
        if "start" in marks and "end" in marks:
            (t0, a0, b0), (t1, a1, b1) = marks["start"], marks["end"]
            secs = t1 - t0
            res["line"] = {
                "a_bytes_per_s": round((a1["bytes_out"] - a0["bytes_out"]) / secs),
                "b_bytes_per_s": round((b1["bytes_out"] - b0["bytes_out"]) / secs),
                "a_datagrams_dropped": a1["datagrams_dropped"] - a0["datagrams_dropped"],
                "b_datagrams_dropped": b1["datagrams_dropped"] - b0["datagrams_dropped"],
                "line_rate_measured": round(getattr(a, "radio_rate", lambda: 0)()),
            }
        if "start" in kinds_at and "end" in kinds_at:
            # kind -> [packets, bytes] the browsers sent while the call was measured
            first, last = json.loads(kinds_at["start"]), json.loads(kinds_at["end"])
            res["from_the_browser"] = {
                side: {kind: [n - first[side].get(kind, [0, 0])[0],
                              size - first[side].get(kind, [0, 0])[1]]
                       for kind, (n, size) in last[side].items()}
                for side in last
            }
            res["line"]["a_packets"] = {k: a1[k] - a0[k] for k in
                                        ("datagrams_out", "messages_out", "resent")}
            res["line"]["b_packets"] = {k: b1[k] - b0[k] for k in
                                        ("datagrams_out", "messages_out", "resent")}
        res["air"] = bridge.stats()
        if args.trace and trace:
            t0 = trace[0][0]
            with open(args.trace, "w") as f:
                for at, side, way, kind, size, seq in trace:
                    f.write(f"{at - t0:8.3f} {side} {way:3} {kind:8} {size} {seq}\n")
        if res.get("error"):  # what each browser sent, and what reached it
            res["sent"], res["arrived"] = kinds, arrived
            res["line_stats"] = {"a": line_stats(a), "b": line_stats(b)}
        if res.get("error") and proc.stdout is not None:
            proc.terminate()
            print(proc.communicate(timeout=10)[0][-3000:], file=sys.stderr)
        return res
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        if runner is not None:
            await runner.cleanup()
        await a.stop()
        await b.stop()
        bridge.stop()


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("radios", nargs="*", default=["slow"])
    ap.add_argument("--secs", type=int, default=30)
    ap.add_argument("--both", action="store_true", help="both sides talk (in turns)")
    ap.add_argument("--video", action="store_true",
                    help="a picture too, where the line is fast enough for one")
    ap.add_argument("--legacy", action="store_true", help="the call as 0.19.5 made it")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--electron", default=os.environ.get("ELECTRON", "electron"))
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--relay-ip", default=os.environ.get("BENCH_RELAY_IP", ""),
                    help="an address of this machine the browser reaches the relays at "
                         "(when the app can't see the interfaces itself: a network namespace)")
    ap.add_argument("--out", default="")
    ap.add_argument("--trace", default="", help="write every call packet's time to this file")
    args = ap.parse_args()
    for radio in args.radios:
        line = json.dumps(await run(radio, args))
        print(line, flush=True)
        if args.out:
            with open(args.out, "a") as f:
                f.write(line + "\n")


if __name__ == "__main__":
    asyncio.run(main())
