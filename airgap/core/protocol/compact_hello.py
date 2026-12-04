"""The compact handshake: the same HANDSHAKE / HANDSHAKE_ACK, in binary.

The usual handshake is JSON with hex and base64 fields, ~9 KB each way. On
a serial radio moving a few KB a second that is most of the time it takes to
connect. This carries exactly the same fields as raw bytes (nothing about
the cryptography changes: the signatures cover the key-exchange values, not
their encoding), and can leave out the post-quantum identity key (2 KB) when
the other side has it pinned already (it said so in its beacon). About half
the bytes: a radio connects in about half the time.

Only sent to a contact whose beacon says it understands it (beacon
``FLAG_COMPACT``); the answer to a compact handshake is compact too. JSON
handshakes start with ``{``, these with ``MAGIC``.

Layout::

    MAGIC (1) | 1 (1) | flags (1) | handshake version (2) | timestamp (8)
    | ephemeral (32) | signature (64) | identity public key (32)
    | hash id (1 + n, ASCII) | name (1 + n, UTF-8)
    | [answered ephemeral (1 + n), flags & F_RE]
    | ML-KEM key or ciphertext (2 + n)
    | [post-quantum public key (2 + n), flags & F_PQ]
    | post-quantum signature (2 + n)
"""

from __future__ import annotations

import base64
import struct
from typing import Any

MAGIC = b"\xa7"
FORMAT = 1
F_PQ = 0x01  # the post-quantum identity key is included
F_RE = 0x02  # an answer: names the handshake it answers
_FIXED = struct.Struct(">BBHq32s64s32s")  # format, flags, version, timestamp, eph, sig, pub
_U8 = struct.Struct(">B")
_U16 = struct.Struct(">H")
MAX_SIZE = 16 * 1024


def is_compact(body: bytes) -> bool:
    return body[:1] == MAGIC


def _short(data: bytes) -> bytes:
    if len(data) > 255:
        raise ValueError("field too long")
    return _U8.pack(len(data)) + data


def _long(data: bytes) -> bytes:
    if len(data) > 0xFFFF:
        raise ValueError("field too long")
    return _U16.pack(len(data)) + data


def _name_bytes(name: str) -> bytes:
    raw = name.encode("utf-8")[:255]
    return raw.decode("utf-8", "ignore").encode("utf-8")  # (not cut inside a character)


def encode(
    *, version: int, timestamp: int, ephemeral: bytes, signature: bytes, public_key: bytes,
    hash_id: str, name: str, kem: bytes, pq_signature: bytes, pq_public: bytes | None = None,
    answering: bytes = b"",
) -> bytes:
    if len(ephemeral) != 32 or len(signature) != 64 or len(public_key) != 32:
        raise ValueError("bad key sizes")
    flags = (F_PQ if pq_public else 0) | (F_RE if answering else 0)
    out = [
        MAGIC,
        _FIXED.pack(FORMAT, flags, version, timestamp, ephemeral, signature, public_key),
        _short(hash_id.encode("ascii")),
        _short(_name_bytes(name)),
    ]
    if answering:
        out.append(_short(answering))
    out.append(_long(kem))
    if pq_public:
        out.append(_long(pq_public))
    out.append(_long(pq_signature))
    return b"".join(out)


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, 0

    def take(self, n: int) -> bytes:
        if n < 0 or self.at + n > len(self.data):
            raise ValueError("truncated")
        out = self.data[self.at : self.at + n]
        self.at += n
        return out

    def short(self) -> bytes:
        return self.take(self.take(1)[0])

    def long(self) -> bytes:
        return self.take(_U16.unpack(self.take(2))[0])


def decode(body: bytes) -> dict[str, Any]:
    """The handshake as the JSON one would read (hex / base64 strings), so
    the rest of the handshake code is the same for both. "pq_public" is
    missing when the sender left it out (the receiver has it pinned).
    Raises ValueError for anything malformed."""
    if not is_compact(body) or len(body) > MAX_SIZE:
        raise ValueError("not a compact handshake")
    r = _Reader(body)
    r.take(1)
    fmt, flags, version, ts, eph, sig, pub = _FIXED.unpack(r.take(_FIXED.size))
    if fmt != FORMAT or flags & ~(F_PQ | F_RE):
        raise ValueError("unknown compact handshake format")
    try:
        hash_id = r.short().decode("ascii")
        name = r.short().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("bad text") from exc
    data: dict[str, Any] = {
        "protocol": "identity",
        "version": version,
        "hash_id": hash_id,
        "name": name,
        "public_key": pub.hex(),
        "ephemeral": eph.hex(),
        "timestamp": ts,
        "signature": sig.hex(),
    }
    if flags & F_RE:
        data["re"] = r.short().hex()
    data["kem"] = base64.b64encode(r.long()).decode("ascii")
    if flags & F_PQ:
        data["pq_public"] = base64.b64encode(r.long()).decode("ascii")
    data["pq_signature"] = base64.b64encode(r.long()).decode("ascii")
    if r.at != len(body):
        raise ValueError("trailing bytes")
    return data
