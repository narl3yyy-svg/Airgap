"""The notes shown when tapping the version are those of this version."""

from __future__ import annotations

import re

import airgap.web.server  # noqa: F401  (the app's import order: routes import web)
from airgap import __version__
from airgap.routes.api import RELEASE_NOTES_PATH


def test_release_notes_start_with_this_version() -> None:
    text = RELEASE_NOTES_PATH.read_text(encoding="utf-8")
    first = re.search(r"^## v(\S+)", text, re.MULTILINE)
    assert first is not None
    assert first.group(1) == __version__


def test_release_signature_tooling_round_trip(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """scripts/release_sign.py: keygen, sign, verify; tampering is caught, and
    the key in airgap-release.pub is the one the install scripts check."""
    import importlib.util
    import os
    from pathlib import Path

    import pytest

    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("release_sign", root / "scripts/release_sign.py")
    rs = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(rs)  # type: ignore[union-attr]
    key, pub = rs.keygen(tmp_path / "keys")
    sums = tmp_path / "SHA256SUMS"
    sums.write_text("00  Airgap-1.0.0-linux-amd64.deb\n")
    rs.sign(sums, key.read_text())
    assert "file:SHA256SUMS" in rs.verify(sums, pub.read_text())
    sums.write_text("11  Airgap-1.0.0-linux-amd64.deb\n")
    with pytest.raises(Exception):  # noqa: B017 - InvalidSignature
        rs.verify(sums, pub.read_text())
    assert oct(os.stat(key).st_mode & 0o777) == "0o600"
    release_key = (root / "airgap-release.pub").read_text().splitlines()[1]
    for script in ("install.sh", "install-mac.sh"):
        assert f'RELEASE_KEY="{release_key}"' in (root / script).read_text(), script
