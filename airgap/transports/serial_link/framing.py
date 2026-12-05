"""The packets on the line: kinds, headers, checksums (the wire format, the
same since 0.13.5; ``K_DATAGRAM_SHORT`` since 0.19.7)."""

from __future__ import annotations

import struct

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
