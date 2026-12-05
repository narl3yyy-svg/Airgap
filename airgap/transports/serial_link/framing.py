"""The packets on the line: kinds, headers, checksums (the wire format, the
same since 0.13.5; ``K_DATAGRAM_SHORT`` since 0.19.7)."""

from __future__ import annotations

import struct
import zlib

MAGIC = b"\x5a\xa6"
K_DATA, K_ACK, K_DATA_NOACK, K_DATA_LAST = 1, 2, 3, 4  # LAST: end of a turn, answer now
K_DATAGRAM = 5  # one packet, unacknowledged (call audio)
# The same with a 4-byte header and a 16-bit checksum (6 bytes around the
# payload instead of 14): on a 2 KB/s radio, 8 bytes a voice packet is 10 %.
# (Its payload is sealed and authenticated by the session; the checksum only
# finds the packet's end.) Airgap 0.19.7 and later.
K_DATAGRAM_SHORT = 6
SHORT_HDR = struct.Struct(">2sBB")  # magic, kind, payload length
CRC16 = struct.Struct(">H")
SHORT_MARK = b"\xe1"  # what a short datagram's payload is delivered with in front
DATA_HDR = struct.Struct(">2sBHHHB")  # magic, kind, message id, index, count, payload length
ACK_HDR = struct.Struct(">2sBHHB")  # magic, kind, message id, count, bitmap length
ACK_RATE = struct.Struct(">H")  # after the bitmap: the rate the turn arrived at (bytes/s)
CRC = struct.Struct(">I")
FRAG = 50  # payload bytes per small packet: 64 bytes on the line with header and CRC
FRAG_BIG = 114  # …and per big one (128 bytes): less overhead while few packets are lost
PACKET = DATA_HDR.size + FRAG + CRC.size
MAX_PARTS = 1024
MAX_MESSAGE = MAX_PARTS * FRAG
MAX_DATAGRAM = 255  # payload bytes of a datagram packet (one-byte length)


# What :func:`frame_at` finds at a position of the received bytes.
FRAME_OK, FRAME_SHORT, FRAME_BAD = 0, 1, 2


def frame_at(buf: bytes | bytearray, pos: int = 0) -> tuple[int, int]:
    """Is there a packet starting at ``pos`` (at a MAGIC)? ``(FRAME_OK,
    length)``: a whole packet with a good checksum; ``(FRAME_SHORT, length)``:
    the start of one, the rest not here yet; ``(FRAME_BAD, 0)``: not a packet
    (damaged, or bytes that only look like a packet's start)."""
    n = len(buf) - pos
    if n < 3:
        return FRAME_SHORT, 3
    kind = buf[pos + 2]
    if kind in (K_DATA, K_DATA_NOACK, K_DATA_LAST, K_DATAGRAM):
        if n < DATA_HDR.size:
            return FRAME_SHORT, DATA_HDR.size
        _m, _k, _id, idx, count, ln = DATA_HDR.unpack_from(buf, pos)
        limit = MAX_DATAGRAM if kind == K_DATAGRAM else FRAG_BIG
        if ln > limit or not 0 < count <= MAX_PARTS or idx >= count:
            return FRAME_BAD, 0
        total = DATA_HDR.size + ln + CRC.size
        check, short = CRC, False
    elif kind == K_DATAGRAM_SHORT:
        if n < SHORT_HDR.size:
            return FRAME_SHORT, SHORT_HDR.size
        total = SHORT_HDR.size + buf[pos + 3] + CRC16.size
        check, short = CRC16, True
    elif kind == K_ACK:
        if n < ACK_HDR.size:
            return FRAME_SHORT, ACK_HDR.size
        _m, _k, _id, count, blen = ACK_HDR.unpack_from(buf, pos)
        if not 0 < count <= MAX_PARTS or blen != (count + 7) // 8:
            return FRAME_BAD, 0
        total = ACK_HDR.size + blen + ACK_RATE.size + CRC.size
        check, short = CRC, False
    else:
        return FRAME_BAD, 0
    if n < total:
        return FRAME_SHORT, total
    end = pos + total - check.size
    crc = zlib.crc32(bytes(buf[pos:end]))
    if check.unpack_from(buf, end)[0] != (crc & 0xFFFF if short else crc):
        return FRAME_BAD, 0
    return FRAME_OK, total
