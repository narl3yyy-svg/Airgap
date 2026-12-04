"""File transfers inside an end-to-end encrypted session.

Protocol (every message travels inside the session)::

    sender                                   receiver
    FILE_OFFER    {id, filename, size}  -->
                                        <--  FILE_ACCEPT {id, offset}
    FILE_CHUNK    (id, offset, data)    -->  written in order, hashed while written
                                        <--  FILE_ACK    {id, offset}      on disk
    FILE_COMPLETE {id, sha256}          -->
                                        <--  FILE_ACK    {id, offset=size, ok}
    FILE_REJECT   {id, reason}          <->  cancel / refuse, either side

- Window: the sender keeps at most one path's window of unconfirmed bytes in
  flight. That keeps a fast link busy, bounds the receiver's memory and makes
  the sender's progress bar show what has really arrived.
- Recovery: no confirmation for a while or a path switch (e.g. a new network)
  makes the sender go back to the last confirmed byte; the
  receiver drops what it already has. A transfer survives link drops and
  path changes without corrupting the file.
- Order: chunks may arrive out of order (after a path switch). The receiver
  holds early ones in memory (bounded) and writes strictly sequentially
  through one file handle, so the file never has holes, and both sides hash
  while streaming: no extra pass over the file before or after.
- Work off the event loop: reading, hashing, compressing and encrypting a
  chunk (sender) and writing + hashing (receiver) run in worker threads, so
  chat, calls and the UI stay responsive during big transfers.
- Cancel: FILE_REJECT both ways. A side that gets data, an offer or an
  accept for a transfer it cancelled answers with FILE_REJECT again, so a
  cancel lost with a dropping link still gets through. A cancelled or
  corrupt download is deleted.
- Restarts: unfinished transfers are kept in ``transfers.json`` and come
  back PAUSED; they resume like after a dropped link once the contact is
  connected. Finished ones are kept there too while their chat message
  exists, so a photo's preview, Save and Open still work after a restart
  (and a sent file's private copy isn't purged). The receiver's partial
  file is what it has (it hashes that part again before writing more); the
  sender re-reads the part already sent, and gives up if the file was
  changed meanwhile.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

import zstandard as zstd

from airgap.core.messaging import constants as C
from airgap.core.messaging.models import FileTransfer, TransferState
from airgap.core.protocol.framing import pack_frame
from airgap.core.protocol.messages import (
    Flags,
    MessageType,
    build_header,
    decode_payload,
    encode_payload,
    header_aad,
    normalize_transfer_id,
    pack_file_chunk,
    unpack_file_chunk,
)
from airgap.utils.files import ensure_dir, purge_dir, safe_filename, unique_dest_path
from airgap.utils.jsonstore import load_json, save_json
from airgap.utils.logging import get_logger
from airgap.utils.platform import data_dir

if TYPE_CHECKING:
    from airgap.core.messaging.backend import MessagingBackend
    from airgap.core.messaging.links import PeerLink

log = get_logger(__name__)

AUTO_DOWNLOAD_ANY = 1024 * 1024  # MiB: "any size" for "Download automatically up to"


def _awaits_tap(transfer: FileTransfer) -> bool:
    """A large file waiting for the receiver to tap Download (either side)."""
    return bool(transfer.metadata.get("ask") or transfer.metadata.get("waiting"))


TERMINAL = frozenset(
    {TransferState.COMPLETE, TransferState.CANCELLED, TransferState.FAILED, TransferState.REJECTED}
)
ACTIVE = frozenset({TransferState.OFFERED, TransferState.ACCEPTED, TransferState.TRANSFERRING})
MAX_CHUNK = 1024 * 1024  # largest chunk a receiver accepts (after decompression)
RX_BUFFER_MAX = 48 * 1024 * 1024  # early + unwritten bytes kept per incoming file
RX_BUFFER_TOTAL = 128 * 1024 * 1024  # …and for all incoming files together
RX_AHEAD_ENTRIES = 4096  # early chunks kept per file (tiny chunks cost more than their bytes)
SPEED_WINDOW = 8.0  # the speed shown is measured over this many seconds…
SPEED_MIN_SPAN = 1.0  # …once at least this much has been seen
# Over a radio the bytes move in steps (a whole piece at a time, every 10 to
# 30 s on a slow or noisy one): the window then covers a few steps, or the
# speed would read 0 ("waiting…") between them.
SPEED_STEPS, SPEED_WINDOW_MAX = 2.5, 120.0
PROGRESS_TICK = 1.0  # moving transfers are refreshed this often
ACK_BYTES = 1024 * 1024  # confirm at least every MiB written…
ACK_INTERVAL = 0.1  # …and never leave newer bytes unconfirmed longer than this
REJECT_REPEAT = 2.0  # answer stray data for a cancelled transfer at most this often
LINK_WAIT = 10.0  # a sender waits this long for a dropped session before pausing
JOURNAL_DELAY = 1.0  # batch journal writes (state changes come in bursts)
MAX_JOURNAL = 500
MAX_JOURNAL_HISTORY = 5000  # finished transfers whose chat message still exists
MAX_PENDING_INCOMING = 256  # unfinished incoming files per contact (a big photo batch fits)
MiB = 1024 * 1024

# Already-compressed formats: compressing them only burns CPU (and battery).
_NO_COMPRESS = frozenset({
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".avif",
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi",
    ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac",
    ".zip", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".7z", ".rar", ".apk", ".jar",
    ".docx", ".xlsx", ".pptx", ".odt", ".pdf", ".woff2",
})


@dataclass(frozen=True)
class PathParams:
    chunk: int
    window: int
    stall: float
    level: int  # zstd level, 0 = never compress
    delay: float = 0.0


@dataclass
class _Outgoing:
    """Sender state of one transfer (lives across pauses and reconnects)."""

    acked: int = 0  # bytes the receiver has on disk
    next: int = 0  # next byte to send
    link_origin: int = 0  # radio: file offset its link-level confirmations count from
    hashed: int = 0  # bytes fed to the hasher (file order)
    hasher: Any = field(default_factory=hashlib.sha256)
    result: bool | None = None  # receiver's verdict on the finished file
    complete_sent: bool = False
    progress_at: float = field(default_factory=time.monotonic)
    stalls: int = 0
    rewind: bool = False
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    compress: bool = True
    skip: int = 0  # chunks to send uncompressed before trying again
    cctx: Any = None
    level: int = 0


@dataclass
class _Incoming:
    """Receiver state of one transfer."""

    path: Path
    expected: int = 0  # contiguous bytes received (queued or written)
    written: int = 0  # bytes on disk and hashed
    hasher: Any = field(default_factory=hashlib.sha256)
    ahead: dict[int, bytes] = field(default_factory=dict)  # arrived early
    ahead_bytes: int = 0
    queue: list[bytes] = field(default_factory=list)  # in order, not yet written
    queued_bytes: int = 0
    fh: BinaryIO | None = None
    writer: asyncio.Task[None] | None = None
    sha256: str = ""  # announced by FILE_COMPLETE
    acked: int = -1
    acked_at: float = 0.0
    ack_task: asyncio.Task[None] | None = None
    last_data: float = field(default_factory=time.monotonic)
    closed: bool = False
    prehash: int = 0  # bytes on disk from before a restart, not hashed yet


PART_SUFFIX = ".airgap-part"


def _free_space(folder: Path) -> int:
    """Free bytes on the disk ``folder`` is on. A folder that doesn't exist
    (yet), like a download folder deleted since it was chosen, is measured at
    the nearest folder above it that does: it's made when the file arrives."""
    target = Path(folder)
    for candidate in (target, *target.parents):
        try:
            return shutil.disk_usage(candidate).free
        except OSError:
            continue
    return 2**62  # (nothing to measure: let the write itself fail if it must)


def part_path(dest: Path) -> Path:
    """Where a download's bytes go until verified: hidden (a leading dot; the
    gallery and media scanner skip it), next to its final name so the move
    into place is a rename."""
    return dest.with_name(f".{dest.name}{PART_SUFFIX}")


def _place_verified(part: Path, dest: Path) -> Path:
    """Worker thread: move a verified download to its final name (or the next
    free one if something took that name meanwhile)."""
    import os

    if part == dest:
        return dest
    final = dest if not dest.exists() else unique_dest_path(dest.parent, dest.name)
    os.replace(part, final)
    return final


def _valid_sha(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _catch_up_hash(rx: _Incoming) -> None:
    """Worker thread: hash the part of the file written before a restart."""
    if not rx.prehash:
        return
    with open(rx.path, "rb") as fh:
        left = rx.prehash
        while left:
            block = fh.read(min(MiB, left))
            if not block:
                raise OSError("the partial download was changed or deleted")
            rx.hasher.update(block)
            left -= len(block)
    rx.prehash = 0


def _write_blocks(rx: _Incoming, blocks: list[bytes]) -> None:
    """Worker thread: append blocks to the file and the running hash."""
    if rx.fh is None:
        _catch_up_hash(rx)
        fh = open(rx.path, "r+b" if rx.path.exists() else "wb")  # noqa: SIM115
        fh.seek(rx.written)
        fh.truncate()
        rx.fh = fh
    for block in blocks:
        rx.fh.write(block)
        rx.hasher.update(block)


def _finish_file(rx: _Incoming) -> None:
    """Worker thread: complete the hash and flush the file to disk."""
    _catch_up_hash(rx)
    _close_file(rx, sync=True)


def _close_file(rx: _Incoming, *, sync: bool) -> None:
    fh, rx.fh = rx.fh, None
    if fh is None:
        return
    try:
        fh.flush()
        if sync:
            import os

            os.fsync(fh.fileno())
    finally:
        fh.close()


class TransferMixin:
    """Windowed, resumable, verified file transfers."""

    _transfers: dict[str, FileTransfer]
    _incoming_paths: dict[str, Path]
    _transfer_tasks: dict[str, asyncio.Task[None]]

    def _init_transfer(self: MessagingBackend) -> None:
        self._transfers = {}
        self._incoming_paths = {}
        self._transfer_tasks = {}
        self._out: dict[str, _Outgoing] = {}
        self._in: dict[str, _Incoming] = {}
        if self.config.incoming_dir:
            self._transfer_dir = Path(self.config.incoming_dir)
        else:
            self._transfer_dir = data_dir() / "transfers"
        ensure_dir(self._transfer_dir)
        self._transfer_cooldown_until: dict[str, float] = {}
        self._transfer_progress_emit: dict[str, float] = {}
        self._speed_samples: dict[str, deque[tuple[float, int]]] = {}
        # (when the bytes last moved, and how long after the move before)
        self._speed_steps: dict[str, tuple[float, float]] = {}
        self._progress_task: asyncio.Task[None] | None = None
        self._reject_sent_at: dict[str, float] = {}
        # Outgoing offers not yet accepted: transfer id -> (sent at, tries).
        self._offer_sent_at: dict[str, tuple[float, int]] = {}
        # Unfinished transfers survive a restart (see restore_transfers).
        self._journal_path = data_dir() / "transfers.json"
        self._journal_handle: asyncio.TimerHandle | None = None
        # Writes may come from a worker thread: one at a time, newest wins.
        self._journal_lock = threading.Lock()
        self._journal_seq = 0
        self._journal_written = 0
        # Copies of files sent from the browser, and folder zips: only needed
        # while their transfer can still run.
        self._copy_dirs = (data_dir() / "uploads", data_dir() / "transfers" / ".zip-temp")

    def start_progress_ticker(self: MessagingBackend) -> None:
        """Refresh moving transfers every second, so their speed and time left
        stay current even on a slow link where confirmations come seconds
        apart (and fall when it stalls)."""
        if self._progress_task is None or self._progress_task.done():
            self._progress_task = asyncio.create_task(self._progress_ticker())

    async def _progress_ticker(self: MessagingBackend) -> None:
        while True:
            await asyncio.sleep(PROGRESS_TICK)
            for transfer in list(self._transfers.values()):
                if transfer.state == TransferState.TRANSFERRING:
                    try:
                        link = self.get_link(self._peer_hash_for_transfer(transfer))
                        if link is not None and link.transport == "serial":
                            self._live_offset(transfer)
                        await self._emit_transfer_progress(transfer)
                    except Exception as exc:  # noqa: BLE001 - keep ticking
                        log.debug("Progress update for %s failed: %s", transfer.id, exc)

    async def stop_transfers(self: MessagingBackend) -> None:
        if self._progress_task is not None:
            self._progress_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._progress_task
            self._progress_task = None
        tasks = [t for t in self._transfer_tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._transfer_tasks.clear()
        for rx in list(self._in.values()):
            await self._rx_close(rx, delete=False)
        self._transfer_cooldown_until.clear()
        self._transfer_progress_emit.clear()
        self.save_transfer_journal()

    # ── Surviving a restart ──

    def _journal_changed(self: MessagingBackend) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.save_transfer_journal()
            return
        if self._journal_handle is None:
            self._journal_handle = loop.call_later(JOURNAL_DELAY, self._save_journal_in_background)

    def _save_journal_in_background(self: MessagingBackend) -> None:
        """The debounced save while files move: what to remember is picked
        here; encoding, encryption and the write happen in a worker thread
        (on the event loop it took ~37 ms each time, a stutter in a call)."""
        self._journal_handle = None
        job = self._journal_snapshot()
        if job is not None:
            asyncio.get_running_loop().run_in_executor(None, self._write_journal, *job)

    def save_transfer_journal(self: MessagingBackend) -> None:
        """Now, on this thread (shutdown, tests)."""
        if self._journal_handle:
            self._journal_handle.cancel()
            self._journal_handle = None
        job = self._journal_snapshot()
        if job is not None:
            self._write_journal(*job)

    def _write_journal(self: MessagingBackend, seq: int, data: dict[str, Any] | None) -> None:
        with self._journal_lock:
            if seq <= self._journal_written:
                return  # a newer one is on disk already
            if data is None:
                with contextlib.suppress(OSError):
                    self._journal_path.unlink(missing_ok=True)
            else:
                save_json(self._journal_path, data)
            self._journal_written = seq

    def _journal_snapshot(self: MessagingBackend) -> tuple[int, dict[str, Any] | None] | None:
        """(sequence, what to write: None deletes the file), or None: nothing to do."""
        with self._journal_lock:
            self._journal_seq += 1
            seq = self._journal_seq
        if not self._history_enabled():
            # "Keep messages: until restart" keeps no trace of files either.
            return seq, None
        keep = [
            {**t.to_dict(), "path": str(self._incoming_paths.get(t.id, t.path)),
             "final": str(t.path)}
            for t in self._transfers.values()
            if not t.metadata.get("sync")  # sync asks again after a restart
            and (
                t.state not in TERMINAL or t.metadata.get("reject_unsent")
            )
        ]
        # Finished files whose message is still in a chat: where each file is,
        # so its preview and Save work after a restart. (A message deleted, or
        # expired by "Keep messages", takes its entry with it.)
        in_chat = {
            str(m.metadata.get("transfer_id"))
            for m in self._messages if m.metadata.get("transfer_id")
        }
        kept = {k["id"] for k in keep}
        history = [
            {**t.to_dict(), "path": str(t.path), "final": str(t.path)}
            for t in self._transfers.values()
            if t.state == TransferState.COMPLETE and t.id in in_chat and t.id not in kept
            and not t.metadata.get("sync")
        ]
        if not (keep or history or self._journal_path.exists()):
            return None
        for entry in keep + history:  # (the thread mustn't read dicts the loop changes)
            entry["metadata"] = dict(entry["metadata"])
        return seq, {
            "version": 1, "transfers": keep[-MAX_JOURNAL:],
            "history": history[-MAX_JOURNAL_HISTORY:],
        }

    def restore_transfers(self: MessagingBackend) -> None:
        """Load the transfers that were unfinished when the app stopped: they
        wait (PAUSED) and resume when their contact is connected. Call once
        the identities are loaded."""
        raw = load_json(self._journal_path, {}) if self._history_enabled() else {}
        items = raw.get("transfers") if isinstance(raw, dict) else None
        own = self._own_hash_ids()
        for item in items if isinstance(items, list) else []:
            transfer = self._transfer_from_journal(item, own) if isinstance(item, dict) else None
            if transfer and transfer.id not in self._transfers:
                self._transfers[transfer.id] = transfer
        history = raw.get("history") if isinstance(raw, dict) else None
        for item in history if isinstance(history, list) else []:
            transfer = self._finished_from_journal(item, own) if isinstance(item, dict) else None
            if transfer and transfer.id not in self._transfers:
                self._transfers[transfer.id] = transfer
        if items:
            log.info("%d unfinished transfer(s) will resume when their contacts connect",
                     sum(t.state == TransferState.PAUSED for t in self._transfers.values()))
        self._purge_copies()

    def _finished_from_journal(
        self: MessagingBackend, item: dict[str, Any], own: set[str]
    ) -> FileTransfer | None:
        """A finished file from before the restart, if it's still on this
        device: its message's preview, Save and Open keep working."""
        try:
            tid = normalize_transfer_id(str(item["id"]))
            sender, recipient = str(item["sender_hash"]), str(item["recipient_hash"])
            path = Path(str(item.get("final") or item["path"]))
            size = int(item["size"])
            state = TransferState(str(item["state"]))
            created = float(item.get("created", time.time()))
        except (KeyError, ValueError, TypeError):
            return None
        if state != TransferState.COMPLETE or size < 0:
            return None
        if sender not in own and recipient not in own:
            return None  # another identity (it was reset)
        if not path.is_file():
            return None  # deleted or moved meanwhile: nothing to show
        transfer = FileTransfer(
            id=tid, sender_hash=sender, recipient_hash=recipient,
            filename=safe_filename(str(item.get("filename") or path.name)),
            path=path, size=size, sha256=str(item.get("sha256") or ""),
            transport=str(item.get("transport") or "tcp"),
            state=state, offset=size, created=created,
            metadata=dict(item.get("metadata") or {}),
        )
        if sender not in own:
            self._incoming_paths[tid] = path
        return transfer

    def _transfer_from_journal(
        self: MessagingBackend, item: dict[str, Any], own: set[str]
    ) -> FileTransfer | None:
        try:
            tid = normalize_transfer_id(str(item["id"]))
            sender, recipient = str(item["sender_hash"]), str(item["recipient_hash"])
            path = Path(str(item["path"]))
            size = int(item["size"])
            state = TransferState(str(item["state"]))
            meta = dict(item.get("metadata") or {})
            offset = int(item.get("offset", 0))
            created = float(item.get("created", time.time()))
        except (KeyError, ValueError, TypeError):
            return None
        outgoing = sender in own
        if (not outgoing and recipient not in own) or size < 0:
            return None  # another identity (it was reset)
        final = Path(str(item.get("final") or path))  # (incoming: verified copy's name)
        transfer = FileTransfer(
            id=tid, sender_hash=sender, recipient_hash=recipient,
            filename=safe_filename(str(item.get("filename") or path.name)),
            path=path if outgoing else final, size=size, sha256="",
            transport=str(item.get("transport") or "tcp"),
            state=state, offset=max(0, min(offset, size)), created=created, metadata=meta,
        )
        if state in TERMINAL:
            return transfer if meta.get("reject_unsent") else None
        if not outgoing and meta.get("ask"):
            transfer.state = TransferState.OFFERED  # still waits for a tap (no file yet)
            return transfer
        transfer.state = TransferState.PAUSED
        if outgoing:
            try:
                st = path.stat()
                same = st.st_size == size and meta.get("mtime_ns", st.st_mtime_ns) == st.st_mtime_ns
            except OSError:
                same = False
            if not same:
                log.info("%s changed or was removed since the restart — not resumed",
                         transfer.filename)
                transfer.state = TransferState.FAILED
                meta.update(reason="changed", reject_unsent=True)
            return transfer
        try:
            have = min(path.stat().st_size, size)
        except OSError:
            have = 0  # partial file gone: start over
        self._incoming_paths[tid] = path
        self._in[tid] = _Incoming(path=path, expected=have, written=have, prehash=have)
        transfer.offset = have
        return transfer

    def _free_dest(self: MessagingBackend, filename: str) -> Path:
        """A final name no file has and no unfinished download will take."""
        directory = ensure_dir(self._transfer_dir)
        taken = {t.path for t in self._transfers.values() if t.state not in TERMINAL}
        safe = safe_filename(filename)
        stem, suffix = Path(safe).stem, Path(safe).suffix
        n = 0
        while True:
            dest = directory / (safe if not n else f"{stem}{n}{suffix}")
            if not dest.exists() and dest not in taken and not part_path(dest).exists():
                return dest
            n += 1

    def _purge_copies(self: MessagingBackend) -> None:
        # Copies of sent files still in a chat stay (their preview); the rest
        # (message deleted or expired) go.
        keep = {
            t.path for t in self._transfers.values()
            if self._is_outgoing(t)
            and (t.state not in TERMINAL or t.state == TransferState.COMPLETE)
        }
        removed = sum(purge_dir(d, keep=keep) for d in self._copy_dirs)
        if removed:
            log.info("Removed %d leftover copies of sent files", removed)

    # ── Queries ──

    def transfer_file_path(self: MessagingBackend, transfer_id: str) -> Path | None:
        """Where a transfer's bytes live on disk (received copy or the sent original)."""
        transfer = self._transfers.get(transfer_id)
        if not transfer:
            return None
        if self._is_outgoing(transfer):
            return transfer.path if transfer.path.is_file() else None
        # A received file only once it's complete: before that its name may be
        # another file's (a cancelled offer doesn't reserve it).
        path = self.received_file(transfer)
        return path if path is not None and path.is_file() else None

    def received_file(self: MessagingBackend, transfer: FileTransfer) -> Path | None:
        """The file we wrote for a completed incoming transfer (None otherwise)."""
        if self._is_outgoing(transfer) or transfer.state != TransferState.COMPLETE:
            return None
        if transfer.metadata.get("sync"):
            return None  # (lives in the synced folder: never ours to serve or delete here)
        return self._incoming_paths.get(transfer.id) or transfer.path

    def sent_copy(self: MessagingBackend, transfer: FileTransfer) -> Path | None:
        """The private copy a sent file was made from (an upload from the page,
        a zipped folder), never a file of yours elsewhere on the device."""
        if not self._is_outgoing(transfer):
            return None
        try:
            resolved = transfer.path.resolve()
        except OSError:
            return None
        for directory in self._copy_dirs:
            with contextlib.suppress(OSError, ValueError):
                resolved.relative_to(directory.resolve())
                return transfer.path
        return None

    def list_transfers(self: MessagingBackend, *, active_only: bool = False) -> list[dict]:
        items = list(self._transfers.values())
        if active_only:
            items = [t for t in items if t.state in ACTIVE or t.state == TransferState.PAUSED]
        return [t.to_dict() for t in items]

    def peers_with_queued_files(self: MessagingBackend) -> set[str]:
        """Contacts we still have outgoing files waiting for."""
        own = self._own_hash_ids()
        return {
            t.recipient_hash
            for t in self._transfers.values()
            if t.state == TransferState.PAUSED and t.sender_hash in own
        }

    def has_active_transfer_for(self: MessagingBackend, hash_id: str) -> bool:
        # PAUSED is not "active": a paused transfer needs the link back, so it
        # must not suppress reconnects or dead-link detection. Neither is a
        # large file waiting for the receiver to tap Download.
        return any(
            t.state in ACTIVE and hash_id in (t.recipient_hash, t.sender_hash)
            and not _awaits_tap(t)
            for t in self._transfers.values()
        )

    def _mark_transfer_cooldown(self: MessagingBackend, *hash_ids: str) -> None:
        deadline = time.monotonic() + C.TRANSFER_COOLDOWN
        for hash_id in hash_ids:
            if hash_id:
                self._transfer_cooldown_until[hash_id] = deadline

    def in_transfer_cooldown(self: MessagingBackend, hash_id: str) -> bool:
        deadline = self._transfer_cooldown_until.get(hash_id)
        if not deadline:
            return False
        if time.monotonic() >= deadline:
            self._transfer_cooldown_until.pop(hash_id, None)
            return False
        return True

    def _own_hash_ids(self: MessagingBackend) -> set[str]:
        return {i.hash_id for i in self.identities.values()}

    def _is_outgoing(self: MessagingBackend, transfer: FileTransfer) -> bool:
        return transfer.sender_hash in self._own_hash_ids()

    def _peer_hash_for_transfer(self: MessagingBackend, transfer: FileTransfer) -> str:
        return transfer.recipient_hash if self._is_outgoing(transfer) else transfer.sender_hash

    def _path_params(self: MessagingBackend, link: PeerLink) -> PathParams:
        if link.transport == "serial":
            rate = 0.0
            if self.serial_transport is not None:
                rate = float(self.serial_transport.link_stats().get("delivery") or 0.0)
            if rate <= 0:
                return PathParams(
                    C.SERIAL_CHUNK_SIZE, C.SERIAL_WINDOW, C.TRANSFER_STALL_SLOW, 0,
                    C.SERIAL_CHUNK_DELAY,
                )
            chunk = int(min(C.SERIAL_CHUNK_MAX,
                            max(C.SERIAL_CHUNK_MIN, rate * C.SERIAL_CHUNK_SECONDS)))
            chunk -= chunk % 1024
            window = chunk * C.SERIAL_WINDOW_CHUNKS
            # Nothing confirmed for the time the window takes, twice over: stalled.
            stall = max(C.TRANSFER_STALL_SLOW, 2.0 * window / rate)
            return PathParams(chunk, window, stall, 0, C.SERIAL_CHUNK_DELAY)
        if link.address.startswith("udp:"):
            return PathParams(C.UDP_CHUNK_SIZE, C.CHUNK_WINDOW, C.TRANSFER_STALL, 1)
        return PathParams(C.CHUNK_SIZE, C.CHUNK_WINDOW, C.TRANSFER_STALL, 1)

    # ── Progress ──

    def _measure_speed(self: MessagingBackend, transfer: FileTransfer, now: float) -> None:
        """Speed over the last few seconds: what really arrived (confirmed
        bytes when sending), not the average since the start, which pauses and
        slow starts would drag down for good. On a slow radio, where bytes are
        confirmed every few seconds, the window smooths the steps."""
        samples = self._speed_samples.setdefault(transfer.id, deque())
        if samples and transfer.offset < samples[-1][1]:
            samples.clear()  # resent from the last confirmed byte
            self._speed_steps.pop(transfer.id, None)
        window = SPEED_WINDOW
        if samples and transfer.offset != samples[-1][1]:
            moved_at, _step = self._speed_steps.get(transfer.id, (samples[0][0], 0.0))
            self._speed_steps[transfer.id] = (now, now - moved_at)
        if transfer.id in self._speed_steps:
            window = min(SPEED_WINDOW_MAX, max(
                window, SPEED_STEPS * self._speed_steps[transfer.id][1]))
        if not samples or transfer.offset != samples[-1][1] or now - samples[-1][0] >= 1.0:
            samples.append((now, transfer.offset))
        while len(samples) > 2 and now - samples[1][0] >= window:
            samples.popleft()
        start, start_offset = samples[0]
        if now - start >= SPEED_MIN_SPAN:
            transfer.speed_bps = max(0.0, (transfer.offset - start_offset) / (now - start))

    async def _emit_transfer_progress(
        self: MessagingBackend, transfer: FileTransfer, *, force: bool = False
    ) -> None:
        now = time.monotonic()
        terminal = transfer.state in TERMINAL
        last = self._transfer_progress_emit.get(transfer.id, 0.0)
        if not force and not terminal and (now - last) < C.PROGRESS_EMIT_INTERVAL:
            return
        self._transfer_progress_emit[transfer.id] = now
        if transfer.state == TransferState.TRANSFERRING:
            self._measure_speed(transfer, now)
        else:
            transfer.speed_bps = 0.0
            self._speed_samples.pop(transfer.id, None)
            self._speed_steps.pop(transfer.id, None)
        if terminal:
            self._transfer_progress_emit.pop(transfer.id, None)
        if terminal or force:
            self._journal_changed()
        if transfer.metadata.get("sync"):
            # Folder sync: no chat bubble; the sync engine places the file.
            if terminal and not self._is_outgoing(transfer):
                await self.sync_transfer_done(transfer, transfer.state == TransferState.COMPLETE)
            elif terminal:
                self._transfers.pop(transfer.id, None)
            return
        payload = transfer.to_dict()
        if self._on_transfer_progress:
            await self._on_transfer_progress(payload)
        await self._update_file_message(payload, notify=terminal or force)

    # ── Small senders ──

    async def _send_control(
        self: MessagingBackend, hash_id: str, kind: MessageType, data: dict[str, Any]
    ) -> bool:
        link = self.get_link(hash_id)
        if not link or not link.handshake_complete:
            return False
        try:
            packet = self._seal(link, kind, encode_payload(data))
            await self._send_raw(link.transport_peer_id, link.transport, packet)
        except (KeyError, OSError, RuntimeError, ConnectionError) as exc:
            log.debug("%s to %s not sent: %s", kind.name, hash_id[:8], exc)
            return False
        return True

    async def _send_reject(
        self: MessagingBackend, hash_id: str, tid: str, reason: str = "cancelled"
    ) -> bool:
        self._reject_sent_at[tid] = time.monotonic()
        return await self._send_control(
            hash_id, MessageType.FILE_REJECT, {"transfer_id": tid, "reason": reason}
        )

    async def _repeat_reject(self: MessagingBackend, hash_id: str, transfer: FileTransfer) -> None:
        """The peer still acts on a transfer we ended: tell it again (rate-limited)."""
        if time.monotonic() - self._reject_sent_at.get(transfer.id, 0.0) < REJECT_REPEAT:
            return
        reason = "failed" if transfer.state == TransferState.FAILED else "cancelled"
        await self._send_reject(hash_id, transfer.id, reason)

    # ── Starting a transfer ──

    def _new_outgoing(
        self: MessagingBackend,
        recipient_hash: str,
        path: Path,
        transport: str,
        filename: str | None,
    ) -> FileTransfer:
        transfer = FileTransfer.create(
            self._identity_for_transport(transport).hash_id, recipient_hash, path, transport
        )
        if filename:
            transfer.filename = safe_filename(filename)
        if Path(transfer.filename).suffix.lower() in _NO_COMPRESS:
            transfer.metadata["no_compress"] = True
        with contextlib.suppress(OSError):
            # A restart resumes the transfer only if the file is unchanged.
            transfer.metadata["mtime_ns"] = path.stat().st_mtime_ns
        self._transfers[transfer.id] = transfer
        self._journal_changed()
        return transfer

    async def offer_file(
        self: MessagingBackend,
        recipient_hash: str,
        path: Path,
        *,
        transport: str = "tcp",
        filename: str | None = None,
        sync: dict[str, Any] | None = None,
        group_id: str = "",
        lode_folder: bool = False,
    ) -> FileTransfer | None:
        link = self.get_link(recipient_hash)
        if not link or not link.handshake_complete:
            log.warning("No encrypted link to %s", recipient_hash[:8])
            return None
        # No hashing up front: the hash is computed while the file streams
        # and sent at the end, so a large file starts moving immediately.
        transfer = self._new_outgoing(recipient_hash, path, link.transport, filename)
        if sync:
            transfer.metadata["sync"] = sync
        if group_id:
            transfer.metadata["group_id"] = group_id  # (shown in that group's chat)
        if lode_folder:
            transfer.metadata["is_folder_lode"] = True  # (the offer says: unpack it)
        transfer.state = TransferState.OFFERED
        await self._send_file_offer(link, transfer)
        return transfer

    async def queue_file(
        self: MessagingBackend,
        recipient_hash: str,
        path: Path,
        *,
        transport: str = "tcp",
        filename: str | None = None,
        group_id: str = "",
        lode_folder: bool = False,
    ) -> FileTransfer:
        """Create an outgoing transfer for a contact with no session yet.

        It waits PAUSED (offset 0) and is offered by resume_transfer when the
        contact's session comes up."""
        transfer = self._new_outgoing(recipient_hash, path, transport, filename)
        if group_id:
            transfer.metadata["group_id"] = group_id
        if lode_folder:
            transfer.metadata["is_folder_lode"] = True
        transfer.state = TransferState.PAUSED
        log.info("Contact %s unreachable — file %s queued", recipient_hash[:8], transfer.id)
        return transfer

    async def _send_file_offer(
        self: MessagingBackend, link: PeerLink, transfer: FileTransfer
    ) -> None:
        _, tries = self._offer_sent_at.get(transfer.id, (0.0, 0))
        self._offer_sent_at[transfer.id] = (time.monotonic(), tries + 1)
        offer: dict[str, Any] = {
            "transfer_id": transfer.id, "filename": transfer.filename, "size": transfer.size,
        }
        if transfer.metadata.get("sync"):
            offer["sync"] = transfer.metadata["sync"]
        if transfer.metadata.get("group_id"):
            offer["group"] = transfer.metadata["group_id"]
        if transfer.metadata.get("is_folder_lode"):
            offer["folder"] = "lode"  # (a folder: unpack it, if you have Lode)
        packet = self._seal(link, MessageType.FILE_OFFER, encode_payload(offer))
        await self._send_raw(link.transport_peer_id, link.transport, packet)

    async def _check_stale_offers(self: MessagingBackend) -> None:
        """Periodic upkeep (ping loop).

        Offers nobody answered (lost with a dropping link) must not count as
        an active transfer forever: that would stop pings, dead-link detection
        and reconnects for the contact. Re-offer once, then queue the file
        again (PAUSED) so it is offered on the next link-up. Incoming files
        that stopped receiving data are paused for the same reason."""
        now = time.monotonic()
        for tid, (sent_at, tries) in list(self._offer_sent_at.items()):
            transfer = self._transfers.get(tid)
            if not transfer or transfer.state != TransferState.OFFERED:
                self._offer_sent_at.pop(tid, None)
                continue
            if now - sent_at < C.OFFER_TIMEOUT:
                continue
            link = self.get_link(transfer.recipient_hash)
            if tries < 2 and link and link.handshake_complete:
                log.info("File offer %s unanswered — offering again", tid)
                with contextlib.suppress(Exception):
                    await self._send_file_offer(link, transfer)
                continue
            log.info("File offer %s unanswered — queued until reconnect", tid)
            self._offer_sent_at.pop(tid, None)
            transfer.state = TransferState.PAUSED
            await self._emit_transfer_progress(transfer, force=True)
        for tid, rx in list(self._in.items()):
            transfer = self._transfers.get(tid)
            if (
                transfer
                and transfer.state in (TransferState.ACCEPTED, TransferState.TRANSFERRING)
                and now - rx.last_data > C.INCOMING_IDLE
            ):
                log.info("No data for %s in %.0f s — paused", transfer.filename, C.INCOMING_IDLE)
                transfer.state = TransferState.PAUSED
                await self._emit_transfer_progress(transfer, force=True)

    async def _pause_outgoing_for_peer(self: MessagingBackend, peer_hash: str) -> None:
        """Link to a contact went down: outgoing files not yet streaming wait
        for the next session (the send loop pauses streaming ones itself)."""
        own = self._own_hash_ids()
        for tid, transfer in list(self._transfers.items()):
            if transfer.recipient_hash != peer_hash or transfer.sender_hash not in own:
                continue
            if transfer.state in (TransferState.OFFERED, TransferState.ACCEPTED):
                self._offer_sent_at.pop(tid, None)
                transfer.state = TransferState.PAUSED
                await self._emit_transfer_progress(transfer, force=True)

    # ── Receiver: offer, data, completion ──

    async def _handle_file_offer(self: MessagingBackend, hash_id: str, body: bytes) -> None:
        data = decode_payload(body)
        try:
            transfer_id = normalize_transfer_id(str(data["transfer_id"]))
            size = int(data["size"])
            filename = str(data.get("filename") or "file")[:255]
        except (KeyError, ValueError, TypeError) as exc:
            log.warning("Invalid file offer from %s: %s", hash_id[:8], exc)
            return
        if size < 0 or size > 2**50:
            log.warning("Invalid file offer size from %s", hash_id[:8])
            return
        existing = self._transfers.get(transfer_id)
        if existing and existing.sender_hash != hash_id:
            log.warning("Transfer id collision from %s — offer ignored", hash_id[:8])
            return
        if not self.get_link(hash_id):
            return
        if existing:
            # Re-offer of a transfer we know (reconnect, lost answer).
            if existing.state == TransferState.COMPLETE:
                await self._send_control(
                    hash_id, MessageType.FILE_ACK,
                    {"transfer_id": transfer_id, "offset": existing.size, "ok": True},
                )
            elif existing.metadata.get("ask") and existing.state not in TERMINAL:
                await self._send_waiting(hash_id, transfer_id)  # (still waits for a tap)
            elif existing.state in TERMINAL:
                await self._send_reject(
                    hash_id, transfer_id,
                    "failed" if existing.state == TransferState.FAILED else "cancelled",
                )
            else:
                rx = self._in.get(transfer_id)
                await self._send_control(
                    hash_id, MessageType.FILE_ACCEPT,
                    {"transfer_id": transfer_id, "offset": rx.expected if rx else 0},
                )
            return
        pending = sum(
            1 for t in self._transfers.values()
            if t.sender_hash == hash_id and t.state not in TERMINAL and not self._is_outgoing(t)
        )
        if pending >= MAX_PENDING_INCOMING:
            # Unfinished files from one contact are capped: a flood of offers
            # can't fill memory, the disk's file table or the chat.
            log.warning("Too many unfinished files from %s — offer refused", hash_id[:8])
            await self._send_reject(hash_id, transfer_id, "busy")
            return
        free = _free_space(self.sync_free_space_dir(data.get("sync")) or self._transfer_dir)
        promised = sum(  # (bytes other unfinished downloads will still write)
            max(0, t.size - t.offset) for t in self._transfers.values()
            if t.state not in TERMINAL and not self._is_outgoing(t) and not t.metadata.get("ask")
        )
        if free < size + promised + 16 * MiB:
            log.warning("No room for %s (%d bytes) from %s", filename, size, hash_id[:8])
            await self._send_reject(hash_id, transfer_id, "no_space")
            return
        filename = safe_filename(filename).lstrip(".") or "file"
        sync_meta = data.get("sync")
        if sync_meta is not None:
            # Folder sync: only files we asked for, into the sync folder.
            target = self.sync_offer_target(hash_id, sync_meta, size)
            if target is None:
                await self._send_reject(hash_id, transfer_id)
                return
            dest = target
        else:
            dest = self._free_dest(filename)
        link = self.get_link(hash_id)
        assert link is not None
        ask = sync_meta is None and size > self.auto_download_limit(link.transport)
        transfer = FileTransfer(
            id=transfer_id,
            sender_hash=hash_id,
            recipient_hash=self._identity_for_transport(link.transport).hash_id,
            filename=filename,
            path=dest,
            size=size,
            sha256="",
            transport=link.transport,
            state=TransferState.OFFERED if ask else TransferState.ACCEPTED,
        )
        if sync_meta is not None:
            transfer.metadata["sync"] = sync_meta
        if sync_meta is None and data.get("folder") == "lode" and filename.endswith(".lode"):
            transfer.metadata["is_folder_lode"] = True
            transfer.metadata["is_folder_zip"] = True
            transfer.metadata["folder_name"] = filename[: -len(".lode")]
        group_id = self.file_group(hash_id, data.get("group"))
        if group_id and sync_meta is None:
            transfer.metadata["group_id"] = group_id  # sent to a group we share
        self._transfers[transfer_id] = transfer
        if ask:
            # Larger than "Download automatically up to": it waits until the
            # user taps Download (or cancels). The sender is told, so it waits too.
            transfer.metadata["ask"] = True
            log.info("%s (%d bytes) from %s waits for a tap to download",
                     filename, size, hash_id[:8])
            self._journal_changed()
            await self._send_waiting(hash_id, transfer_id)
        else:
            self._start_receiving(transfer, dest)
            await self._send_control(
                hash_id, MessageType.FILE_ACCEPT, {"transfer_id": transfer_id, "offset": 0}
            )
        if sync_meta is not None:
            return  # no chat bubble for sync files
        if self._on_file_offer:
            await self._on_file_offer(transfer.to_dict())
        await self._append_file_message(
            sender_hash=hash_id,
            recipient_hash=transfer.recipient_hash,
            transport=link.transport,
            transfer=transfer.to_dict(),
            direction="in",
        )

    def auto_download_limit(self: MessagingBackend, transport: str) -> int:
        """Incoming files up to this many bytes download by themselves; larger
        ones wait for a tap (settings: "Download automatically up to")."""
        mb = getattr(self.config, "auto_download_mb", AUTO_DOWNLOAD_ANY)
        if transport == "serial":
            mb = min(mb, getattr(self.config, "auto_download_radio_mb", mb))
        return int(mb) * MiB

    def _start_receiving(self: MessagingBackend, transfer: FileTransfer, dest: Path) -> None:
        sync = transfer.metadata.get("sync") is not None
        # The bytes go to a hidden partial file until verified (sync files have
        # their own partial files already): nothing half-received or damaged
        # ever shows under the real name.
        part = dest if sync else part_path(dest)
        transfer.path = dest
        self._incoming_paths[transfer.id] = part
        self._in[transfer.id] = _Incoming(path=part)
        with contextlib.suppress(OSError):
            part.touch(exist_ok=True)  # (reserves the name for concurrent offers)
        self._journal_changed()

    async def _send_waiting(self: MessagingBackend, hash_id: str, transfer_id: str) -> None:
        # An ack at offset 0 marked "waiting": the sender stops offering it
        # again and shows that the receiver has to tap Download (versions
        # without this ignore an ack for a file they aren't sending yet).
        await self._send_control(
            hash_id, MessageType.FILE_ACK,
            {"transfer_id": transfer_id, "offset": 0, "waiting": True},
        )

    async def download_transfer(self: MessagingBackend, transfer_id: str) -> bool:
        """The user tapped Download on a file that waited for it."""
        try:
            tid = normalize_transfer_id(transfer_id)
        except ValueError:
            return False
        transfer = self._transfers.get(tid)
        if (
            not transfer or self._is_outgoing(transfer) or transfer.state in TERMINAL
            or not transfer.metadata.pop("ask", None)
        ):
            return False
        self._start_receiving(transfer, self._free_dest(transfer.filename))
        transfer.state = TransferState.ACCEPTED
        sent = await self._send_control(
            transfer.sender_hash, MessageType.FILE_ACCEPT, {"transfer_id": tid, "offset": 0}
        )
        if not sent:
            transfer.state = TransferState.PAUSED  # starts when the sender is back
        await self._emit_transfer_progress(transfer, force=True)
        log.info("Downloading %s (tapped)", transfer.filename)
        return True

    async def _handle_file_chunk(
        self: MessagingBackend, hash_id: str, body: bytes, *, compressed: bool = False
    ) -> None:
        """One decrypted chunk of an *incoming* transfer from its sender."""
        try:
            tid, offset, data = unpack_file_chunk(body)
        except ValueError as exc:
            log.warning("Malformed file chunk from %s: %s", hash_id[:8], exc)
            return
        transfer = self._transfers.get(tid)
        if not transfer or transfer.sender_hash != hash_id:
            log.debug("Unexpected chunk for transfer %s from %s", tid, hash_id[:8])
            return
        if transfer.state in TERMINAL:
            if transfer.state != TransferState.COMPLETE:
                await self._repeat_reject(hash_id, transfer)
            return
        rx = self._in.get(tid)
        if rx is None or rx.closed:
            return
        if offset >= transfer.size or offset < 0:
            log.warning("Chunk outside file bounds for %s from %s", tid, hash_id[:8])
            return
        limit = min(MAX_CHUNK, transfer.size - offset)
        if compressed:
            try:
                data = zstd.ZstdDecompressor().decompress(data, max_output_size=limit)
            except zstd.ZstdError as exc:
                log.warning("File chunk decompress failed for %s: %s", tid, exc)
                return
        if not data or len(data) > limit:
            log.warning("Chunk outside file bounds for %s from %s", tid, hash_id[:8])
            return
        rx.last_data = time.monotonic()
        if transfer.state != TransferState.TRANSFERRING:
            transfer.state = TransferState.TRANSFERRING
        end = offset + len(data)
        if end <= rx.expected or offset in rx.ahead:
            # A resend of what we have: our confirmations were lost (path
            # change, re-key). Confirm again so the sender moves on.
            if time.monotonic() - rx.acked_at >= ACK_INTERVAL:
                await self._rx_ack(transfer, rx)
            return
        if offset < rx.expected:
            data, offset = data[rx.expected - offset:], rx.expected  # overlaps what we have
        if offset > rx.expected:
            if (
                rx.ahead_bytes + rx.queued_bytes + len(data) > RX_BUFFER_MAX
                or len(rx.ahead) >= RX_AHEAD_ENTRIES
                or self._rx_buffered() + len(data) > RX_BUFFER_TOTAL
            ):
                return  # the sender resends it once the gap is filled
            rx.ahead[offset] = data
            rx.ahead_bytes += len(data)
            return
        self._rx_append(rx, data)
        self._rx_take_ahead(rx)
        if rx.writer is None or rx.writer.done():
            rx.writer = asyncio.create_task(self._rx_write_loop(transfer, rx))

    def _rx_buffered(self: MessagingBackend) -> int:
        return sum(r.ahead_bytes + r.queued_bytes for r in self._in.values())

    def _rx_append(self: MessagingBackend, rx: _Incoming, data: bytes) -> None:
        rx.queue.append(data)
        rx.queued_bytes += len(data)
        rx.expected += len(data)

    def _rx_take_ahead(self: MessagingBackend, rx: _Incoming) -> None:
        """Move early chunks that now follow on into the write queue."""
        while rx.ahead:
            block = rx.ahead.pop(rx.expected, None)
            if block is not None:
                rx.ahead_bytes -= len(block)
                self._rx_append(rx, block)
                continue
            # Drop what is now behind us (resent with a different chunk size
            # after a path change); keep the part of a block that is still new.
            stale = [k for k in rx.ahead if k < rx.expected]
            if not stale:
                return
            for k in stale:
                block = rx.ahead.pop(k)
                rx.ahead_bytes -= len(block)
                tail = k + len(block) - rx.expected
                if tail > 0 and rx.expected not in rx.ahead:
                    rx.ahead[rx.expected] = block[-tail:]
                    rx.ahead_bytes += tail

    async def _rx_write_loop(self: MessagingBackend, transfer: FileTransfer, rx: _Incoming) -> None:
        try:
            while rx.queue and not rx.closed:
                blocks, rx.queue = rx.queue, []
                count = sum(len(b) for b in blocks)
                await asyncio.to_thread(_write_blocks, rx, blocks)
                rx.queued_bytes -= count
                rx.written += count
                transfer.offset = rx.written
                await self._rx_progress(transfer, rx)
            if not rx.closed and rx.sha256 and rx.written >= transfer.size:
                await self._rx_finalize(transfer, rx)  # hash arrived while writing
        except OSError as exc:
            log.warning("Writing %s failed: %s", transfer.filename, exc)
            if transfer.state not in TERMINAL:
                transfer.state = TransferState.FAILED
                await self._rx_close(rx, delete=True, wait=False)
                await self._send_reject(
                    transfer.sender_hash, transfer.id,
                    "no_space" if exc.errno == 28 else "failed",
                )
                await self._emit_transfer_progress(transfer, force=True)

    async def _rx_progress(self: MessagingBackend, transfer: FileTransfer, rx: _Incoming) -> None:
        if rx.written >= transfer.size and rx.sha256:
            await self._rx_finalize(transfer, rx)
            return
        if (
            rx.written >= transfer.size
            or rx.written - rx.acked >= ACK_BYTES
            or time.monotonic() - rx.acked_at >= ACK_INTERVAL
        ):
            await self._rx_ack(transfer, rx)
        elif rx.ack_task is None or rx.ack_task.done():
            # Confirm the rest shortly: the sender may be waiting on exactly
            # these bytes (its window is full).
            rx.ack_task = asyncio.create_task(self._rx_ack(transfer, rx, delay=ACK_INTERVAL))
        await self._emit_transfer_progress(transfer)

    async def _rx_ack(
        self: MessagingBackend, transfer: FileTransfer, rx: _Incoming, *, delay: float = 0.0
    ) -> None:
        if delay:
            await asyncio.sleep(delay)
            if rx.closed or rx.written <= rx.acked:
                return
        rx.acked, rx.acked_at = rx.written, time.monotonic()
        await self._send_control(
            transfer.sender_hash, MessageType.FILE_ACK,
            {"transfer_id": transfer.id, "offset": rx.written},
        )

    async def _rx_finalize(self: MessagingBackend, transfer: FileTransfer, rx: _Incoming) -> None:
        """All bytes written and the sender's hash known: verify, then tell the sender."""
        if rx.closed:
            return
        rx.closed = True  # set before any await: finalize runs once
        self._in.pop(transfer.id, None)
        try:
            await asyncio.to_thread(_finish_file, rx)
            ok = hmac.compare_digest(rx.hasher.hexdigest(), rx.sha256)
        except OSError as exc:
            log.warning("Finishing %s failed: %s", transfer.filename, exc)
            ok = False
        if transfer.state in TERMINAL:
            return  # cancelled meanwhile
        transfer.offset = transfer.size
        if ok and not transfer.metadata.get("sync"):
            try:
                final = await asyncio.to_thread(_place_verified, rx.path, transfer.path)
                transfer.path = final
                self._incoming_paths[transfer.id] = final
            except OSError as exc:
                log.warning("Moving %s into place failed: %s", transfer.filename, exc)
                ok = False
        if ok:
            transfer.sha256 = rx.sha256
            transfer.state = TransferState.COMPLETE
            log.info("Transfer complete: %s", transfer.filename)
            self._mark_transfer_cooldown(transfer.sender_hash, transfer.recipient_hash)
            self._journal_changed()  # (remembered across a restart)
        else:
            transfer.state = TransferState.FAILED
            log.error("SHA256 mismatch for %s — discarded", transfer.filename)
            with contextlib.suppress(OSError):
                rx.path.unlink(missing_ok=True)
        await self._send_control(
            transfer.sender_hash, MessageType.FILE_ACK,
            {"transfer_id": transfer.id, "offset": transfer.size, "ok": ok},
        )
        await self._emit_transfer_progress(transfer, force=True)
        if ok and self._on_transfer_complete and not transfer.metadata.get("sync"):
            await self._on_transfer_complete(transfer.to_dict())
        if ok and transfer.metadata.get("is_folder_lode"):
            await self._unpack_lode_folder(transfer)

    async def _unpack_lode_folder(self: MessagingBackend, transfer: FileTransfer) -> None:
        """A folder that came as a Lode archive: unpacked next to it (Lode
        checks every byte as it does), then the archive is removed. Without
        Lode here, the .lode file stays as it is."""
        from airgap.utils import lode

        lode_cmd = lode.find_lode()
        archive = transfer.path
        if not lode_cmd or not archive.is_file():
            return
        try:
            made = await lode.extract_archive(lode_cmd, archive, archive.parent)
        except (lode.LodeError, OSError) as exc:
            log.warning("Unpacking %s failed: %s (the .lode file is kept)", archive.name, exc)
            transfer.metadata["unpack_failed"] = True
        else:
            log.info("Unpacked %s into %s", archive.name, ", ".join(p.name for p in made))
            transfer.metadata["unpacked_to"] = str(made[0]) if made else str(archive.parent)
            with contextlib.suppress(OSError):
                archive.unlink()
        self._journal_changed()
        await self._update_file_message(transfer.to_dict())
        await self._emit_transfer_progress(transfer, force=True)

    async def _rx_close(
        self: MessagingBackend, rx: _Incoming, *, delete: bool, wait: bool = True
    ) -> None:
        rx.closed = True
        rx.queue.clear()
        rx.ahead.clear()
        rx.queued_bytes = rx.ahead_bytes = 0
        writer = rx.writer
        if wait and writer and not writer.done() and writer is not asyncio.current_task():
            with contextlib.suppress(Exception):
                await writer
        with contextlib.suppress(OSError):
            await asyncio.to_thread(_close_file, rx, sync=False)
        if delete:
            with contextlib.suppress(OSError):
                rx.path.unlink(missing_ok=True)
        for tid, other in list(self._in.items()):
            if other is rx:
                self._in.pop(tid, None)

    async def _handle_file_complete(self: MessagingBackend, hash_id: str, body: bytes) -> None:
        data = decode_payload(body)
        try:
            tid = normalize_transfer_id(str(data["transfer_id"]))
        except (KeyError, ValueError):
            return
        transfer = self._transfers.get(tid)
        if not transfer or transfer.sender_hash != hash_id or self._is_outgoing(transfer):
            return
        if transfer.state == TransferState.COMPLETE:
            await self._send_control(
                hash_id, MessageType.FILE_ACK,
                {"transfer_id": tid, "offset": transfer.size, "ok": True},
            )
            return
        if transfer.state in TERMINAL:
            await self._repeat_reject(hash_id, transfer)
            return
        rx = self._in.get(tid)
        sha = str(data.get("sha256", "")).lower()
        if rx is None or not _valid_sha(sha):
            return
        rx.sha256 = sha
        if rx.written >= transfer.size and (rx.writer is None or rx.writer.done()):
            await self._rx_finalize(transfer, rx)

    async def _recover_incoming_transfers_for_peer(self: MessagingBackend, peer_hash: str) -> None:
        """The sender's link dropped: incoming files wait for it (PAUSED)."""
        for transfer in list(self._transfers.values()):
            if transfer.sender_hash != peer_hash or transfer.state not in ACTIVE:
                continue
            if self._is_outgoing(transfer) or transfer.metadata.get("ask"):
                continue
            transfer.state = TransferState.PAUSED
            await self._emit_transfer_progress(transfer, force=True)
            log.info(
                "Incoming transfer paused after disconnect: %s (%d/%d bytes)",
                transfer.filename, transfer.offset, transfer.size,
            )

    # ── Sender: accept, acks, the send loop ──

    async def _handle_file_accept(self: MessagingBackend, hash_id: str, body: bytes) -> None:
        data = decode_payload(body)
        try:
            tid = normalize_transfer_id(str(data["transfer_id"]))
            offset = int(data.get("offset", 0))
        except (KeyError, ValueError, TypeError) as exc:
            log.warning("Invalid file accept from %s: %s", hash_id[:8], exc)
            return
        transfer = self._transfers.get(tid)
        if not transfer or transfer.recipient_hash != hash_id or not self._is_outgoing(transfer):
            return
        if transfer.state in (TransferState.CANCELLED, TransferState.FAILED):
            await self._repeat_reject(hash_id, transfer)
            return
        if transfer.state in TERMINAL:
            return
        offset = max(0, min(offset, transfer.size))
        out = self._out.setdefault(tid, _Outgoing())
        # The receiver's offset is authoritative: it is what it has.
        out.acked = out.next = offset
        out.progress_at = time.monotonic()
        out.stalls = 0
        out.complete_sent = False
        transfer.offset = offset
        self._offer_sent_at.pop(tid, None)
        transfer.metadata.pop("waiting", None)
        transfer.state = TransferState.TRANSFERRING
        task = self._transfer_tasks.get(tid)
        if task and not task.done():
            out.wake.set()
            return
        await self._emit_transfer_progress(transfer, force=True)
        self._transfer_tasks[tid] = asyncio.create_task(self._send_file_chunks(hash_id, transfer))

    async def _handle_file_ack(self: MessagingBackend, hash_id: str, body: bytes) -> None:
        data = decode_payload(body)
        try:
            tid = normalize_transfer_id(str(data["transfer_id"]))
            offset = int(data.get("offset", 0))
        except (KeyError, ValueError, TypeError):
            return
        transfer = self._transfers.get(tid)
        if not transfer or transfer.recipient_hash != hash_id or not self._is_outgoing(transfer):
            return
        if transfer.state in (TransferState.CANCELLED, TransferState.FAILED):
            await self._repeat_reject(hash_id, transfer)
            return
        if data.get("waiting") and transfer.state == TransferState.OFFERED:
            self._offer_sent_at.pop(tid, None)  # (not unanswered: no re-offer, no pause)
            if not transfer.metadata.get("waiting"):
                transfer.metadata["waiting"] = True
                await self._emit_transfer_progress(transfer, force=True)
            return
        out = self._out.get(tid)
        if transfer.state in TERMINAL or out is None:
            return
        offset = max(0, min(offset, transfer.size))
        if offset > out.acked:
            out.acked = offset
            out.progress_at = time.monotonic()
            out.stalls = 0
            transfer.offset = offset
        out.next = max(out.next, out.acked)
        if "ok" in data and offset >= transfer.size:
            out.result = bool(data.get("ok"))
        out.wake.set()
        if transfer.state == TransferState.TRANSFERRING:
            await self._emit_transfer_progress(transfer)

    async def _handle_file_resume(self: MessagingBackend, hash_id: str, body: bytes) -> None:
        """FILE_RESUME after a reconnect.

        To the sender it means "continue from my offset" (same as an accept).
        To the receiver it means "the sender is back": answer with our own
        offset, which is authoritative, and the sender restarts.
        """
        data = decode_payload(body)
        try:
            tid = normalize_transfer_id(str(data.get("transfer_id", "")))
        except ValueError:
            return
        transfer = self._transfers.get(tid)
        if transfer and transfer.sender_hash == hash_id and not self._is_outgoing(transfer):
            if transfer.state not in TERMINAL:
                await self.resume_transfer(tid)
            return
        if transfer is None:
            # We don't have it any more (e.g. "Keep messages: until restart"):
            # the receiver must not wait for it forever.
            await self._send_control(
                hash_id, MessageType.FILE_REJECT, {"transfer_id": tid, "reason": "failed"}
            )
            return
        await self._handle_file_accept(hash_id, body)

    async def _await_link(
        self: MessagingBackend, hash_id: str, transfer: FileTransfer
    ) -> PeerLink | None:
        deadline = time.monotonic() + LINK_WAIT
        while time.monotonic() < deadline:
            if transfer.state == TransferState.CANCELLED:
                return None
            link = self.data_link(hash_id)  # (never over Tor: it only rings the bell)
            if link:
                return link
            await asyncio.sleep(0.25)
        return None

    def _prep_chunk(
        self: MessagingBackend,
        fh: BinaryIO,
        out: _Outgoing,
        transfer: FileTransfer,
        offset: int,
        length: int,
        level: int,
        nonce: bytes,
        aes: Any,
        framed: bool,
    ) -> tuple[bytes, int]:
        """Worker thread: read, hash, maybe compress, encrypt (and frame) one chunk."""
        self._hash_up_to(fh, out, offset)  # (resumed: hash what they already have)
        fh.seek(offset)
        data = fh.read(length)
        if not data:
            raise OSError("file shrank while sending")
        if offset <= out.hashed < offset + len(data):
            # Hash only the bytes not hashed yet: a resend after a rewind (path
            # change, the receiver's offset) can start before what was hashed
            # and, with a larger chunk on the new path, reach past it.
            out.hasher.update(data[out.hashed - offset:])
            out.hashed = offset + len(data)
        payload, flags = data, 0
        if level and out.compress and len(data) >= 4096:
            if out.skip:
                out.skip -= 1
            else:
                if out.cctx is None or out.level != level:
                    out.cctx, out.level = zstd.ZstdCompressor(level=level), level
                packed = out.cctx.compress(data)
                if len(packed) < len(data) * 0.92:
                    payload, flags = packed, Flags.COMPRESSED
                else:
                    out.skip = 16  # incompressible here: don't keep trying every chunk
        flags |= Flags.ENCRYPTED | Flags.E2EE
        body = pack_file_chunk(transfer.id, offset, payload)
        sealed = nonce + aes.encrypt(nonce, body, header_aad(MessageType.FILE_CHUNK, flags))
        packet = build_header(MessageType.FILE_CHUNK, flags=flags, body=sealed)
        return (pack_frame(packet) if framed else packet), len(data)

    @staticmethod
    def _hash_up_to(fh: BinaryIO, out: _Outgoing, end: int) -> None:
        """Worker thread: feed the file to the hasher up to byte ``end``."""
        if out.hashed >= end:
            return
        fh.seek(out.hashed)
        while out.hashed < end:
            block = fh.read(min(MiB, end - out.hashed))
            if not block:
                raise OSError("file shrank while sending")
            out.hasher.update(block)
            out.hashed += len(block)

    async def _send_file_chunks(
        self: MessagingBackend, hash_id: str, transfer: FileTransfer
    ) -> None:
        out = self._out.setdefault(transfer.id, _Outgoing())
        out.link_origin = out.acked
        if self.serial_transport is not None:
            self.serial_transport.forget_bulk(transfer.id)
        out.compress = not transfer.metadata.get("no_compress")
        fh: BinaryIO | None = None
        path_key: tuple[str, int] | None = None
        try:
            fh = await asyncio.to_thread(open, transfer.path, "rb")
            while True:
                if transfer.state == TransferState.CANCELLED:
                    return
                if out.result is not None:
                    break
                link = self.data_link(hash_id)
                if not link:
                    link = await self._await_link(hash_id, transfer)
                    if link is None:
                        if transfer.state != TransferState.CANCELLED:
                            log.warning(
                                "Link lost during transfer %s at %d/%d — paused",
                                transfer.id, out.acked, transfer.size,
                            )
                            transfer.state = TransferState.PAUSED
                            await self._emit_transfer_progress(transfer, force=True)
                        return
                key = (link.transport_peer_id, link.crypto.epoch)
                if key != path_key:
                    if path_key is not None:
                        out.next = out.acked  # new path or keys: in-flight data is gone
                        out.complete_sent = False
                        self._drop_queued_chunks(transfer.id)
                    path_key = key
                if out.rewind:
                    out.rewind = False
                    out.next = out.acked
                    self._drop_queued_chunks(transfer.id)
                params = self._path_params(link)
                if out.next < transfer.size and out.next - out.acked < params.window:
                    length = min(params.chunk, transfer.size - out.next)
                    nonce, aes = link.crypto.reserve()
                    link.crypto.count(length)  # (towards the re-key byte limit)
                    framed = link.transport == "tcp"
                    frame, sent = await asyncio.to_thread(
                        self._prep_chunk, fh, out, transfer, out.next, length,
                        params.level, nonce, aes, framed,
                    )
                    if transfer.state == TransferState.CANCELLED:
                        return
                    try:
                        if framed and self.tcp_transport:
                            await self.tcp_transport.send_framed(link.transport_peer_id, frame)
                        elif link.transport == "serial" and self.serial_transport:
                            # Behind chat, confirmations and calls on the radio.
                            await self.serial_transport.send_bulk(
                                link.transport_peer_id, frame, tag=transfer.id
                            )
                        else:
                            await self._send_raw(link.transport_peer_id, link.transport, frame)
                    except (KeyError, OSError, ConnectionError) as exc:
                        log.debug("Chunk send to %s failed: %s", hash_id[:8], exc)
                        out.next = out.acked
                        await asyncio.sleep(0.2)
                        continue
                    out.next += sent
                    if params.delay:
                        await asyncio.sleep(params.delay)
                    continue
                if out.next >= transfer.size and out.hashed < transfer.size:
                    # The receiver has it all (its offset moved us here) but
                    # part of the file wasn't read yet: hash the rest from disk.
                    await asyncio.to_thread(self._hash_up_to, fh, out, transfer.size)
                now = time.monotonic()
                all_sent = out.next >= transfer.size and out.hashed >= transfer.size
                if all_sent and not out.complete_sent:
                    transfer.sha256 = out.hasher.hexdigest()
                    out.complete_sent = await self._send_control(
                        hash_id, MessageType.FILE_COMPLETE,
                        {"transfer_id": transfer.id, "sha256": transfer.sha256},
                    )
                out.wake.clear()
                wait = params.stall - (now - out.progress_at)
                if wait > 0:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(out.wake.wait(), timeout=wait)
                    continue
                # Nothing confirmed for a while: resend from the last confirmed byte.
                out.stalls += 1
                out.progress_at = now
                out.next = out.acked
                out.complete_sent = False
                self._drop_queued_chunks(transfer.id)
                if out.stalls >= 3:
                    log.warning(
                        "No answer from %s for %s — reconnecting", hash_id[:8], transfer.filename
                    )
                    transfer.state = TransferState.PAUSED
                    await self._emit_transfer_progress(transfer, force=True)
                    await self._teardown_link(hash_id)
                    self._schedule_reconnect(hash_id)
                    return
                log.info("Transfer %s stalled at %d — resending", transfer.id, out.acked)

            if out.result:
                transfer.state = TransferState.COMPLETE
                transfer.offset = transfer.size
                log.info("Transfer complete: %s", transfer.filename)
                self._mark_transfer_cooldown(hash_id, transfer.recipient_hash)
                self._journal_changed()  # (remembered across a restart)
                await self._emit_transfer_progress(transfer, force=True)
                if self._on_transfer_complete and not transfer.metadata.get("sync"):
                    await self._on_transfer_complete(transfer.to_dict())
            else:
                log.warning("%s arrived damaged at %s", transfer.filename, hash_id[:8])
                transfer.state = TransferState.FAILED
                await self._emit_transfer_progress(transfer, force=True)
        except asyncio.CancelledError:
            # Only shutdown cancels a running transfer (a cancel or reject
            # sets the final state first): it resumes after the restart.
            if transfer.state not in TERMINAL:
                transfer.state = TransferState.PAUSED
            raise
        except Exception as exc:
            log.warning("Transfer failed for %s: %s", transfer.filename, exc)
            transfer.state = TransferState.FAILED
            await self._repeat_reject(hash_id, transfer)
            await self._emit_transfer_progress(transfer, force=True)
        finally:
            if fh is not None:
                with contextlib.suppress(OSError):
                    fh.close()
            if self._transfer_tasks.get(transfer.id) is asyncio.current_task():
                self._transfer_tasks.pop(transfer.id, None)
            if transfer.state != TransferState.COMPLETE:
                self._drop_queued_chunks(transfer.id)  # (paused, cancelled, failed)
            if transfer.state in TERMINAL:
                self._out.pop(transfer.id, None)
                self._cleanup_temp_zip(transfer)

    # ── Resume, cancel ──

    async def resume_transfer(self: MessagingBackend, transfer_id: str) -> bool:
        try:
            tid = normalize_transfer_id(transfer_id)
        except ValueError:
            return False
        transfer = self._transfers.get(tid)
        if not transfer or transfer.state in TERMINAL:
            return False
        peer_hash = self._peer_hash_for_transfer(transfer)
        link = self.data_link(peer_hash)
        if not link:
            return False
        if self._is_outgoing(transfer):
            # Re-send the full offer: the receiver may never have got it (file
            # queued while offline, or the link dropped right after offering).
            # A receiver that already knows the transfer answers with its
            # offset, so this also resumes a partial transfer.
            if transfer.state == TransferState.PAUSED:
                transfer.state = TransferState.OFFERED
            transfer.metadata.pop("waiting", None)  # (said again if it still waits)
            await self._send_file_offer(link, transfer)
            await self._emit_transfer_progress(transfer, force=True)
            return True
        rx = self._in.get(tid)
        offset = rx.expected if rx else 0
        # The sender restarts from this offset when it answers (accept).
        return await self._send_control(
            peer_hash, MessageType.FILE_RESUME, {"transfer_id": tid, "offset": offset}
        )

    async def _resume_paused_transfers_for_peer(self: MessagingBackend, peer_hash: str) -> None:
        for tid, transfer in list(self._transfers.items()):
            if self._peer_hash_for_transfer(transfer) != peer_hash:
                continue
            if transfer.metadata.get("reject_unsent") and transfer.state in TERMINAL:
                # Ended while the contact was away: tell them now.
                reason = "failed" if transfer.state == TransferState.FAILED else "cancelled"
                if await self._send_reject(peer_hash, tid, reason):
                    transfer.metadata.pop("reject_unsent", None)
                    self._journal_changed()
                continue
            moving = transfer.state in (TransferState.ACCEPTED, TransferState.TRANSFERRING)
            if moving and self._is_outgoing(transfer):
                # A new path (radio -> Wi-Fi, a reconnect): don't wait out the old
                # path's stall timer, go on at once (the receiver says from where).
                out = self._out.get(tid)
                if out is not None:
                    out.rewind = True
                    out.progress_at = time.monotonic()
                    out.wake.set()
                continue
            if moving and tid in self._in:
                # What we have is authoritative: whatever was in flight on the
                # old path is gone, and acks may have been lost with it.
                with contextlib.suppress(Exception):
                    await self.resume_transfer(tid)
                continue
            if transfer.state != TransferState.PAUSED:
                continue
            try:
                await self.resume_transfer(tid)
            except Exception as exc:  # noqa: BLE001 - one bad transfer must not stop the rest
                log.warning("Resume failed for %s after reconnect: %s", tid, exc)

    async def cancel_transfer(self: MessagingBackend, transfer_id: str) -> bool:
        try:
            tid = normalize_transfer_id(transfer_id)
        except ValueError:
            return False
        transfer = self._transfers.get(tid)
        if not transfer or transfer.state in TERMINAL:
            return False
        transfer.state = TransferState.CANCELLED
        transfer.metadata.pop("ask", None)
        transfer.metadata.pop("waiting", None)
        self._offer_sent_at.pop(tid, None)
        await self._stop_transfer_work(transfer)
        peer_hash = self._peer_hash_for_transfer(transfer)
        if not await self._send_reject(peer_hash, tid):
            transfer.metadata["reject_unsent"] = True
        await self._emit_transfer_progress(transfer, force=True)
        log.info("Transfer cancelled: %s", transfer.filename)
        return True

    def _drop_queued_chunks(self: MessagingBackend, transfer_id: str) -> None:
        """File data still queued on the radio for this transfer is no longer
        wanted (cancelled, paused, or about to be resent from an earlier byte):
        drop it, so it doesn't hold up the link for minutes."""
        if self.serial_transport is not None:
            dropped = self.serial_transport.cancel_bulk(transfer_id)
            if dropped:
                log.debug("Dropped %d queued radio pieces of %s", dropped, transfer_id)
        out = self._out.get(transfer_id)
        if out is not None:
            out.link_origin = out.acked  # (the link counts its confirmations afresh)

    def _live_offset(self: MessagingBackend, transfer: FileTransfer) -> None:
        """Over the radio a file piece is confirmed only once it's complete
        (seconds of radio time): between confirmations, show what the radio
        link has already confirmed of it, so progress and speed move live."""
        out = self._out.get(transfer.id)
        if out is None or self.serial_transport is None or not self._is_outgoing(transfer):
            return
        delivered = self.serial_transport.bulk_delivered(transfer.id)
        if delivered:
            live = min(out.next, transfer.size, out.link_origin + delivered)
            transfer.offset = max(transfer.offset, out.acked, live)

    async def _stop_transfer_work(self: MessagingBackend, transfer: FileTransfer) -> None:
        """Stop the send loop or the writer; delete an unfinished download."""
        self._drop_queued_chunks(transfer.id)
        task = self._transfer_tasks.pop(transfer.id, None)
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._out.pop(transfer.id, None)
        rx = self._in.get(transfer.id)
        if rx is not None:
            await self._rx_close(rx, delete=True)
        elif not self._is_outgoing(transfer):
            path = self._incoming_paths.get(transfer.id)
            if path and transfer.state != TransferState.COMPLETE:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
        self._cleanup_temp_zip(transfer)

    async def _handle_file_reject(self: MessagingBackend, hash_id: str, body: bytes) -> None:
        data = decode_payload(body)
        try:
            tid = normalize_transfer_id(str(data.get("transfer_id", "")))
        except ValueError:
            return
        transfer = self._transfers.get(tid)
        if not transfer or self._peer_hash_for_transfer(transfer) != hash_id:
            return
        if transfer.state in TERMINAL:
            return
        reason = str(data.get("reason", ""))
        if reason in ("failed", "no_space", "not_verified"):
            transfer.state = TransferState.FAILED
            transfer.metadata["reason"] = reason
        else:
            transfer.state = TransferState.CANCELLED
        self._offer_sent_at.pop(tid, None)
        self._reject_sent_at[tid] = time.monotonic()  # no echo back
        await self._stop_transfer_work(transfer)
        log.info(
            "Transfer %s ended by %s (%s)", transfer.filename, hash_id[:8], reason or "cancelled"
        )
        await self._emit_transfer_progress(transfer, force=True)

    def _cleanup_temp_zip(self: MessagingBackend, transfer: FileTransfer) -> None:
        temp_zip = transfer.metadata.pop("temp_zip_path", None)
        if temp_zip:
            with contextlib.suppress(OSError):
                Path(temp_zip).unlink(missing_ok=True)
