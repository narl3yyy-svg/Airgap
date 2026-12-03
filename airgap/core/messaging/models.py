"""Domain models for messages and transfers."""

from __future__ import annotations

import sys
import time
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class TransferState(StrEnum):
    PENDING = "pending"
    OFFERED = "offered"
    ACCEPTED = "accepted"
    TRANSFERRING = "transferring"
    COMPLETE = "complete"
    REJECTED = "rejected"
    FAILED = "failed"
    PAUSED = "paused"
    CANCELLED = "cancelled"


@dataclass(slots=True)
class ChatMessage:
    id: str
    sender_hash: str
    recipient_hash: str
    text: str
    transport: str
    timestamp: float = field(default_factory=time.time)
    status: str = "sent"  # pending | sent | delivered | not_trusted | failed
    msg_type: str = "text"
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Thousands of messages repeat the same few contact ids and words:
        # one shared copy of each (a loaded history had its own copy in every
        # message). With slots: about half the memory per message.
        self.sender_hash = sys.intern(self.sender_hash)
        self.recipient_hash = sys.intern(self.recipient_hash)
        self.transport = sys.intern(self.transport)
        self.status = sys.intern(self.status)
        self.msg_type = sys.intern(self.msg_type)

    @classmethod
    def create(
        cls,
        sender_hash: str,
        recipient_hash: str,
        text: str,
        transport: str,
        *,
        msg_type: str = "text",
        metadata: dict[str, Any] | None = None,
    ) -> ChatMessage:
        return cls(
            id=str(uuid.uuid4()),
            sender_hash=sender_hash,
            recipient_hash=recipient_hash,
            text=text,
            transport=transport,
            msg_type=msg_type,
            metadata=metadata or {},
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChatMessage | None:
        try:
            return cls(
                id=str(data["id"]),
                sender_hash=str(data["sender_hash"]),
                recipient_hash=str(data["recipient_hash"]),
                text=str(data.get("text", "")),
                transport=str(data.get("transport", "tcp")),
                timestamp=float(data.get("timestamp", time.time())),
                status=str(data.get("status", "sent")),
                msg_type=str(data.get("msg_type", "text")),
                metadata=dict(data.get("metadata") or {}),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "sender_hash": self.sender_hash,
            "recipient_hash": self.recipient_hash,
            "text": self.text,
            "transport": self.transport,
            "timestamp": self.timestamp,
            "status": self.status,
            "msg_type": self.msg_type,
            "metadata": self.metadata,
        }


@dataclass
class FileTransfer:
    id: str
    sender_hash: str
    recipient_hash: str
    filename: str
    path: Path
    size: int
    sha256: str
    transport: str
    state: TransferState = TransferState.PENDING
    offset: int = 0
    compressed: bool = False
    created: float = field(default_factory=time.time)
    speed_bps: float = 0.0  # bytes/s over the last few seconds (0: not moving)
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        sender_hash: str,
        recipient_hash: str,
        path: Path,
        transport: str,
        *,
        sha256: str = "",
        compressed: bool = False,
    ) -> FileTransfer:
        from airgap.core.protocol.messages import normalize_transfer_id

        return cls(
            id=normalize_transfer_id(uuid.uuid4().hex),
            sender_hash=sender_hash,
            recipient_hash=recipient_hash,
            filename=path.name,
            path=path,
            size=path.stat().st_size if path.exists() else 0,
            sha256=sha256,
            transport=transport,
            compressed=compressed,
        )

    def eta_seconds(self) -> int | None:
        """Time left at the current speed (None while it isn't moving)."""
        if self.speed_bps <= 0 or self.offset >= self.size:
            return None
        return round((self.size - self.offset) / self.speed_bps)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "sender_hash": self.sender_hash,
            "recipient_hash": self.recipient_hash,
            "filename": self.filename,
            "size": self.size,
            "sha256": self.sha256,
            "transport": self.transport,
            "state": self.state.value,
            "offset": self.offset,
            "compressed": self.compressed,
            "created": self.created,
            "speed_bps": round(self.speed_bps),
            "speed_mbps": round(self.speed_bps / (1024 * 1024), 3),
            "eta_s": self.eta_seconds(),
            "metadata": self.metadata,
        }