"""Airgap CLI entry point."""

from __future__ import annotations

import argparse
import asyncio
import sys

from airgap import __version__
from airgap.core.messaging.backend import NodeConfig
from airgap.core.messaging.constants import (
    DEFAULT_TCP_PORT,
    DISCOVERY_PORT,
    WEB_PORT,
)
from airgap.core.node import AirgapNode
from airgap.core.settings import AppSettings, SettingsStore
from airgap.utils.logging import get_logger, setup_logging
from airgap.utils.shutdown import GracefulShutdown
from airgap.web.server import run_web_server, shutdown_web_server

log = get_logger(__name__)

_android_web_port: dict[str, int] = {"port": WEB_PORT}
_android_server_ready: bool = False
_android_server_started: bool = False
_running_node: dict[str, object] = {}


def _android_port_open(port: int) -> bool:
    import socket

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="airgap",
        description="Airgap — Secure peer-to-peer communication over Serial and TCP/IP",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    web = sub.add_parser("web", help="Start local HTTPS web UI + P2P node")
    web.add_argument("--name", default="", help="Display name (overrides saved settings)")
    web.add_argument(
        "--port",
        type=int,
        default=0,
        help=f"HTTPS web UI port (default from settings or {WEB_PORT})",
    )
    web.add_argument(
        "--tcp-port",
        type=int,
        default=0,
        help=f"TCP transport port (default from settings or {DEFAULT_TCP_PORT})",
    )
    web.add_argument(
        "--discovery-port",
        type=int,
        default=0,
        help=f"UDP discovery port (default from settings or {DISCOVERY_PORT})",
    )
    web.add_argument("--bind", default="0.0.0.0", help="TCP transport bind address")
    web.add_argument("--serial", action="store_true", help="Enable USB serial transport")
    web.add_argument("--serial-port", default="", help="Serial device path")
    web.add_argument("--no-tcp", action="store_true", help="Disable TCP transport")
    web.add_argument("--log-level", default="INFO", help="Log level")
    web.add_argument(
        "--debug",
        action="store_true",
        help="Verbose debug logging (all backend activity)",
    )
    web.add_argument(
        "--desktop",
        action="store_true",
        help=argparse.SUPPRESS,  # (run by the desktop app: see desktop/main.js)
    )

    send = sub.add_parser("send", help="Send a message (CLI)")
    send.add_argument("--recipient", required=True, help="Recipient hash ID")
    send.add_argument("--text", required=True, help="Message text")
    send.add_argument("--host", help="Peer host (if not discovered)")
    send.add_argument("--port", type=int, default=DEFAULT_TCP_PORT)
    send.add_argument("--name", default="airgap-cli")
    send.add_argument("--log-level", default="WARNING")

    sub.add_parser("identity", help="Show local identity hashes")
    url = sub.add_parser("url", help="Print the private web UI link (contains the access token)")
    url.add_argument("--port", type=int, default=0, help="Web UI port (default from settings)")

    return parser


def _node_config_from_settings(settings: AppSettings, args: argparse.Namespace) -> NodeConfig:
    name = args.name or settings.display_name
    tcp_port = args.tcp_port or settings.tcp_port or DEFAULT_TCP_PORT
    discovery_port = args.discovery_port or settings.discovery_port or DISCOVERY_PORT
    return NodeConfig(
        name=name,
        bind_host=args.bind,
        tcp_port=tcp_port,
        discovery_port=discovery_port,
        strict_ports=True,  # the ports in Settings, never others
        direct_internet=settings.direct_internet,
        lan_beacons=settings.lan_beacons,
        stun_servers=settings.stun_servers,
        tor_enabled=settings.tor_enabled,
        tor_path=settings.tor_path,
        enable_tcp=not args.no_tcp,
        enable_serial=args.serial or settings.enable_serial,
        serial_port=args.serial_port or settings.serial_port,  # "": Automatic
        serial_baud=settings.serial_baud,
        announce=False,  # (devices are only found by hand)
        lan_ip=settings.lan_ip,
        incoming_dir=str(settings.resolved_incoming_dir()),
        message_retention_hours=settings.message_retention_hours,
        auto_download_mb=settings.auto_download_mb,
        auto_download_radio_mb=settings.auto_download_radio_mb,
    )


async def run_web(args: argparse.Namespace) -> None:
    from airgap.core.backup import apply_pending_restore
    from airgap.utils.platform import data_dir

    restored = apply_pending_restore(data_dir())  # before anything is loaded
    if restored:
        log.info("Restored a backup of %s (%d contacts)", restored["name"], restored["contacts"])
    store = SettingsStore()
    settings = store.load()

    from airgap.utils.platform import is_android

    migrate_settings(settings, android=is_android())
    settings.version = __version__

    requested_web_port = args.port or settings.web_port or WEB_PORT
    if args.name:
        settings.display_name = args.name

    config = _node_config_from_settings(settings, args)

    node = AirgapNode(config, settings)

    shutdown = GracefulShutdown()
    _running_node["node"] = node
    _running_node["loop"] = asyncio.get_running_loop()
    web_holder: dict = {}
    port_holder = {"web": requested_web_port, "bound": requested_web_port}

    async def cleanup() -> None:
        if web_holder:
            log.info("Closing web UI on port %d", port_holder["bound"])
            await shutdown_web_server(
                node, web_holder["runner"], web_holder["site"]
            )
        await node.stop()

    shutdown.add_hook(cleanup)

    await node.start()
    runner, site, bound_port = await run_web_server(
        node,
        host="127.0.0.1",
        port=requested_web_port,
        # (The local page only: on Android a previous copy of the app can
        # still hold its port for a moment.)
        strict=not is_android(),
    )
    web_holder["runner"] = runner
    web_holder["site"] = site
    port_holder["bound"] = bound_port
    settings.web_port = requested_web_port
    store.save(settings)
    _android_web_port["port"] = bound_port
    global _android_server_ready
    _android_server_ready = True

    from airgap.web.auth import load_or_create_token

    log.info("Airgap v%s running", __version__)
    if getattr(args, "desktop", False):
        _desktop_ready(bound_port, shutdown)
    elif not is_android():
        # Printed (not logged) so it does not end up in shared log files.
        print(
            "\n  Open Airgap in your browser (keep this link private):\n"
            f"  https://127.0.0.1:{bound_port}/?token={load_or_create_token()}\n",
            flush=True,
        )
    if bound_port != requested_web_port:
        log.warning(
            "Configured web port %d was busy — bound %d instead. "
            "Stop other Airgap instances or enable strict ports.",
            requested_web_port,
            bound_port,
        )
    log.info("Press Ctrl+C to stop")

    await shutdown.wait()
    await shutdown.run_cleanup()


def _desktop_ready(port: int, shutdown: GracefulShutdown) -> None:
    """Started by the desktop app (desktop/main.js): tell it where the page is
    (one JSON line on stdout: port, access token, certificate fingerprint to
    pin), and stop cleanly when it closes our stdin (it quit, or crashed)."""
    import json
    import threading

    from airgap.utils.tls import localhost_cert_sha256
    from airgap.web.auth import load_or_create_token

    print("AIRGAP-DESKTOP " + json.dumps({
        "port": port, "token": load_or_create_token(), "cert_sha256": localhost_cert_sha256(),
        "version": __version__,
    }), flush=True)
    loop = asyncio.get_running_loop()

    def watch() -> None:
        try:
            while sys.stdin.readline():
                pass
        except (OSError, ValueError):
            pass
        log.info("Desktop app closed — stopping")
        loop.call_soon_threadsafe(shutdown.event.set)

    threading.Thread(target=watch, name="desktop-stdin", daemon=True).start()


def _version_tuple(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in str(version).split(".")[:3]:
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def migrate_settings(settings: AppSettings, *, android: bool) -> bool:
    """One-time fixes when upgrading from older versions. Returns True if changed."""
    changed = False
    old = _version_tuple(settings.version)
    # 0.2.x setup pinned the first interface (usually Wi-Fi), which goes stale
    # when the phone changes networks.
    if settings.setup_complete and old < (0, 3, 0) and android and settings.lan_ip:
        settings.lan_ip = ""
        changed = True
    # 0.15: nothing announces itself automatically.
    if old < (0, 15, 0) and settings.auto_announce:
        settings.auto_announce = False
        changed = True
    return changed


async def run_send(args: argparse.Namespace) -> None:
    settings = AppSettings()
    config = NodeConfig(
        name=args.name, enable_serial=False, announce=False, lan_beacons=False,
        tcp_port=0, discovery_port=0,
    )
    node = AirgapNode(config, settings)
    await node.start()
    try:
        backend = node.backend
        if not backend.trusted.is_trusted(args.recipient):
            print("Recipient is not a trusted contact (pair first)", file=sys.stderr)
            sys.exit(1)
        await backend.connect_to_peer(args.recipient, host=args.host, port=args.port)
        msg = await backend.send_message(args.recipient, args.text)
        if not msg:
            print("Failed to send", file=sys.stderr)
            sys.exit(1)
        for _ in range(100):
            if msg.status in ("delivered", "not_trusted"):
                break
            await asyncio.sleep(0.1)
        print(f"{msg.id}: {msg.status}")
        if msg.status != "delivered":
            sys.exit(2)
    finally:
        await node.stop()


async def run_identity() -> None:
    from airgap.core.identity import IdentityStore

    store = IdentityStore()
    for transport in ("tcp", "serial"):
        identity = store.load_or_create("airgap-node", transport)
        print(f"[{transport}] {identity.name}")
        print(f"  hash: {identity.hash_id}")
        print(f"  public_key: {identity.public_bytes().hex()[:32]}…")


def run_url(args: argparse.Namespace) -> None:
    from airgap.web.auth import load_or_create_token

    settings = SettingsStore().load()
    port = args.port or settings.web_port or WEB_PORT
    print(f"https://127.0.0.1:{port}/?token={load_or_create_token()}")


def get_android_web_token() -> str:
    """Access token the Android WebView uses for its first page load."""
    from airgap.web.auth import load_or_create_token

    return load_or_create_token()


def get_android_cert_sha256() -> str:
    """SHA-256 of the localhost certificate (DER) so the WebView can pin it."""
    from airgap.utils.tls import localhost_cert_sha256

    return localhost_cert_sha256()


def android_import_pairing_card(uri: str) -> str:
    """Import a contact card received over NFC (called from a Java thread).

    Returns JSON for the web UI: the paired contact, or ``{"error": ...}``.
    NFC requires physical proximity, so the card owner is trusted directly.
    """
    import json

    from airgap.core.messaging.pairing import PairingError

    node = _running_node.get("node")
    loop = _running_node.get("loop")
    if node is None or not isinstance(loop, asyncio.AbstractEventLoop):
        return json.dumps({"error": "Airgap is still starting"})
    assert isinstance(node, AirgapNode)
    future = asyncio.run_coroutine_threadsafe(
        node.backend.import_pairing_card(uri, in_person=True), loop  # a tap: verified too
    )
    try:
        peer = future.result(timeout=10)
    except PairingError as exc:
        return json.dumps({"error": str(exc)})
    except Exception as exc:  # noqa: BLE001 - surfaced to the UI
        log.warning("NFC pairing import failed: %s", exc)
        return json.dumps({"error": "pairing failed"})
    return json.dumps({"hash_id": peer.get("hash_id"), "name": peer.get("name")})


def android_decline_call() -> None:
    """Decline button on the ringing notification (called from a Java thread)."""
    node = _running_node.get("node")
    loop = _running_node.get("loop")
    if node is None or not isinstance(loop, asyncio.AbstractEventLoop):
        return
    assert isinstance(node, AirgapNode)
    future = asyncio.run_coroutine_threadsafe(node.decline_pending_call(), loop)
    try:
        future.result(timeout=10)
    except Exception as exc:  # noqa: BLE001 - best effort
        log.warning("Declining the call failed: %s", exc)


def android_transfer_file(transfer_id: str) -> str:
    """Locate a transfer's file so the Android app can copy it where the user picks.

    Returns JSON ``{"path", "filename", "mime"}`` or ``{"error": ...}``.
    """
    import json
    import mimetypes

    from airgap.core.protocol.messages import is_valid_transfer_id

    node = _running_node.get("node")
    if node is None:
        return json.dumps({"error": "Airgap is still starting"})
    assert isinstance(node, AirgapNode)
    if not is_valid_transfer_id(transfer_id):
        return json.dumps({"error": "invalid transfer"})
    path = node.backend.transfer_file_path(transfer_id)
    transfer = node.backend._transfers.get(transfer_id)
    if path is None or transfer is None:
        return json.dumps({"error": "file not ready"})
    name = transfer.filename or path.name
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return json.dumps({"path": str(path), "filename": name, "mime": mime})


def android_backup_file(filename: str) -> str:
    """Locate a backup made in Settings so the Android app can save it where
    the user picks. Returns JSON ``{"path", "filename", "mime"}`` or ``{"error"}``."""
    import json

    node = _running_node.get("node")
    if node is None:
        return json.dumps({"error": "Airgap is still starting"})
    assert isinstance(node, AirgapNode)
    folder = node.backend.trusted.path.parent / "backups"
    path = folder / filename
    from airgap.core.backup import valid_backup_name

    if not valid_backup_name(filename) or not path.is_file():
        return json.dumps({"error": "backup not found"})
    return json.dumps(
        {"path": str(path), "filename": filename, "mime": "application/octet-stream"}
    )


def android_update_file() -> str:
    """The update APK downloaded and verified in this run (signature and
    checksum), for the Android app to hand to the system installer. Returns
    JSON ``{"path"}`` or ``{"error"}``."""
    import json

    from airgap.core import updates

    path = updates.downloader.path
    if updates.downloader.state != "ready" or path is None or not path.is_file():
        return json.dumps({"error": "The update isn't downloaded"})
    return json.dumps({"path": str(path), "version": updates.downloader.version})


def get_android_web_port() -> int:
    """Return bound HTTPS port for Android WebView."""
    return _android_web_port["port"]


def is_android_server_ready() -> bool:
    """True once the HTTPS site is bound and still accepting connections."""
    global _android_server_ready
    if not _android_server_ready:
        return False
    port = _android_web_port["port"]
    if _android_port_open(port):
        return True
    _android_server_ready = False
    return False


def start_android_server() -> None:
    """Entry point for the Android Chaquopy runtime (blocks while the node runs).

    The Kotlin side guarantees a single server thread per process; this guard
    only protects against an accidental second call while one is running.
    """
    import os
    import sys

    global _android_server_ready, _android_server_started
    if _android_server_started:
        return
    _android_server_started = True
    _android_server_ready = False

    os.environ["AIRGAP_ANDROID"] = "1"
    sys.argv = ["airgap", "web", "--log-level", "INFO"]
    try:
        main()
    except Exception:
        import logging

        logging.exception("Android server failed")
        raise
    finally:
        _android_server_started = False
        _android_server_ready = False


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    setup_logging(
        getattr(args, "log_level", "INFO"),
        debug=bool(getattr(args, "debug", False)),
    )

    if args.command == "web":
        asyncio.run(run_web(args))
    elif args.command == "send":
        asyncio.run(run_send(args))
    elif args.command == "identity":
        asyncio.run(run_identity())
    elif args.command == "url":
        run_url(args)


if __name__ == "__main__":
    main()
