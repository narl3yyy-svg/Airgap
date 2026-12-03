"""On-disk chat history (``messages.json`` in the data dir, encrypted at rest)."""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path
from typing import Any

from airgap.core.messaging.models import ChatMessage
from airgap.utils.jsonstore import load_json, save_json
from airgap.utils.logging import get_logger
from airgap.utils.platform import data_dir

log = get_logger(__name__)

MAX_STORED_MESSAGES = 20_000


class MessageStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (data_dir() / "messages.json")
        # Writes can come from a worker thread (see snapshot/write): one at a
        # time, and an older snapshot never replaces a newer one.
        self._lock = threading.Lock()
        self._seq = 0  # the newest snapshot handed out
        self._written = 0  # the newest snapshot on disk (or cleared)

    def load(self) -> list[ChatMessage]:
        raw = load_json(self.path, {})
        messages: list[ChatMessage] = []
        for item in raw.get("messages", []) if isinstance(raw, dict) else []:
            msg = ChatMessage.from_dict(item)
            if msg:
                messages.append(msg)
        return messages[-MAX_STORED_MESSAGES:]

    def snapshot(self, messages: list[ChatMessage]) -> tuple[int, list[dict[str, Any]]]:
        """On the event loop: the messages as plain data (each one's metadata
        copied, so a thread can encode them while the loop changes them)."""
        out = []
        for m in messages[-MAX_STORED_MESSAGES:]:
            d = m.to_dict()
            d["metadata"] = dict(m.metadata)
            out.append(d)
        with self._lock:
            self._seq += 1
            return self._seq, out

    def write(self, seq: int, items: list[dict[str, Any]]) -> None:
        """Encode, seal and write a snapshot (safe in a worker thread)."""
        with self._lock:
            if seq <= self._written:
                return  # a newer one is on disk already
            save_json(self.path, {"version": 1, "messages": items})
            self._written = seq

    def save(self, messages: list[ChatMessage]) -> None:
        self.write(*self.snapshot(messages))

    def clear(self) -> None:
        with self._lock:
            self._written = self._seq = self._seq + 1  # (a write in flight is dropped)
            with contextlib.suppress(OSError):
                self.path.unlink(missing_ok=True)
