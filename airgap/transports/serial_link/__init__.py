"""A reliable link over a serial line or a serial radio modem.

Radio modems (SiK/3DR telemetry radios, LoRa and ESP32 serial bridges) pass
bytes through, but they lose some on the air, drop them when their small
buffer overflows, and are half-duplex: when both ends transmit at once, both
transmissions are lost. A whole Airgap message (the quantum-safe handshake
alone is ~9 KiB) sent in one burst almost never arrives intact. This layer
makes the line reliable:

- every message is cut into small packets (64 bytes on the line, the size
  of one USB packet and of the smallest radio frames), each with a sequence
  number and a CRC-32; corrupt packets are dropped and the stream resyncs on
  the next packet start;
- the receiver answers with a bitmap of the packets it has at the end of
  each of the sender's turns (its last packet asks for the answer; if that
  one is lost, once the sender has gone quiet), and only the missing ones are
  sent again (selective repeat), until the message is complete or
  ``GIVE_UP`` seconds pass;
- turns, with listen before talk: a side sends at most ``WINDOW`` packets,
  then waits for the answer; before a turn it waits while the other side is
  transmitting, so the two don't destroy each other's packets on the air;
- packets are paced at the rate the radio actually delivers (measured from
  the acknowledgements) and the wait for an answer follows the measured round
  trip, so the radio's buffer never overflows and nothing is resent too soon;
- broadcasts (beacons) go out once, unacknowledged: there may be nobody
  listening.

Three lanes share the line:

- **datagrams** (call audio): one packet each, never acknowledged or resent
  (a late voice packet is useless), sent at once between the other packets.
  They never queue up in the adapter or the radio: a datagram is written only
  when what was written before has left the line (at the rate the line
  really carries), and one that waited too long is dropped, so a call's
  delay stays about one packet however slow the radio is. File data waits
  while a call is talking;
- **urgent** messages (chat, confirmations, call setup, pings): ahead of
- **bulk** messages (file data), which only go out when nothing urgent waits.

One reliable message is in flight at a time, so file data is sent in small
pieces: an urgent message waits behind one piece at most. Both ends must speak
this format (Airgap 0.13.5 and later).
"""

from airgap.transports.serial_link.framing import (
    ACK_HDR,
    ACK_RATE,
    CRC,
    CRC16,
    DATA_HDR,
    FRAG,
    FRAG_BIG,
    FRAME_BAD,
    FRAME_OK,
    FRAME_SHORT,
    K_ACK,
    K_DATA,
    K_DATA_LAST,
    K_DATA_NOACK,
    K_DATAGRAM,
    K_DATAGRAM_SHORT,
    MAGIC,
    MAX_DATAGRAM,
    MAX_MESSAGE,
    MAX_PARTS,
    PACKET,
    SHORT_HDR,
    SHORT_MARK,
    frame_at,
)
from airgap.transports.serial_link.link import SerialLink
from airgap.transports.serial_link.stats import LinkStats
from airgap.transports.serial_link.timing import (
    ACK_AGAIN,
    ACK_MAX_WAIT,
    ACK_MIN_WAIT,
    ANSWER_HOLD,
    BATCH,
    BATCH_TIME,
    BIG_UNDER_LOSS,
    BLIND_JITTER_LOW,
    BULK_TOGETHER,
    DATAGRAM_BACKLOG,
    DATAGRAM_LOW_MAX_WAIT,
    DATAGRAM_MAX_WAIT,
    DEFER_MIN,
    EXCHANGE_IDLE,
    FLOOR_TIME,
    GIVE_UP,
    MIN_RATE,
    PACE_GAINS,
    QUEUE_MAX,
    QUIET_MAX_HOLD,
    QUIET_MIN,
    RATE_MIN_BYTES,
    RATE_MIN_PACKETS,
    RATE_SAMPLES,
    RATE_SURE_PACKETS,
    RESEND_TWICE,
    RTT_GUESS_MAX,
    SHARED_AIR_BELOW,
    SLOT_BELOW,
    SLOT_DENSE,
    SLOT_PERIOD,
    SLOT_PERIOD_MAX,
    SLOT_PERIOD_MIN,
    SLOT_STREAM,
    SLOT_TIMEOUT,
    SLOT_WINDOW,
    SMALL_PACKET_SHARE,
    TAIL_MIN_PACKETS,
    TURN_BYTES,
    TURN_MESSAGES,
    TURN_MIN,
    TURN_TIME,
    TURN_TIME_BULK,
    UNANSWERED_GROWS,
    VOICE_HOLD_MAX,
    VOICE_HOLDS_BULK,
    WINDOW,
)

__all__ = [
    "ACK_AGAIN",
    "FRAME_BAD",
    "FRAME_OK",
    "FRAME_SHORT",
    "UNANSWERED_GROWS",
    "frame_at",
    "ACK_HDR",
    "ACK_MAX_WAIT",
    "ACK_MIN_WAIT",
    "ACK_RATE",
    "ANSWER_HOLD",
    "BATCH",
    "BATCH_TIME",
    "BIG_UNDER_LOSS",
    "BLIND_JITTER_LOW",
    "BULK_TOGETHER",
    "CRC",
    "CRC16",
    "DATAGRAM_BACKLOG",
    "DATAGRAM_LOW_MAX_WAIT",
    "DATAGRAM_MAX_WAIT",
    "DATA_HDR",
    "DEFER_MIN",
    "EXCHANGE_IDLE",
    "FLOOR_TIME",
    "FRAG",
    "FRAG_BIG",
    "GIVE_UP",
    "K_ACK",
    "K_DATA",
    "K_DATAGRAM",
    "K_DATAGRAM_SHORT",
    "K_DATA_LAST",
    "K_DATA_NOACK",
    "LinkStats",
    "MAGIC",
    "MAX_DATAGRAM",
    "MAX_MESSAGE",
    "MAX_PARTS",
    "MIN_RATE",
    "PACE_GAINS",
    "PACKET",
    "QUEUE_MAX",
    "QUIET_MAX_HOLD",
    "QUIET_MIN",
    "RATE_MIN_BYTES",
    "RATE_MIN_PACKETS",
    "RATE_SAMPLES",
    "RATE_SURE_PACKETS",
    "RESEND_TWICE",
    "RTT_GUESS_MAX",
    "SHARED_AIR_BELOW",
    "SHORT_HDR",
    "SHORT_MARK",
    "SLOT_BELOW",
    "SLOT_DENSE",
    "SLOT_PERIOD",
    "SLOT_PERIOD_MAX",
    "SLOT_PERIOD_MIN",
    "SLOT_STREAM",
    "SLOT_TIMEOUT",
    "SLOT_WINDOW",
    "SMALL_PACKET_SHARE",
    "SerialLink",
    "TAIL_MIN_PACKETS",
    "TURN_BYTES",
    "TURN_MESSAGES",
    "TURN_MIN",
    "TURN_TIME",
    "TURN_TIME_BULK",
    "VOICE_HOLDS_BULK",
    "VOICE_HOLD_MAX",
    "WINDOW",
]
