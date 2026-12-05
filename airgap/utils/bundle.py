"""Several received files saved as one archive ("Save all" on an album).

A ``.lode`` archive (https://github.com/narl3yyy-svg/lode) where the ``lode``
command is installed (Linux today), else a ``.zip``. The files go in
uncompressed in the zip (photos and videos are compressed already); Lode
decides per block by itself. Nothing is copied when it can be avoided: the
files are hard-linked into a staging folder that is removed afterwards.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from airgap.utils import lode

MAX_FILES = 200  # files in one archive
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_name(name: str, fallback: str = "file") -> str:
    """A file name without path parts or characters a file system refuses."""
    cleaned = _UNSAFE.sub("_", name).strip(" .")
    return cleaned[:120] or fallback


def _unique(folder: Path, name: str) -> Path:
    target = folder / name
    stem, suffix = os.path.splitext(name)
    n = 1
    while target.exists():
        n += 1
        target = folder / f"{stem} ({n}){suffix}"
    return target


def _stage(files: list[tuple[str, Path]], folder: Path) -> None:
    folder.mkdir(parents=True)
    for name, path in files:
        target = _unique(folder, safe_name(name, path.name))
        try:
            os.link(path, target)
        except OSError:  # (another file system, or no hard links there)
            shutil.copy2(path, target)


def _zip(folder: Path, archive: Path) -> None:
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        for item in sorted(folder.iterdir()):
            zf.write(item, f"{folder.name}/{item.name}")


async def build(files: list[tuple[str, Path]], name: str, work_dir: Path) -> tuple[Path, str]:
    """Pack ``files`` (shown name, path on disk) into one archive in
    ``work_dir``; returns its path and the name to save it as. The caller
    deletes the archive once it has been sent."""
    if not files:
        raise ValueError("no files")
    if len(files) > MAX_FILES:
        raise ValueError(f"at most {MAX_FILES} files at once")
    base = safe_name(name, "Airgap files")
    work_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".airgap-bundle-", dir=str(work_dir)))
    try:
        folder = staging / base
        await asyncio.to_thread(_stage, files, folder)
        lode_cmd = lode.find_lode()
        if lode_cmd:
            try:
                archive = await lode.create_archive(lode_cmd, folder, work_dir)
                return archive, base + lode.LODE_SUFFIX
            except lode.LodeError:
                pass  # (a zip, then)
        fd, tmp = tempfile.mkstemp(suffix=".zip", prefix="airgap-bundle-", dir=str(work_dir))
        os.close(fd)
        archive = Path(tmp)
        try:
            await asyncio.to_thread(_zip, folder, archive)
        except BaseException:
            archive.unlink(missing_ok=True)
            raise
        return archive, base + ".zip"
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(staging)
