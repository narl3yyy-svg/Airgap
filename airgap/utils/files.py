"""Async-friendly file helpers."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from airgap.utils.platform import data_dir

CHUNK_SIZE = 1024 * 1024  # 1 MiB default read chunk
MAX_FOLDER_ZIP_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB: bigger folders zip with level 1


class FolderZipError(Exception):
    """Raised when a folder cannot be zipped for transfer."""


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


# Names Windows reserves for devices ("CON", "COM1.txt"…): opening one opens
# the device, not a file.
_WINDOWS_RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$")
# Characters that change how a name is displayed (right-to-left overrides make
# "photo\u202egpj.exe" show as "photoexe.jpg"), and invisible ones.
_DISGUISE = re.compile("[\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")


def safe_filename(name: str) -> str:
    """Sanitize a filename (from a contact) for any platform: no folders, no
    device names, nothing that disguises the real extension."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", name)
    cleaned = _DISGUISE.sub("", cleaned)
    cleaned = cleaned.strip().rstrip(". ")  # (Windows drops trailing dots and spaces)
    if _WINDOWS_RESERVED.match(cleaned):
        cleaned = "_" + cleaned
    if len(cleaned.encode("utf-8")) > 240:
        stem, dot, ext = cleaned.rpartition(".")
        ext = ext[:20] if dot and stem else ""
        keep = cleaned[: len(cleaned) - len(ext) - (1 if ext else 0)]
        while len(keep.encode("utf-8")) > 240 - len(ext) - 1:
            keep = keep[:-1]
        cleaned = f"{keep}.{ext}" if ext else keep
    if cleaned in ("", ".", ".."):
        return "unnamed"
    return cleaned


def unique_dest_path(directory: Path, filename: str) -> Path:
    """Pick a destination path, adding 1, 2, … before the extension when taken."""
    directory = ensure_dir(directory)
    safe = safe_filename(filename)
    dest = directory / safe
    if not dest.exists():
        return dest
    stem = Path(safe).stem
    suffix = Path(safe).suffix
    counter = 1
    while True:
        candidate = directory / f"{stem}{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def human_size(num: int) -> str:
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    size = float(num)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{num} B"


def folder_zip_temp_dir() -> Path:
    """Persistent temp directory for folder zips (avoids small /tmp quotas)."""
    return ensure_dir(data_dir() / "transfers" / ".zip-temp")


def uploads_dir() -> Path:
    """Copies of files picked in the browser, kept while they are being sent."""
    return data_dir() / "uploads"


def purge_dir(directory: Path, *, keep: set[Path] | frozenset[Path] = frozenset()) -> int:
    """Delete the files directly inside ``directory`` (except ``keep``);
    returns how many."""
    removed = 0
    try:
        entries = list(directory.iterdir())
    except OSError:
        return 0
    kept = {p.resolve() for p in keep}
    for entry in entries:
        if entry.resolve() in kept:
            continue
        try:
            if entry.is_file() or entry.is_symlink():
                entry.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def folder_payload_size(path: Path) -> int:
    """Total byte size of a file or directory tree."""
    resolved = path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(resolved)
    if resolved.is_file():
        return resolved.stat().st_size
    total = 0
    for dirpath, _dirnames, filenames in os.walk(resolved):
        for name in filenames:
            try:
                total += Path(dirpath, name).stat().st_size
            except OSError:
                continue
    return total


def zip_path_to_temp(path: Path, *, temp_dir: Path | None = None) -> Path:
    """Zip a file or directory to a temporary zip file and return its path."""
    resolved = path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(resolved)

    payload_size = folder_payload_size(resolved)
    work_dir = ensure_dir(temp_dir or folder_zip_temp_dir())
    # Any size (zip64); it only has to fit on this disk while it's sent.
    try:
        free = shutil.disk_usage(work_dir).free
    except OSError:
        free = payload_size + 1
    if payload_size + 64 * 1024 * 1024 > free:
        raise FolderZipError(
            f"Not enough free space to pack this folder ({human_size(payload_size)}; "
            f"{human_size(free)} free)"
        )
    fd, tmp_name = tempfile.mkstemp(suffix=".zip", prefix="airgap-folder-", dir=str(work_dir))
    os.close(fd)
    zip_path = Path(tmp_name)
    base_name = resolved.name

    try:
        # Big folders (mostly photos and videos, already compressed) with the
        # fastest setting: packing them shouldn't take longer than sending.
        level = 1 if payload_size > MAX_FOLDER_ZIP_BYTES else 6
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=level,
                             allowZip64=True) as zf:
            if resolved.is_file():
                zf.write(resolved, resolved.name)
            else:
                for dirpath, _dirnames, filenames in os.walk(resolved):
                    for filename in filenames:
                        full = Path(dirpath) / filename
                        rel = full.relative_to(resolved).as_posix()
                        arcname = f"{base_name}/{rel}"
                        zf.write(full, arcname)
        return zip_path
    except OSError as exc:
        zip_path.unlink(missing_ok=True)
        if exc.errno == 122:  # EDQUOT — disk quota exceeded
            raise FolderZipError(
                "Not enough disk space to create folder zip. "
                "Free space in your Airgap data directory or choose a smaller folder."
            ) from exc
        raise FolderZipError(f"Could not zip folder: {exc}") from exc
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise


async def zip_path_to_temp_async(path: Path, *, temp_dir: Path | None = None) -> Path:
    """Run zip_path_to_temp in a worker thread so the event loop stays responsive."""
    return await asyncio.to_thread(zip_path_to_temp, path, temp_dir=temp_dir)


def walk_directory(root: Path) -> list[dict[str, object]]:
    """Return a flat listing of files under root (relative paths).

    Symlinks that point outside ``root`` and unreadable entries are skipped so a
    shared folder can never expose files beyond its boundary.
    """
    entries: list[dict[str, object]] = []
    root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        for d in sorted(dirnames):
            full = Path(dirpath) / d
            if full.is_symlink():
                continue
            rel = rel_dir / d if str(rel_dir) != "." else Path(d)
            entries.append({"name": rel.as_posix(), "type": "dir", "size": 0})
        for fn in sorted(filenames):
            full = Path(dirpath) / fn
            try:
                if full.is_symlink() and not full.resolve().is_relative_to(root):
                    continue
                size = full.stat().st_size
            except OSError:
                continue
            rel = rel_dir / fn if str(rel_dir) != "." else Path(fn)
            entries.append({"name": rel.as_posix(), "type": "file", "size": size})
    return entries

