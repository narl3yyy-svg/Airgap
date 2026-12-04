"""Check for a newer Airgap release, and (the apps) download it safely.

When you tap Check for updates, and (unless you turn it off in Settings →
General) now and then in the background, Airgap looks up the latest release
of narl3yyy-svg/Airgap and compares its version with this one.

An update (the Android app's APK, the desktop app's installer) is installed
only if:
- ``SHA256SUMS`` carries a good signature from the Airgap release key (its
  public key is built into the app, below; the same key the install scripts
  check), and
- the downloaded file's SHA-256 is the one ``SHA256SUMS`` lists.
Android then checks the APK is signed with the same key as the installed
app; the desktop app checks the signature and checksum again itself
(desktop/updater.js) before it runs the installer.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
from pathlib import Path
from typing import Any

from airgap import __version__
from airgap.utils.logging import get_logger

log = get_logger(__name__)

REPO = "narl3yyy-svg/Airgap"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
# The release signing key (airgap-release.pub; tests check they match).
RELEASE_PUBLIC_KEY = "RWRnIgh2JKQOFPo0s37jrj3bhEPf4QPBlXe4RlW+MW7ASFuO2VtI3ZTb"
MAX_BYTES = 400 * 1024 * 1024
_UA = "Airgap-update-check"

# What each app installs from: the release file's name for version v.
ASSET_NAMES = {
    "apk": "Airgap-{v}.apk",
    "deb": "Airgap-{v}-linux-amd64.deb",
    "nsis": "Airgap-{v}-windows-x64-setup.exe",
    "dmg": "Airgap-{v}-macos-arm64.dmg",
}
_ASSET_RE = re.compile(
    r"Airgap-\d+(?:\.\d+){1,3}(?:\.apk|-linux-amd64\.deb|-windows-x64-setup\.exe|-macos-arm64\.dmg)"
)


def install_kind() -> str:
    """How this copy of Airgap updates itself: "apk" (the Android app), the
    desktop app's installer ("deb", "nsis", "dmg", as the desktop app says),
    or "" (run from source: you update it yourself)."""
    import os

    from airgap.utils.platform import is_android

    if is_android():
        return "apk"
    if os.environ.get("AIRGAP_DESKTOP") == "1":
        kind = os.environ.get("AIRGAP_DESKTOP_INSTALL", "")
        return kind if kind in ("deb", "nsis", "dmg") else ""
    return ""


def parse_version(text: str) -> tuple[int, ...] | None:
    """'v0.18.10' → (0, 18, 10); None if it isn't a plain version."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})", (text or "").strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def is_newer(latest: str, current: str = __version__) -> bool:
    a, b = parse_version(latest), parse_version(current)
    if a is None or b is None:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def _asset(assets: dict[str, Any], name: str) -> dict[str, Any] | None:
    a = assets.get(name)
    if not a or not a.get("browser_download_url"):
        return None
    return {"name": name, "url": str(a["browser_download_url"]), "size": int(a.get("size") or 0)}


def summarize_release(
    release: dict[str, Any], current: str = __version__, kind: str = ""
) -> dict[str, Any]:
    """What the app shows, from GitHub's release JSON. ``asset``: the file
    this copy of Airgap would install (``kind``, see install_kind)."""
    tag = str(release.get("tag_name") or "")
    assets = {str(a.get("name")): a for a in release.get("assets") or [] if a.get("name")}
    version = tag.lstrip("v")
    apk = assets.get(f"Airgap-{version}.apk")
    pattern = ASSET_NAMES.get(kind)
    return {
        "kind": kind if pattern else "",
        "asset": _asset(assets, pattern.format(v=version)) if pattern else None,
        "current": current,
        "latest": version,
        "newer": is_newer(tag, current),
        "page": str(release.get("html_url") or RELEASES_PAGE),
        "notes": str(release.get("body") or "")[:8000],
        "apk": (
            {"name": apk["name"], "url": apk["browser_download_url"],
             "size": int(apk.get("size") or 0)}
            if apk else None
        ),
        "sums": assets.get("SHA256SUMS", {}).get("browser_download_url"),
        "sums_sig": assets.get("SHA256SUMS.minisig", {}).get("browser_download_url"),
    }


async def check() -> dict[str, Any]:
    """The latest release, compared with this version. Raises on network errors."""
    kind = install_kind()
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=20)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": _UA}
    async with (
        aiohttp.ClientSession(timeout=timeout, headers=headers) as session,
        session.get(LATEST_URL) as resp,
    ):
        if resp.status != 200:
            raise RuntimeError(f"the release server answered {resp.status}")
        release = await resp.json(content_type=None)
    if not isinstance(release, dict):
        raise RuntimeError("unexpected answer")
    return summarize_release(release, kind=kind)


# ── Signature check (minisign, as scripts/release_sign.py writes it) ──


def verify_minisig(data: bytes, minisig: str, public_key_b64: str = RELEASE_PUBLIC_KEY) -> str:
    """Raise ValueError unless ``minisig`` is a good signature of ``data`` by
    the release key. Returns the trusted comment."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    pub = base64.b64decode(public_key_b64)
    if len(pub) != 42 or pub[:2] != b"Ed":
        raise ValueError("bad release public key")
    key_id, public = pub[2:10], Ed25519PublicKey.from_public_bytes(pub[10:])
    lines = [ln for ln in minisig.splitlines() if ln.strip()]
    if len(lines) < 4 or not lines[2].startswith("trusted comment: "):
        raise ValueError("not a minisign signature")
    blob = base64.b64decode(lines[1])
    kind, sig_key_id, signature = blob[:2], blob[2:10], blob[10:]
    if sig_key_id != key_id:
        raise ValueError("signed with a different key")
    if kind == b"ED":
        message = hashlib.blake2b(data, digest_size=64).digest()
    elif kind == b"Ed":
        message = data
    else:
        raise ValueError("unknown signature kind")
    trusted = lines[2][len("trusted comment: "):]
    try:
        public.verify(signature, message)
        public.verify(base64.b64decode(lines[3]), signature + trusted.encode())
    except InvalidSignature as e:
        raise ValueError("bad signature") from e
    return trusted


def expected_sha256(sums: str, filename: str) -> str | None:
    for line in sums.splitlines():
        parts = line.split()
        if (len(parts) == 2 and parts[1].lstrip("*") == filename
                and re.fullmatch(r"[0-9a-f]{64}", parts[0])):
            return parts[0]
    return None


# ── Downloading the update (the Android app, the desktop app) ──


class UpdateDownload:
    """One download at a time; the page polls ``status()``."""

    def __init__(self) -> None:
        self.state = "idle"  # idle | downloading | ready | failed
        self.error = ""
        self.done = 0
        self.total = 0
        self.version = ""
        self.path: Path | None = None
        self._task: asyncio.Task[None] | None = None

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "error": self.error, "done": self.done,
                "total": self.total, "version": self.version}

    def start(self, info: dict[str, Any], folder: Path) -> None:
        if self.state == "downloading":
            return
        self.state, self.error, self.done, self.path = "downloading", "", 0, None
        self.version = str(info.get("latest") or "")
        self.total = int(_update_asset(info).get("size") or 0)
        self._task = asyncio.ensure_future(self._run(info, folder))

    async def _run(self, info: dict[str, Any], folder: Path) -> None:
        try:
            self.path = await self._download(info, folder)
            self.state = "ready"
        except Exception as e:  # noqa: BLE001 - shown to the user
            log.warning("Update download failed: %s", e)
            self.state, self.error = "failed", str(e) or e.__class__.__name__

    async def _download(self, info: dict[str, Any], folder: Path) -> Path:
        import aiohttp

        asset = _update_asset(info)
        name = str(asset.get("name") or "")
        if not _ASSET_RE.fullmatch(name):
            raise ValueError("This release has nothing to install on this device")
        if not info.get("sums") or not info.get("sums_sig"):
            raise ValueError("This release isn't signed")
        folder.mkdir(parents=True, exist_ok=True)
        for old in [*folder.glob("Airgap-*"), *folder.glob("SHA256SUMS*")]:
            old.unlink(missing_ok=True)  # (an older download: one at a time)
        timeout = aiohttp.ClientTimeout(total=None, sock_read=60, sock_connect=20)
        async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": _UA}) as session:
            sums = await _fetch_text(session, str(info["sums"]))
            sig = await _fetch_text(session, str(info["sums_sig"]))
            verify_minisig(sums.encode(), sig, RELEASE_PUBLIC_KEY)  # (before downloading 150 MB)
            want = expected_sha256(sums, name)
            if not want:
                raise ValueError("The signed checksums don't list the app")
            part = folder / (name + ".part")
            digest = hashlib.sha256()
            try:
                async with session.get(str(asset["url"])) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"Download failed ({resp.status})")
                    self.total = int(resp.headers.get("Content-Length") or self.total or 0)
                    if self.total > MAX_BYTES:
                        raise ValueError("Download too large")
                    with part.open("wb") as f:
                        async for chunk in resp.content.iter_chunked(256 * 1024):
                            self.done += len(chunk)
                            if self.done > MAX_BYTES:
                                raise ValueError("Download too large")
                            digest.update(chunk)
                            f.write(chunk)
                if digest.hexdigest() != want:
                    raise ValueError("The download doesn't match the signed checksum")
            except BaseException:
                part.unlink(missing_ok=True)  # (no half or wrong file left behind)
                raise
            final = folder / name
            part.replace(final)
            # (The desktop app checks the signature and checksum again itself,
            # from these, before it runs the installer.)
            (folder / "SHA256SUMS").write_text(sums, encoding="utf-8")
            (folder / "SHA256SUMS.minisig").write_text(sig, encoding="utf-8")
            return final


def _update_asset(info: dict[str, Any]) -> dict[str, Any]:
    return dict(info.get("asset") or info.get("apk") or {})


async def _fetch_text(session: Any, url: str) -> str:
    async with session.get(url) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Download failed ({resp.status})")
        data = await resp.content.read(1024 * 1024)
        return str(data.decode("utf-8"))


downloader = UpdateDownload()
last_check: dict[str, Any] = {}
