"""Check for updates, and the Android update download: only a release signed
with the Airgap release key, whose APK matches the signed checksum."""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from airgap.core import updates

ROOT = Path(__file__).resolve().parent.parent


def _release_sign() -> Any:
    spec = importlib.util.spec_from_file_location("release_sign", ROOT / "scripts/release_sign.py")
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def test_versions_compare() -> None:
    assert updates.is_newer("v0.18.10", "0.18.9")
    assert updates.is_newer("v0.19", "0.18.9")
    assert updates.is_newer("v1.0.0", "0.18.9")
    assert not updates.is_newer("v0.18.9", "0.18.9")
    assert not updates.is_newer("v0.18.8", "0.18.9")
    assert not updates.is_newer("nightly", "0.18.9")
    assert not updates.is_newer("v0.18.9-rc1", "0.18.8")  # (only plain versions)


def test_the_built_in_key_is_the_release_key() -> None:
    pub = (ROOT / "airgap-release.pub").read_text().split()
    assert updates.RELEASE_PUBLIC_KEY in pub


def test_release_summary() -> None:
    release = {
        "tag_name": "v9.9.9", "html_url": "https://example/rel", "body": "notes",
        "assets": [
            {"name": "Airgap-9.9.9.apk", "browser_download_url": "https://x/a.apk", "size": 123},
            {"name": "SHA256SUMS", "browser_download_url": "https://x/s"},
            {"name": "SHA256SUMS.minisig", "browser_download_url": "https://x/s.minisig"},
        ],
    }
    info = updates.summarize_release(release, current="0.18.9")
    assert info["newer"] and info["latest"] == "9.9.9"
    assert info["apk"] == {"name": "Airgap-9.9.9.apk", "url": "https://x/a.apk", "size": 123}
    assert info["sums_sig"] == "https://x/s.minisig"
    assert not updates.summarize_release({"tag_name": "v0.1"}, current="0.18.9")["newer"]


@pytest.fixture
def release_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    rs = _release_sign()
    key, pub = rs.keygen(tmp_path / "keys")
    monkeypatch.setattr(updates, "RELEASE_PUBLIC_KEY", pub.read_text().split()[-1])
    return rs, key.read_text()


def test_signature_check(tmp_path: Path, release_key: Any) -> None:
    rs, secret = release_key
    sums = tmp_path / "SHA256SUMS"
    sums.write_text(f"{'a' * 64}  Airgap-9.9.9.apk\n")
    sig = rs.sign(sums, secret).read_text()
    trusted = updates.verify_minisig(sums.read_bytes(), sig, updates.RELEASE_PUBLIC_KEY)
    assert "file:SHA256SUMS" in trusted
    with pytest.raises(ValueError):
        updates.verify_minisig(sums.read_bytes() + b"x", sig, updates.RELEASE_PUBLIC_KEY)
    # The real release key doesn't accept a signature from another key.
    with pytest.raises(ValueError):
        updates.verify_minisig(sums.read_bytes(), sig)
    assert updates.expected_sha256(sums.read_text(), "Airgap-9.9.9.apk") == "a" * 64
    assert updates.expected_sha256(sums.read_text(), "Other.apk") is None


async def _serve(tmp_path: Path, files: dict[str, bytes]) -> tuple[web.AppRunner, str]:
    app = web.Application()

    async def handler(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        if name not in files:
            raise web.HTTPNotFound()
        return web.Response(body=files[name])

    app.router.add_get("/{name}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, f"http://127.0.0.1:{port}"


async def _download(tmp_path: Path, files: dict[str, bytes]) -> updates.UpdateDownload:
    runner, base = await _serve(tmp_path, files)
    try:
        info = {
            "latest": "9.9.9", "newer": True,
            "apk": {"name": "Airgap-9.9.9.apk", "url": f"{base}/Airgap-9.9.9.apk", "size": 0},
            "sums": f"{base}/SHA256SUMS", "sums_sig": f"{base}/SHA256SUMS.minisig",
        }
        dl = updates.UpdateDownload()
        dl.start(info, tmp_path / "updates")
        assert dl._task is not None
        await dl._task
        return dl
    finally:
        await runner.cleanup()


def _signed_release(tmp_path: Path, release_key: Any, apk: bytes) -> dict[str, bytes]:
    rs, secret = release_key
    sums = tmp_path / "SHA256SUMS"
    sums.write_text(f"{hashlib.sha256(apk).hexdigest()}  Airgap-9.9.9.apk\n")
    sig = rs.sign(sums, secret)
    return {
        "SHA256SUMS": sums.read_bytes(), "SHA256SUMS.minisig": sig.read_bytes(),
        "Airgap-9.9.9.apk": apk,
    }


async def test_a_signed_update_downloads(tmp_path: Path, release_key: Any) -> None:
    apk = b"PK\x03\x04 pretend apk" * 1000
    dl = await _download(tmp_path, _signed_release(tmp_path, release_key, apk))
    assert dl.state == "ready", dl.error
    assert dl.path is not None and dl.path.read_bytes() == apk
    assert dl.done == len(apk)


async def test_a_changed_apk_is_refused(tmp_path: Path, release_key: Any) -> None:
    files = _signed_release(tmp_path, release_key, b"the real apk")
    files["Airgap-9.9.9.apk"] = b"something else"
    dl = await _download(tmp_path, files)
    assert dl.state == "failed" and "checksum" in dl.error
    assert not list((tmp_path / "updates").glob("*.apk"))


async def test_a_forged_signature_is_refused(tmp_path: Path, release_key: Any) -> None:
    files = _signed_release(tmp_path, release_key, b"apk")
    rs = _release_sign()
    other_key, _ = rs.keygen(tmp_path / "other")  # someone else's key
    sums = tmp_path / "forged" / "SHA256SUMS"
    sums.parent.mkdir()
    sums.write_bytes(files["SHA256SUMS"])
    files["SHA256SUMS.minisig"] = rs.sign(sums, other_key.read_text()).read_bytes()
    dl = await _download(tmp_path, files)
    assert dl.state == "failed" and "different key" in dl.error
    assert not list((tmp_path / "updates").glob("*.apk"))


# ── The desktop app's updates ──


def test_the_desktop_app_has_the_release_key_too() -> None:
    js = (ROOT / "desktop" / "updater.js").read_text(encoding="utf-8")
    assert f'RELEASE_PUBLIC_KEY = "{updates.RELEASE_PUBLIC_KEY}"' in js


def test_each_app_installs_its_own_file() -> None:
    release = {
        "tag_name": "v9.9.9",
        "assets": [
            {"name": n, "browser_download_url": f"https://x/{n}", "size": 5}
            for n in ("Airgap-9.9.9.apk", "Airgap-9.9.9-linux-amd64.deb",
                      "Airgap-9.9.9-windows-x64-setup.exe", "Airgap-9.9.9-macos-arm64.dmg",
                      "SHA256SUMS", "SHA256SUMS.minisig")
        ],
    }
    for kind, name in (("deb", "Airgap-9.9.9-linux-amd64.deb"),
                       ("nsis", "Airgap-9.9.9-windows-x64-setup.exe"),
                       ("dmg", "Airgap-9.9.9-macos-arm64.dmg"), ("apk", "Airgap-9.9.9.apk")):
        info = updates.summarize_release(release, current="0.1", kind=kind)
        assert info["kind"] == kind and info["asset"]["name"] == name
    plain = updates.summarize_release(release, current="0.1", kind="")
    assert plain["kind"] == "" and plain["asset"] is None


def test_install_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIRGAP_DESKTOP", raising=False)
    monkeypatch.setenv("AIRGAP_DESKTOP_INSTALL", "deb")
    assert updates.install_kind() == ""  # (run from source)
    monkeypatch.setenv("AIRGAP_DESKTOP", "1")
    assert updates.install_kind() == "deb"
    monkeypatch.setenv("AIRGAP_DESKTOP_INSTALL", "rm -rf")
    assert updates.install_kind() == ""


async def test_a_desktop_installer_downloads_with_its_signature(
    tmp_path: Path, release_key: Any
) -> None:
    rs, secret = release_key
    deb = b"!<arch>\n pretend deb" * 500
    sums = tmp_path / "SHA256SUMS"
    sums.write_text(f"{hashlib.sha256(deb).hexdigest()}  Airgap-9.9.9-linux-amd64.deb\n")
    files = {
        "SHA256SUMS": sums.read_bytes(),
        "SHA256SUMS.minisig": rs.sign(sums, secret).read_bytes(),
        "Airgap-9.9.9-linux-amd64.deb": deb,
    }
    runner, base = await _serve(tmp_path, files)
    try:
        info = {"latest": "9.9.9", "newer": True, "kind": "deb",
                "asset": {"name": "Airgap-9.9.9-linux-amd64.deb",
                          "url": f"{base}/Airgap-9.9.9-linux-amd64.deb", "size": 0},
                "sums": f"{base}/SHA256SUMS", "sums_sig": f"{base}/SHA256SUMS.minisig"}
        dl = updates.UpdateDownload()
        folder = tmp_path / "updates"
        dl.start(info, folder)
        assert dl._task is not None
        await dl._task
    finally:
        await runner.cleanup()
    assert dl.state == "ready", dl.error
    # (Left for the desktop app, which checks them again before installing.)
    assert (folder / "Airgap-9.9.9-linux-amd64.deb").read_bytes() == deb
    assert (folder / "SHA256SUMS").read_bytes() == files["SHA256SUMS"]
    assert (folder / "SHA256SUMS.minisig").read_bytes() == files["SHA256SUMS.minisig"]


async def test_a_refused_download_leaves_nothing(tmp_path: Path, release_key: Any) -> None:
    files = _signed_release(tmp_path, release_key, b"the real apk")
    files["Airgap-9.9.9.apk"] = b"something else"
    await _download(tmp_path, files)
    assert not list((tmp_path / "updates").iterdir())


def test_the_desktop_updater_checks() -> None:
    """desktop/tests/updater.test.js (Node): BLAKE2b, the release signature,
    forged and changed installers refused."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js isn't installed")
    out = subprocess.run([node, "tests/updater.test.js"], cwd=ROOT / "desktop",
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "UPDATER TESTS PASSED" in out.stdout
