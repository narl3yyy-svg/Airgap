"""Big folders as Lode archives (https://github.com/narl3yyy-svg/lode).

A folder over LODE_OVER sent in a chat goes as a ``.lode`` archive when this
device has the ``lode`` command (Linux today): deduplicated, compressed per
block, with recovery data, checked when unpacked. Everywhere else, and for
smaller folders, it's a ``.zip`` as before. A receiving device with Lode
unpacks the folder by itself; one without keeps the ``.lode`` file.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import tempfile
from pathlib import Path

from airgap.utils.logging import get_logger
from airgap.utils.platform import is_android

log = get_logger(__name__)

LODE_OVER = 2 * 1024**3  # folders bigger than this go as .lode (where Lode is)
LODE_SUFFIX = ".lode"
KEEP_FREE = 512 * 1024**2  # left free on the disk after unpacking
_UNITS = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4, "PiB": 1024**5}
_DATA_LINE = re.compile(r"^Data\s+([0-9.]+)\s*(B|KiB|MiB|GiB|TiB|PiB)\b", re.MULTILINE)


class LodeError(Exception):
    """Lode couldn't make or unpack an archive."""


def find_lode() -> str | None:
    """The ``lode`` command, if installed (PATH, or ~/.local/bin where Lode's
    installer puts it: the desktop app's PATH may not include that)."""
    if is_android():
        return None
    found = shutil.which("lode")
    if found:
        return found
    for candidate in (Path.home() / ".local" / "bin" / "lode", Path("/usr/local/bin/lode")):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


async def _run(*args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    if proc.returncode != 0:
        tail = (err or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or ["failed"]
        raise LodeError(tail[0][:300])
    return (out or b"").decode("utf-8", "replace")


async def unpacked_size(lode: str, archive: Path) -> int:
    """How much the archive unpacks to (Lode's own "Data … in the latest view")."""
    info = await _run(lode, "info", "-q", str(archive))
    match = _DATA_LINE.search(info)
    if not match:
        raise LodeError("couldn't tell how big the archive unpacks to")
    return int(float(match.group(1)) * _UNITS[match.group(2)])


async def create_archive(lode: str, folder: Path, work_dir: Path) -> Path:
    """Pack ``folder`` (kept as its own name inside) into a temporary .lode file."""
    work_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(suffix=LODE_SUFFIX, prefix="airgap-folder-", dir=str(work_dir))
    os.close(fd)
    archive = Path(name)
    try:
        # (No extended attributes: SELinux labels and ACLs of this machine
        # mean nothing on the contact's.)
        await _run(lode, "create", "-q", "-f", "--no-xattrs", str(archive), str(folder))
    except BaseException:
        archive.unlink(missing_ok=True)
        raise
    return archive


async def extract_archive(lode: str, archive: Path, dest_dir: Path) -> list[Path]:
    """Unpack a received .lode into ``dest_dir`` (verified by Lode as it goes).
    Each top-level item gets a name not in use there. Returns what was made.

    A tiny archive can unpack to a huge folder (deduplication and compression:
    13 KB of zeros can say 300 MB, or much more), so it's unpacked only if
    that fits on the disk with room to spare; otherwise it stays a .lode."""
    need = await unpacked_size(lode, archive)
    free = shutil.disk_usage(dest_dir).free
    if need + KEEP_FREE > free:
        raise LodeError(f"it unpacks to {need // 1024**2} MB, more than this disk has free")
    staging = Path(tempfile.mkdtemp(prefix=".airgap-unpack-", dir=str(dest_dir)))
    try:
        await _run(lode, "extract", "-q", str(archive), "-C", str(staging))
        made: list[Path] = []
        for item in sorted(staging.iterdir()):
            target = dest_dir / item.name
            n = 1
            while target.exists():
                n += 1
                target = dest_dir / f"{item.name} ({n})"
            os.replace(item, target)
            made.append(target)
        return made
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(staging)
