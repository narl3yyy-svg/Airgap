"""Notice when a newer Airgap was installed while this one keeps running.

The desktop app stays in the tray, so installing an update (a .deb, the
Windows installer) replaces the files on disk while the old program keeps
running from memory. The page, served from disk, would then be the new one
on top of the old engine. We read the version from the installed files and
tell the app, which offers to restart."""

from __future__ import annotations

import re
from pathlib import Path

import airgap

_VERSION_RE = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)
_cache: tuple[float, str] = (0.0, "")


def installed_version() -> str:
    """The version of the Airgap files on disk now ('' if unknown)."""
    global _cache
    path = Path(airgap.__file__)
    try:
        mtime = path.stat().st_mtime
        if mtime == _cache[0]:
            return _cache[1]
        match = _VERSION_RE.search(path.read_text(encoding="utf-8"))
    except OSError:
        return ""
    _cache = (mtime, match.group(1) if match else "")
    return _cache[1]
