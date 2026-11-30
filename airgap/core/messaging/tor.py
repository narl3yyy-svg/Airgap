"""Reach trusted contacts anywhere over Tor — no server, no port forwarding.

Each device runs Tor and publishes a private *onion service* that forwards to
a loopback-only listener. Contacts dial each other's onion address through
Tor's SOCKS port. Tor gives a connection that needs nothing from the
network: it works behind any NAT, carrier NAT or firewall that lets Tor out,
and neither side learns the other's IP address.

Privacy and safety rules:

- The onion address is sent only to trusted contacts, inside the end-to-end
  encrypted session (RENDEZVOUS field ``"o"``), never in discovery or cards.
- Connections that arrive through the onion service (or were dialed over Tor)
  are only accepted from *trusted* identities; a stranger who learned the
  address can't even leave a contact request (see ``ConnectMixin``).
- The session inside is the normal signed Airgap handshake, so Tor is just a
  pipe: an onion address can't be used to impersonate a contact.
- Each contact gets its own Tor circuit (SOCKS isolation).
- Tor is only the doorbell: contacts on different networks find each other
  over it and set up a direct connection (UDP hole punching, punch.py).
  Messages, files and calls never go over Tor (see ``DOORBELL_REFUSED`` in
  backend.py); they wait for the direct connection.

Tor itself: on Android it's bundled (tor-android's TorService). On a PC the
app starts an installed ``tor`` (Tor Browser's or the Tor Expert Bundle's, or
``tor`` on PATH) with its own private data directory.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from airgap.utils.logging import get_logger

if TYPE_CHECKING:
    from airgap.core.messaging.backend import MessagingBackend
    from airgap.core.messaging.links import PeerLink

log = get_logger(__name__)

ONION_VIRTUAL_PORT = 7825
TOR_DIAL_TIMEOUT = 60.0
TOR_BOOTSTRAP_TIMEOUT = 180.0
_ONION_RE = re.compile(r"^[a-z2-7]{56}\.onion$")


def valid_onion(address: str) -> bool:
    """A well-formed v3 onion address (checks version byte and checksum)."""
    address = (address or "").strip().lower()
    if not _ONION_RE.fullmatch(address):
        return False
    try:
        raw = base64.b32decode(address[:56].upper())
    except (ValueError, TypeError):
        return False
    pubkey, checksum, version = raw[:32], raw[32:34], raw[34:35]
    if version != b"\x03":
        return False
    want = hashlib.sha3_256(b".onion checksum" + pubkey + version).digest()[:2]
    return checksum == want


def normalize_onion(text: str) -> str:
    """A Tor address as someone pasted it (with or without ".onion", a
    scheme, a port or a trailing slash) -> "<56 chars>.onion"; "" for empty.
    Raises ValueError when it isn't a valid v3 address."""
    address = (text or "").strip().lower()
    if not address:
        return ""
    for prefix in ("http://", "https://"):
        address = address.removeprefix(prefix)
    address = address.split("/", 1)[0].split(":", 1)[0]
    if not address.endswith(".onion"):
        address += ".onion"
    if not valid_onion(address):
        raise ValueError("not a valid Tor address (56 letters and digits, ending in .onion)")
    return address


class TorControlError(RuntimeError):
    pass


class TorControl:
    """Just enough of Tor's control protocol (control-spec.txt)."""

    def __init__(self) -> None:
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()

    async def connect(self, host: str, port: int) -> None:
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=10
        )

    async def connect_unix(self, path: str) -> None:
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_unix_connection(path), timeout=10
        )

    @property
    def connected(self) -> bool:
        return bool(self._writer and not self._writer.is_closing())

    async def close(self) -> None:
        if self._writer:
            self._writer.close()
            with contextlib.suppress(Exception):
                await self._writer.wait_closed()
        self._writer = None

    async def command(self, line: str) -> list[str]:
        """Send one command; return the reply lines (without status codes).
        Raises TorControlError on a non-250 reply."""
        if not self._reader or not self._writer:
            raise TorControlError("not connected")
        async with self._lock:
            self._writer.write(line.encode() + b"\r\n")
            await self._writer.drain()
            out: list[str] = []
            while True:
                raw = await asyncio.wait_for(self._reader.readline(), timeout=30)
                if not raw:
                    raise TorControlError("Tor closed the control connection")
                text = raw.decode("utf-8", "replace").rstrip("\r\n")
                code, sep, rest = text[:3], text[3:4], text[4:]
                if sep == "+":  # data reply, ends with a "." line
                    data = [rest]
                    while True:
                        more = (await self._reader.readline()).decode("utf-8", "replace")
                        more = more.rstrip("\r\n")
                        if more == ".":
                            break
                        data.append(more)
                    out.append("\n".join(data))
                    continue
                if not code.startswith("2"):
                    raise TorControlError(f"{code} {rest}")
                out.append(rest)
                if sep == " ":
                    return out

    async def authenticate(self, cookie_path: Path | None) -> None:
        if cookie_path and cookie_path.exists():
            cookie = cookie_path.read_bytes()
            await self.command(f"AUTHENTICATE {cookie.hex()}")
        else:
            await self.command("AUTHENTICATE")

    async def getinfo(self, key: str) -> str:
        lines = await self.command(f"GETINFO {key}")
        for line in lines:
            if line.startswith(key + "="):
                return line[len(key) + 1:].strip().strip('"')
        return ""


def _tor_in(folder: Path) -> Path | None:
    """tor / tor.exe in a folder, or where Tor Browser / the Expert Bundle keep it inside."""
    for rel in ("tor.exe", "tor", "tor/tor.exe", "tor/tor",
                "Browser/TorBrowser/Tor/tor.exe", "Contents/MacOS/Tor/tor"):
        c = folder / rel
        if c.is_file():
            return c
    return None


def _tor_start_advice(output: str, tor_dir: Path) -> str:
    """Plain words for the usual reasons Tor stops at start (from its output)."""
    low = output.lower()
    if "another tor process is running with the same data directory" in low:
        return ("another Tor is already using Airgap's Tor folder (" + str(tor_dir) + "): an "
                "older Airgap, or ./run.sh web, is probably still running. Quit it (or "
                "restart the computer), then restart Airgap")
    if ("not owned by this user" in low or "permission denied" in low
            or "operation not permitted" in low):
        return ("Airgap's Tor folder (" + str(tor_dir) + ") can't be used by your user (it "
                "may have been made with sudo). Fix it with: sudo chown -R \"$USER\" "
                + str(tor_dir.parent) + " — then restart Airgap")
    return ""


def _tor_log_tail(path: Path, lines: int = 12) -> str:
    """The last lines Tor (or the system, starting it) wrote, without the
    routine bootstrap chatter; "" if there's nothing."""
    try:
        text = path.read_bytes()[-8192:].decode("utf-8", "replace")
    except OSError:
        return ""
    keep = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(keep[-lines:])


def _tor_binary(configured: str = "") -> str | None:
    """Find a tor executable: the setting (the file, or a folder holding it),
    PATH, then where Tor Browser / the Tor Expert Bundle usually end up."""
    configured = configured.strip().strip('"').strip("'")
    if configured:
        path = Path(os.path.expandvars(configured)).expanduser()
        if path.is_file():
            return str(path)
        if path.is_dir() and (inside := _tor_in(path)):
            return str(inside)
    # The desktop app's own copy of Tor (desktop/main.js passes its path).
    bundled = os.environ.get("AIRGAP_TOR_BINARY", "").strip()
    if bundled and Path(bundled).is_file():
        return bundled
    found = shutil.which("tor")
    if found:
        return found
    home = Path.home()
    candidates: list[Path] = []
    if sys.platform == "win32":
        app_dir = Path(__file__).resolve().parents[3]
        env = os.environ.get
        places = [
            home / "Desktop", home / "OneDrive" / "Desktop", home / "Downloads",
            home / "OneDrive" / "Downloads", app_dir,
            Path(env("PROGRAMFILES", r"C:\Program Files")),
            Path(env("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
            Path(env("LOCALAPPDATA", str(home))), Path(env("APPDATA", str(home))),
        ]
        # (Only your own folders, the Airgap folder and Program Files: never
        # C:\ itself, C:\Tor or ProgramData, where any user on the PC could
        # put a tor.exe that Airgap would then run as you.)
        for base in places:
            candidates.append(base / "Tor Browser" / "Browser" / "TorBrowser" / "Tor" / "tor.exe")
            # The Tor Expert Bundle: a zip extracted to "tor-expert-bundle…\tor\tor.exe".
            try:
                for bundle in sorted(base.glob("tor-expert-bundle*"), reverse=True):
                    candidates += [bundle / "tor" / "tor.exe", bundle / "tor.exe"]
            except OSError:
                pass
        candidates += [app_dir / "tor" / "tor.exe", app_dir / "tor" / "tor" / "tor.exe"]
    else:
        # macOS and Linux: the bundle ./run.sh downloads (Airgap/tor-expert-bundle),
        # Homebrew (Apple silicon first), and Tor Browser in your own folders.
        app_dir = Path(__file__).resolve().parents[3]
        candidates += [app_dir / "tor-expert-bundle" / "tor" / "tor"]
        if sys.platform == "darwin":
            candidates += [
                Path("/opt/homebrew/bin/tor"), Path("/usr/local/bin/tor"),
                Path("/Applications/Tor Browser.app/Contents/MacOS/Tor/tor"),
                home / "Applications" / "Tor Browser.app" / "Contents" / "MacOS" / "Tor" / "tor",
            ]
        else:
            candidates += [Path("/usr/bin/tor"), Path("/usr/local/bin/tor"),
                           Path("/usr/sbin/tor")]
            for base in (home, home / "Downloads", home / "Desktop", home / ".local" / "share"):
                for name in ("tor-browser", "tor-browser_en-US"):
                    candidates.append(base / name / "Browser" / "TorBrowser" / "Tor" / "tor")
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


class TorMixin:
    """Tor onion transport for :class:`MessagingBackend`."""

    def _init_tor(self: MessagingBackend) -> None:
        self._tor_control: TorControl | None = None
        self._tor_proc: asyncio.subprocess.Process | None = None
        self._tor_socks_port = 0
        self._tor_onion = ""  # our address (without port)
        self._tor_state = "off"  # off | unavailable | starting | ready | error
        self._tor_detail = ""
        self._tor_progress = 0
        self._tor_failures = 0  # failed starts / losses in a row (Android: fresh Tor next)
        self._tor_task: asyncio.Task[None] | None = None

    # ── Settings / status ──

    def tor_enabled(self: MessagingBackend) -> bool:
        return (
            bool(getattr(self.config, "tor_enabled", False))
            and self.tcp_transport is not None
        )

    def tor_ready(self: MessagingBackend) -> bool:
        return self._tor_state == "ready" and bool(self._tor_socks_port)

    def tor_status(self: MessagingBackend) -> dict[str, Any]:
        return {
            "enabled": bool(getattr(self.config, "tor_enabled", False)),
            "state": self._tor_state,
            "progress": self._tor_progress,
            "detail": self._tor_detail,
            # Shown only to you; contacts get it inside the encrypted session.
            "onion": self._tor_onion,
        }

    def tor_problem(self: MessagingBackend, hash_id: str) -> str:
        """Why Tor can't carry this contact right now, in plain words ('' = it can)."""
        if not getattr(self.config, "tor_enabled", False):
            return "it's turned off on this device (Settings → Network)"
        if self._tor_state in ("starting", "off"):
            return f"still connecting to the Tor network on this device ({self._tor_progress}%)"
        if self._tor_state in ("unavailable", "error"):
            return f"not working on this device — {self._tor_detail or 'unknown error'}"
        if not self.peer_onion(hash_id):
            return ("this contact hasn't shared a Tor address yet — paste theirs in Edit contact "
                    "(they copy it from under their hash ID), or open this chat once while "
                    "you're both on the same network, with Tor on and connected on both devices")
        return ""

    def _tor_on_android(self: MessagingBackend) -> bool:
        from airgap.utils.platform import is_android

        return is_android()

    def _tor_dir(self: MessagingBackend) -> Path:
        path = self.trusted.path.parent / "tor"
        path.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700)
        return path

    # ── Lifecycle ──

    async def start_tor(self: MessagingBackend) -> None:
        if not self.tor_enabled():
            return
        if self._tor_task and not self._tor_task.done():
            return
        self._tor_task = asyncio.create_task(self._tor_run())

    async def stop_tor(self: MessagingBackend) -> None:
        task = self._tor_task
        self._tor_task = None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self._tor_shutdown()
        self._tor_state = "off"
        self._tor_detail = ""

    async def tor_settings_changed(self: MessagingBackend) -> None:
        if self.tor_enabled():
            await self.start_tor()
            return
        # Tell contacts our onion address is gone while the session (which may
        # itself run over Tor) still works, then stop Tor.
        if self._tor_state == "ready":
            self._tor_state = "stopping"
            await self.addresses_changed()
            await asyncio.sleep(1)
        await self.stop_tor()

    async def _tor_shutdown(self: MessagingBackend) -> None:
        if self._tor_control:
            await self._tor_control.close()  # removes our (non-detached) onion
            self._tor_control = None
        if self._tor_on_android() and not self.tor_enabled():
            await asyncio.to_thread(self._tor_stop_android)
        if self._tor_proc and self._tor_proc.returncode is None:
            self._tor_proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._tor_proc.wait(), timeout=5)
            if self._tor_proc.returncode is None:
                self._tor_proc.kill()
        self._tor_proc = None
        self._tor_socks_port = 0
        self._tor_onion = ""
        if self.tcp_transport:
            await self.tcp_transport.stop_onion_listener()

    async def _tor_run(self: MessagingBackend) -> None:
        """Start Tor, publish the onion service, keep watching; restart on loss."""
        backoff = 10.0
        while self.tor_enabled() and self._running:
            try:
                self._tor_state, self._tor_detail, self._tor_progress = "starting", "", 0
                await self._tor_start_once()
                backoff = 10.0
                self._tor_failures = 0
                # Watch: control connection alive = Tor alive.
                while self._tor_control and self._tor_control.connected:
                    await asyncio.sleep(5)
                    try:
                        await self._tor_control.command("GETINFO version")
                    except (TorControlError, OSError, TimeoutError):
                        break
                log.info("Tor connection lost — restarting it")
                self._tor_failures += 1
            except asyncio.CancelledError:
                raise
            except _TorUnavailable as exc:
                self._tor_state, self._tor_detail = "unavailable", str(exc)
                log.info("Tor not available: %s", exc)
                return
            except Exception as exc:  # noqa: BLE001 - keep trying
                self._tor_state, self._tor_detail = "error", str(exc)[:400]
                self._tor_failures += 1
                log.warning("Tor: %s", exc)
            await self._tor_shutdown()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 300.0)

    async def _tor_start_once(self: MessagingBackend) -> None:
        tor_dir = self._tor_dir()
        port_file = tor_dir / "control.port"
        cookie = tor_dir / "control_auth_cookie"
        with contextlib.suppress(OSError):
            port_file.unlink()
        control = TorControl()
        if self._tor_on_android():
            # Bundled TorService: talk to it over its control socket, which lives
            # in this app's private storage (no TCP control port at all —
            # TorService turns cookie auth off, so a TCP port would be open to
            # every app on the phone).
            if self._tor_failures:
                # Tor runs once per process: after a failure or a loss, end
                # the built-in Tor's process; this start is a fresh Tor.
                self._tor_detail = "restarting the built-in Tor"
                await asyncio.to_thread(self._tor_reset_android)
            self._tor_detail = "starting the built-in Tor"
            socket_path = await asyncio.to_thread(self._tor_start_android)
            for _ in range(300):
                if Path(socket_path).exists():
                    break
                await asyncio.sleep(0.2)
            else:
                why = await asyncio.to_thread(self._tor_android_problem)
                raise RuntimeError("the built-in Tor did not start" + (f": {why}" if why else ""))
            last: Exception | None = None
            for _ in range(25):  # the socket file appears just before Tor listens
                try:
                    await control.connect_unix(socket_path)
                    break
                except OSError as exc:
                    last = exc
                    await asyncio.sleep(0.2)
            else:
                raise RuntimeError(f"couldn't reach the built-in Tor: {last}")
            await control.command("AUTHENTICATE")
        else:
            await self._tor_start_process(tor_dir, port_file, cookie)
            # Wait for Tor to write its control port.
            for _ in range(300):
                if port_file.exists() and port_file.read_text().strip():
                    break
                if self._tor_proc and self._tor_proc.returncode is not None:
                    why = _tor_log_tail(tor_dir / "tor.log")
                    if why:
                        log.warning("Tor exited at start (code %s). Its last lines:\n%s",
                                    self._tor_proc.returncode, why)
                    final = _tor_start_advice(why, tor_dir) or (
                        why.splitlines()[-1][-200:] if why else "")
                    raise RuntimeError("tor exited at start" + (
                        f": {final}" if final else " — see the log"))
                await asyncio.sleep(0.2)
            else:
                raise RuntimeError("Tor did not start in time")
            text = port_file.read_text().strip().splitlines()[0]  # PORT=127.0.0.1:1234
            host, port = text.split("=", 1)[1].rsplit(":", 1)
            await control.connect(host, int(port))
            await control.authenticate(cookie)
        self._tor_control = control
        self._tor_detail = "connecting to the Tor network"
        # Bootstrap (connect to the Tor network).
        deadline = asyncio.get_running_loop().time() + TOR_BOOTSTRAP_TIMEOUT
        while True:
            phase = await control.getinfo("status/bootstrap-phase")
            m = re.search(r"PROGRESS=(\d+)", phase)
            self._tor_progress = int(m.group(1)) if m else 0
            # Tor's own words for the step it's on, and what goes wrong (e.g.
            # "Connecting to a relay" — "Connection refused": the network blocks Tor).
            summary = re.search(r'SUMMARY="([^"]*)"', phase)
            warning = re.search(r'WARNING="([^"]*)"', phase)
            step = summary.group(1) if summary else "connecting to the Tor network"
            self._tor_detail = step + (f" — {warning.group(1)}" if warning else "")
            if self._tor_progress >= 100:
                break
            if asyncio.get_running_loop().time() > deadline:
                why = ""
                if self._tor_on_android():
                    why = await asyncio.to_thread(self._tor_android_problem)
                raise RuntimeError(f"Tor couldn't connect to the network ({self._tor_progress}%)"
                                   + (f": {why}" if why else ""))
            await asyncio.sleep(1)
        socks = await control.getinfo("net/listeners/socks")
        m = re.search(r"127\.0\.0\.1:(\d+)", socks)
        if not m:
            raise RuntimeError("Tor has no SOCKS port")
        self._tor_socks_port = int(m.group(1))
        await self._tor_publish_onion()
        self._tor_state, self._tor_detail = "ready", ""
        log.info("Tor ready; onion service published")
        await self.addresses_changed()  # tell contacts (inside E2EE) where to find us
        self.connect_known_contacts()

    async def new_tor_address(self: MessagingBackend) -> str:
        """Replace our onion address with a fresh one. Contacts we have a
        session with learn it at once (inside the session); the old address
        stops answering a moment later."""
        if self._tor_state != "ready" or not self._tor_control:
            raise RuntimeError("Tor isn't connected")
        old = self._tor_onion
        with contextlib.suppress(OSError):
            (self._tor_dir() / "onion_key").unlink()
        await self._tor_publish_onion()
        log.info("New Tor address published")
        await self.addresses_changed()
        await asyncio.sleep(2)  # (sessions over the old address carry the news first)
        if old and self._tor_control:
            with contextlib.suppress(TorControlError, OSError, TimeoutError):
                await self._tor_control.command(f"DEL_ONION {old.removesuffix('.onion')}")
        return self._tor_onion

    async def _tor_publish_onion(self: MessagingBackend) -> None:
        assert self._tor_control and self.tcp_transport
        local_port = await self.tcp_transport.start_onion_listener()
        key_file = self._tor_dir() / "onion_key"
        key = ""
        with contextlib.suppress(OSError):
            key = key_file.read_text().strip()
        spec = key if key.startswith("ED25519-V3:") else "NEW:ED25519-V3"
        lines = await self._tor_control.command(
            f"ADD_ONION {spec} Port={ONION_VIRTUAL_PORT},127.0.0.1:{local_port}"
        )
        service_id = ""
        for line in lines:
            if line.startswith("ServiceID="):
                service_id = line.split("=", 1)[1]
            elif line.startswith("PrivateKey="):
                fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(line.split("=", 1)[1])
        if not service_id:
            raise RuntimeError("Tor did not create the onion service")
        self._tor_onion = f"{service_id}.onion"

    async def _tor_start_process(
        self: MessagingBackend, tor_dir: Path, port_file: Path, cookie: Path
    ) -> None:
        configured = str(getattr(self.config, "tor_path", "") or "").strip()
        binary = _tor_binary(configured)
        if not binary:
            if configured:
                raise _TorUnavailable(
                    f"No Tor program at the Tor path set in Settings → Network ({configured}). "
                    "Put the full path of tor.exe there (or the folder it is in)."
                )
            if sys.platform == "win32":
                raise _TorUnavailable(
                    "Tor wasn't found on this computer. Run `run.bat tor-setup` to download "
                    "it, or install Tor Browser, then restart Airgap — or put the path of "
                    "tor.exe (or its folder) in Settings → Network → Tor path."
                )
            how = "brew install tor" if sys.platform == "darwin" else "your package manager"
            raise _TorUnavailable(
                "Tor wasn't found on this computer. Run `./run.sh tor-setup` to download it "
                f"(or install it with {how}), then restart Airgap — or put the path of the "
                "tor program in Settings → Network → Tor path."
            )
        if configured and binary != configured.strip('"').strip("'"):
            log.info("Tor found at %s", binary)
        data = tor_dir / "data"
        data.mkdir(exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(data, 0o700)
        lines = [
            f"DataDirectory {data}",
            "SocksPort 127.0.0.1:auto",
            "ControlPort 127.0.0.1:auto",
            f"ControlPortWriteToFile {port_file}",
            "CookieAuthentication 1",
            f"CookieAuthFile {cookie}",
            f"__OwningControllerProcess {os.getpid()}",
            "ClientOnly 1",
            "AvoidDiskWrites 1",
            "Log notice stdout",
        ]
        extra = os.environ.get("AIRGAP_TOR_EXTRA_TORRC", "")
        if extra and Path(extra).is_file():  # tests: private Tor network
            lines += Path(extra).read_text().splitlines()
        torrc = tor_dir / "torrc"
        fd = os.open(torrc, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(lines) + "\n")
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            import subprocess

            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        elif sys.platform.startswith("linux") and any(Path(binary).parent.glob("libevent*")):
            # The Tor Expert Bundle and Tor Browser on Linux keep tor's own
            # libraries (libevent, OpenSSL) next to it, without a run path.
            env = dict(os.environ)
            env["LD_LIBRARY_PATH"] = os.pathsep.join(
                x for x in (str(Path(binary).parent), env.get("LD_LIBRARY_PATH", "")) if x)
            kwargs["env"] = env
        # Tor's own output (and the system's, e.g. a library that can't be
        # loaded) goes to tor.log: if it stops at start, the reason is there.
        out = open(tor_dir / "tor.log", "wb")  # noqa: SIM115 - the child keeps it
        try:
            self._tor_proc = await asyncio.create_subprocess_exec(
                binary, "-f", str(torrc), "--ignore-missing-torrc",
                stdout=out, stderr=asyncio.subprocess.STDOUT,
                **kwargs,
            )
        finally:
            out.close()  # (the child has its own copy)

    def _tor_start_android(self: MessagingBackend) -> str:
        """Bundled Tor (tor-android): write its torrc, start TorService (bound,
        in its own process), return the path of its private control socket."""
        try:
            from java import jclass

            ctx = jclass("com.chaquo.python.Python").getPlatform().getApplication()
            tor_service = jclass("org.torproject.jni.TorService")
        except Exception as exc:  # noqa: BLE001
            raise _TorUnavailable(f"built-in Tor not found ({exc})") from exc
        torrc = Path(str(tor_service.getTorrc(ctx).getAbsolutePath()))
        torrc.parent.mkdir(parents=True, exist_ok=True)
        # Tor's own log in a file this app can read: when Tor can't start or
        # connect, its reason is shown in Settings (see _tor_android_problem).
        log_file = torrc.parent / "tor.log"
        with contextlib.suppress(OSError):
            log_file.unlink()
        torrc.write_text(
            "SocksPort 127.0.0.1:auto\nClientOnly 1\n"
            f"Log notice file {log_file}\n"
        )
        base = Path(str(ctx.getDir("TorService", 0).getAbsolutePath()))
        problem = str(jclass("com.airgap.app.TorProcess").start(ctx) or "")
        if problem:
            raise RuntimeError(problem)
        return str(base / "data" / "ControlSocket")

    def _tor_android_problem(self: MessagingBackend) -> str:
        """The last warning or error in the built-in Tor's log ("" if none)."""
        with contextlib.suppress(Exception):
            from java import jclass

            ctx = jclass("com.chaquo.python.Python").getPlatform().getApplication()
            log_file = Path(str(ctx.getDir("TorService", 0).getAbsolutePath())) / "tor.log"
            lines = log_file.read_text(errors="replace").splitlines()[-200:]
            for line in reversed(lines):
                if "[warn]" in line or "[err]" in line:
                    return line.split("]", 1)[-1].strip()[:200]
        return ""

    def _tor_reset_android(self: MessagingBackend) -> None:
        """End the built-in Tor's process (it can't start twice in one) and
        drop its stale control socket."""
        with contextlib.suppress(Exception):
            from java import jclass

            ctx = jclass("com.chaquo.python.Python").getPlatform().getApplication()
            jclass("com.airgap.app.TorProcess").reset(ctx)
            base = Path(str(ctx.getDir("TorService", 0).getAbsolutePath()))
            time.sleep(1.0)  # (the process ends)
            with contextlib.suppress(OSError):
                (base / "data" / "ControlSocket").unlink()

    def _tor_stop_android(self: MessagingBackend) -> None:
        with contextlib.suppress(Exception):
            from java import jclass

            ctx = jclass("com.chaquo.python.Python").getPlatform().getApplication()
            jclass("com.airgap.app.TorProcess").reset(ctx)

    # ── Dialing ──

    def peer_onion(self: MessagingBackend, hash_id: str) -> str:
        peer = self.trusted.get(hash_id)
        onion = getattr(peer, "onion", "") if peer else ""
        return onion if onion and valid_onion(onion) else ""

    async def dial_onion(self: MessagingBackend, hash_id: str) -> str:
        """Open a Tor connection to a trusted contact's onion service."""
        onion = self.peer_onion(hash_id)
        if not onion or not self.tor_ready() or not self.tcp_transport:
            raise ConnectionError("no Tor path to this contact")
        isolation = hashlib.sha256(b"airgap-tor-iso" + hash_id.encode()).hexdigest()[:16]
        return await self.tcp_transport.connect_socks(
            self._tor_socks_port, onion, ONION_VIRTUAL_PORT,
            timeout=TOR_DIAL_TIMEOUT, isolation=isolation,
        )

    # ── Lanes: parallel Tor circuits for file data ──

    def _link_on_tor(self: MessagingBackend, link: PeerLink) -> bool:
        return (
            link.transport == "tcp"
            and self.tcp_transport is not None
            and self.tcp_transport.is_tor(link.transport_peer_id)
        )

    def store_peer_onion(self: MessagingBackend, hash_id: str, data: dict[str, Any]) -> None:
        if "o" not in data:
            return
        onion = str(data.get("o", ""))[:70].lower()
        if onion and not valid_onion(onion):
            return
        peer = self.trusted.get(hash_id)
        if peer and getattr(peer, "onion", "") != onion:
            self.trusted.update(hash_id, onion=onion)


class _TorUnavailable(RuntimeError):
    pass
