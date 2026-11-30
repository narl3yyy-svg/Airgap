"""Settings store tests."""

from __future__ import annotations

from pathlib import Path

from airgap import __version__
from airgap.core.settings import RETENTION_HOURS, AppSettings, SettingsStore


def test_settings_defaults(tmp_path: Path) -> None:
    store = SettingsStore(path=tmp_path / "settings.json")
    settings = store.load()
    assert settings.auto_announce is False  # (devices are found by hand only)
    assert settings.tor_enabled is True
    assert settings.version == __version__
    for removed in ("verified_only", "quiet_networks", "disappear_seconds"):
        assert not hasattr(settings, removed)  # (0.18: always on / always quiet / gone)
    assert settings.tcp_port == 7825
    assert settings.discovery_port == 7826
    for removed in ("strict_ports", "router_port_mapping", "udp_forwarded", "wan_expose_port"):
        assert not hasattr(settings, removed)  # (0.17.1: always exact ports, no forwarding)
    assert settings.serial_baud == 57600
    assert settings.message_retention_preset == "1m"
    assert settings.message_retention_hours == 720
    assert (settings.auto_download_mb, settings.auto_download_radio_mb) == (1024, 1)


def test_choices_from_older_versions_snap_to_the_new_ones(tmp_path: Path) -> None:
    import json

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "message_retention_preset": "1w", "auto_download_mb": 2048,
        "auto_download_radio_mb": 2, "verified_only": False, "quiet_networks": "10.0.0.0/8",
        "disappear_seconds": 3600, "version": "0.17.11",
    }))
    settings = SettingsStore(path=path).load()
    assert settings.message_retention_preset == "1m"
    assert (settings.auto_download_mb, settings.auto_download_radio_mb) == (1024, 1)
    assert settings.version == __version__
    for keep in ({"auto_download_mb": 5120}, {"auto_download_mb": 0},
                 {"auto_download_radio_mb": 1024}, {"message_retention_preset": "restart"}):
        loaded = AppSettings.from_dict(keep)
        for key, value in keep.items():
            assert getattr(loaded, key) == value


def test_retention_presets() -> None:
    s = AppSettings(message_retention_preset="1d")
    s.apply_retention_preset()
    assert s.message_retention_hours == RETENTION_HOURS["1d"]


def test_settings_persist(tmp_path: Path) -> None:
    store = SettingsStore(path=tmp_path / "settings.json")
    settings = store.load()
    settings.display_name = "bob"
    settings.auto_announce = True
    settings.message_retention_preset = "1d"
    store.save(settings)
    loaded = store.load()
    assert loaded.display_name == "bob"
    assert loaded.auto_announce is True
    assert loaded.message_retention_hours == 24


def test_old_relay_and_hub_keys_are_ignored(tmp_path: Path) -> None:
    """Relays are gone (0.13): settings files from older versions still load."""
    import json

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "hub_enabled": True, "hub_host": "old.example.com", "relay_enabled": True,
        "relay_code": "airgap-relay://relay.example.com:443#x.y", "call_stun_server": "turn:x:1",
    }))
    settings = SettingsStore(path=path).load()
    for key in ("hub_host", "relay_code", "relay_enabled", "call_stun_server"):
        assert not hasattr(settings, key)


def test_handshake_protocol_persist(tmp_path: Path) -> None:
    store = SettingsStore(path=tmp_path / "settings.json")
    settings = store.load()
    settings.handshake_protocol = "noise_xx"
    store.save(settings)
    loaded = store.load()
    assert loaded.handshake_protocol == "noise_xx"


def test_removed_network_options_in_old_files_are_ignored(tmp_path: Path) -> None:
    import json

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "strict_ports": False, "router_port_mapping": True, "udp_forwarded": True,
        "wan_expose_port": True, "tcp_port": 7825,
    }))
    settings = SettingsStore(path=path).load()
    assert settings.tcp_port == 7825 and not hasattr(settings, "router_port_mapping")


def test_upgrade_migration_unpins_ip_and_turns_off_announce() -> None:
    from airgap.app import migrate_settings
    from airgap.core.settings import AppSettings

    def make(version: str, ip: str) -> AppSettings:
        return AppSettings(setup_complete=True, version=version, lan_ip=ip, auto_announce=False)

    old = make("0.2.0", "192.168.1.20")
    assert migrate_settings(old, android=True)
    assert old.lan_ip == "" and old.auto_announce is False

    upgrade = AppSettings(setup_complete=True, version="0.14.9", auto_announce=True)
    assert migrate_settings(upgrade, android=False)
    assert upgrade.auto_announce is False

    desktop = make("0.2.0", "192.168.1.20")
    assert not migrate_settings(desktop, android=False)
    assert desktop.lan_ip == "192.168.1.20"

    current = make("0.3.0", "10.0.100.3")
    assert not migrate_settings(current, android=True)
