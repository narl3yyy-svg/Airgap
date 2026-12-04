"""Persistent application settings (~/.airgap/settings.json)."""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from airgap import __version__
from airgap.core.messaging.constants import (
    DEFAULT_TCP_PORT,
    DISCOVERY_PORT,
    WEB_PORT,
)
from airgap.utils.files import ensure_dir
from airgap.utils.jsonstore import load_json, save_json
from airgap.utils.platform import data_dir, is_android

DEFAULT_INCOMING = "incoming"
DEFAULT_SHARED = "shared"

# "Download automatically up to" (MiB): 0 = ask for every file; the largest
# means any size (transfer.AUTO_DOWNLOAD_ANY).
ANY_SIZE_MB = 1024 * 1024
AUTO_DOWNLOAD_CHOICES = (0, 100, 1024, 5 * 1024, ANY_SIZE_MB)
AUTO_DOWNLOAD_RADIO_CHOICES = (0, 1, 1024, ANY_SIZE_MB)
DEFAULT_AUTO_DOWNLOAD_MB = 1024
DEFAULT_AUTO_DOWNLOAD_RADIO_MB = 1
# "Keep messages" (on this device). "1w" is from older versions.
RETENTION_HOURS: dict[str, int] = {
    "1d": 24,
    "1m": 720,
    "1y": 8760,
    "forever": 999_999,
    "restart": 0,
}
DEFAULT_RETENTION = "1m"


def android_downloads_root() -> Path | None:
    """Public Downloads directory when accessible on Android."""
    return _android_downloads_path()


def android_default_incoming_dir() -> str:
    """Default incoming folder path string (Android → Downloads/Airgap/Incoming)."""
    if is_android():
        downloads = _android_downloads_path()
        if downloads:
            return str(downloads / "Airgap" / "Incoming")
        return str(data_dir() / "transfers" / DEFAULT_INCOMING)
    return str(data_dir() / "transfers" / DEFAULT_INCOMING)


def android_default_shared_dir() -> str:
    """Default shared folder path string (Android → Downloads/Airgap/Shared)."""
    if is_android():
        downloads = _android_downloads_path()
        if downloads:
            return str(downloads / "Airgap" / "Shared")
        return str(data_dir() / DEFAULT_SHARED)
    return str(data_dir() / DEFAULT_SHARED)


def _android_downloads_path() -> Path | None:
    """Return public Downloads path when readable/writable on Android."""
    if not is_android():
        return None
    try:
        from android.os import Environment

        downloads = Path(
            Environment.getExternalStoragePublicDirectory(
                Environment.DIRECTORY_DOWNLOADS
            ).getAbsolutePath()
        )
        if not downloads.exists():
            downloads.mkdir(parents=True, exist_ok=True)
        probe = downloads / ".airgap_write_probe"
        probe.write_text("", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return downloads
    except Exception:
        return None


@dataclass
class AppSettings:
    setup_complete: bool = False
    display_name: str = "airgap-node"
    web_port: int = WEB_PORT
    tcp_port: int = DEFAULT_TCP_PORT
    discovery_port: int = DISCOVERY_PORT
    message_retention_hours: int = RETENTION_HOURS[DEFAULT_RETENTION]
    message_retention_preset: str = DEFAULT_RETENTION
    incoming_files_dir: str = ""
    shared_folder: str = ""
    # (No longer used: devices are only found by hand, with Announce or Find
    # by IP. Kept so older settings files still load.)
    auto_announce: bool = False
    enable_serial: bool = False
    serial_port: str = ""
    serial_baud: int = 57600
    lan_ip: str = ""
    bind_interface: str = ""
    timezone: str = ""
    show_clock: bool = True
    clock_source: str = "system"
    ntp_server: str = "pool.ntp.org"
    # Direct connections across networks (hole punching). Shares your public
    # address with your contacts (only them, inside the encrypted session).
    direct_internet: bool = True
    # Contacts on this Wi-Fi/LAN found at once, even at a new address: a
    # private beacon only contacts can read, while one isn't connected.
    lan_beacons: bool = True
    # STUN servers for direct UDP connections ("host:port, ..."; empty =
    # Google's and Cloudflare's public ones). They learn your IP address.
    stun_servers: str = ""
    # Reach contacts over Tor when there's no other path (onion service; no
    # server or port forwarding). Bundled on Android; needs Tor on a PC.
    tor_enabled: bool = True
    tor_path: str = ""
    # Re-encode photos before sending (smaller, and without location data).
    shrink_photos: bool = False
    # Look for a newer Airgap now and then (the apps offer to install it).
    auto_update_check: bool = True
    # Incoming files up to this size (MiB) download by themselves; larger ones
    # wait until you tap Download. One of AUTO_DOWNLOAD_CHOICES (0 = ask for
    # every file); the second, one of AUTO_DOWNLOAD_RADIO_CHOICES, applies
    # over the serial radio.
    auto_download_mb: int = DEFAULT_AUTO_DOWNLOAD_MB
    auto_download_radio_mb: int = DEFAULT_AUTO_DOWNLOAD_RADIO_MB
    handshake_protocol: str = "identity"
    version: str = __version__

    def resolved_incoming_dir(self) -> Path:
        if self.incoming_files_dir:
            return Path(self.incoming_files_dir).expanduser().resolve()

        if is_android():
            downloads = _android_downloads_path()
            if downloads:
                return downloads / "Airgap" / "Incoming"
            return data_dir() / "transfers" / DEFAULT_INCOMING

        return data_dir() / "transfers" / DEFAULT_INCOMING

    def resolved_shared_folder(self) -> Path:
        if self.shared_folder:
            return Path(self.shared_folder).expanduser().resolve()

        if is_android():
            downloads = _android_downloads_path()
            if downloads:
                return downloads / "Airgap" / "Shared"
            return data_dir() / DEFAULT_SHARED

        return data_dir() / DEFAULT_SHARED

    def apply_retention_preset(self) -> None:
        if self.message_retention_preset not in RETENTION_HOURS:
            self.message_retention_preset = DEFAULT_RETENTION
        self.message_retention_hours = RETENTION_HOURS[self.message_retention_preset]

    def normalize(self) -> None:
        """Snap choices to what this version offers (older settings files and
        whatever the page sends)."""
        self.apply_retention_preset()
        if self.auto_download_mb not in AUTO_DOWNLOAD_CHOICES:
            self.auto_download_mb = DEFAULT_AUTO_DOWNLOAD_MB
        if self.auto_download_radio_mb not in AUTO_DOWNLOAD_RADIO_CHOICES:
            self.auto_download_radio_mb = DEFAULT_AUTO_DOWNLOAD_RADIO_MB
        self.version = __version__

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppSettings:
        defaults = asdict(cls())
        # Only known keys, each with the type of its default (a settings file
        # from another version, or whatever the page sends): the rest keeps
        # its default.
        filtered = {
            k: v for k, v in data.items()
            if k in defaults and type(v) is type(defaults[k])
        }
        settings = cls(**filtered)
        settings.normalize()
        return settings


def apply_android_folder_defaults(settings: AppSettings) -> bool:
    """Set Downloads folder paths on first-run Android only."""
    if not is_android():
        return False
    changed = False
    if not str(settings.incoming_files_dir).strip():
        settings.incoming_files_dir = android_default_incoming_dir()
        changed = True
    if not str(settings.shared_folder).strip():
        settings.shared_folder = android_default_shared_dir()
        changed = True
    return changed


class SettingsStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (data_dir() / "settings.json")

    def load(self) -> AppSettings:
        if not self.path.exists():
            settings = AppSettings()
            if apply_android_folder_defaults(settings):
                self.save(settings)
            else:
                self._ensure_dirs(settings)
            return settings
        try:
            data = load_json(self.path)
            if not isinstance(data, dict):
                raise ValueError("settings unreadable")
            settings = AppSettings.from_dict(data)
            self._ensure_dirs(settings)
            return settings
        except (json.JSONDecodeError, TypeError, ValueError):
            settings = AppSettings()
            if apply_android_folder_defaults(settings):
                self.save(settings)
            else:
                self._ensure_dirs(settings)
            return settings

    def save(self, settings: AppSettings) -> None:
        settings.normalize()
        ensure_dir(self.path.parent)
        save_json(self.path, settings.to_dict())
        self._ensure_dirs(settings)

    def _ensure_dirs(self, settings: AppSettings) -> None:
        for path in (settings.resolved_incoming_dir(),):
            try:
                ensure_dir(path)
            except OSError:
                if is_android():
                    continue
                raise


def prune_messages_by_retention(
    messages: list[Any],
    retention_hours: int,
) -> list[Any]:
    """Drop messages older than retention window."""
    if retention_hours <= 0:
        return messages
    if retention_hours >= 999_999:
        return messages
    cutoff = time.time() - (retention_hours * 3600)
    return [m for m in messages if getattr(m, "timestamp", 0) >= cutoff]
