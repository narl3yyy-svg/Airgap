"""Messaging backend — mixin-composed like chatx5."""

from airgap.core.messaging.backend import MessagingBackend
from airgap.core.messaging.constants import (
    CHUNK_SIZE,
    COMPRESS_THRESHOLD,
    DEFAULT_TCP_PORT,
)
from airgap.core.messaging.models import ChatMessage, FileTransfer, TransferState

__all__ = [
    "CHUNK_SIZE",
    "COMPRESS_THRESHOLD",
    "DEFAULT_TCP_PORT",
    "MessagingBackend",
    "ChatMessage",
    "FileTransfer",
    "TransferState",
]