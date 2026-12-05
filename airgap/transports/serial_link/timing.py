"""The link's timing and sizes: what was measured on real and simulated
radios (scripts/radio_sim.py, scripts/bench_call/radio.py). Changing one
changes how the link behaves on the air: benchmark before and after."""

from __future__ import annotations

BIG_UNDER_LOSS = 0.04  # big packets while fewer than this share of packets get lost
GIVE_UP = 120.0  # a message with no progress this long is dropped (the session retries)
MIN_RATE = 60.0  # bytes/s (the slowest LoRa settings)
ACK_MIN_WAIT, ACK_MAX_WAIT = 0.4, 20.0
# Before an answer was ever timed, the wait for one grows each time none comes
# (the line may be slow), up to this. Not more: on a link that loses a third
# of its packets several answers in a row can be lost, and each wait then
# costs its whole length (a short message used to take a minute).
RTT_GUESS_MAX = 1.0
UNANSWERED_GROWS = 4  # unanswered turns in a row that lengthen the next wait, at most
ACK_AGAIN = 0.08  # s: an answer the sender evidently missed goes again after this
FLOOR_TIME = 0.1  # s after answering a turn in which our messages go out at once…
DEFER_MIN = 0.2  # …while the other side waits at least this long before its next file turn
QUIET_MIN = 0.03  # s of silence before we talk (plus a few packet times)
QUIET_MAX_HOLD = 5.0  # never wait longer than this for the other side to finish
TURN_TIME = 1.5  # s of sending per turn: then we wait for the answer and the other side may talk
# File data takes longer turns (less time spent waiting for answers); a chat
# message, call setup or ping that comes up meanwhile cuts such a turn short.
TURN_TIME_BULK = 3.0
TURN_MIN, WINDOW = 8, 255  # packets per turn, at least / at most
RATE_MIN_PACKETS, RATE_MIN_BYTES = 4, 300  # a turn this long says how fast the line is
TURN_MESSAGES, TURN_BYTES = 8, 2048  # small messages that may share a turn
# File pieces on their way together: the packets one still misses go in a turn
# with the next piece's (a turn of their own, for a few packets, would cost a
# whole wait for its answer). The receiver keeps 8 unfinished messages.
BULK_TOGETHER = 3
RESEND_TWICE = 4  # a turn of this few packets, all sent before, carries each twice
# Pace: the rate the receiver saw packets arrive (the radio's real air rate),
# probing a little above it now and then to find out when more fits.
PACE_GAINS = (1.15, 0.9, 0.97, 0.97, 0.97, 0.97, 0.97, 0.97)
RATE_SAMPLES = len(PACE_GAINS)
# Losses at the end of a turn shorter than this aren't taken for an
# overfilled radio (on one without its own medium access they are mostly
# collisions with the other side's packets: slowing down doesn't help).
TAIL_MIN_PACKETS = 24
RATE_SURE_PACKETS = 16  # a shorter turn's rate can't raise what we take the line to carry
BATCH = 8  # packets per write at most (each write is a USB transfer)…
BATCH_TIME = 0.12  # …and about this much air time: a radio's small buffer isn't flooded
QUEUE_MAX = 256
# Datagrams wait at most this long, and no more of them than the line carries
# in that time: older ones are dropped (they'd be stale).
DATAGRAM_MAX_WAIT = 0.2
DATAGRAM_BACKLOG = 0.03  # s of earlier bytes still on the line when a datagram is written
VOICE_HOLDS_BULK = 0.4  # s after a datagram: file data waits (a call is talking)…
VOICE_HOLD_MAX = 3.0  # …this long at most before it takes one (short) turn anyway
# What rides along with the voice (the call's keep-alives and reports) goes
# when no voice is waiting, and may wait longer for that.
DATAGRAM_LOW_MAX_WAIT = 1.0
SMALL_PACKET_SHARE = 0.8
SHARED_AIR_BELOW = 0.6  # of the serial line's speed: slower than that is a radio's air
# Taking turns with voice. A radio this slow may send one way at a time with
# nothing in it that keeps two transmissions apart (LoRa bridges): two
# packets on the air at once are both lost, and a radio only knows the other
# one sends once a whole packet has arrived. So while the other side sends
# voice, ours goes right after one of its packets has arrived (the air is
# free until its next one), not at any moment.
SLOT_BELOW = 12000  # bytes/s: lines slower than this take turns
SLOT_STREAM = (3, 0.6)  # this many packets of theirs within this many seconds: they talk
SLOT_WINDOW = 0.03  # s after a packet of theirs arrived in which ours goes
SLOT_PERIOD = 0.12  # s between their packets, until measured
SLOT_DENSE = 0.08  # s between their packets or less: a stream voice of ours waits behind
SLOT_PERIOD_MIN, SLOT_PERIOD_MAX = 0.04, 0.25
SLOT_TIMEOUT = (1.3, 2.0)  # periods without a packet of theirs: they stopped (random)
# Nothing heard from them: what a call sends besides voice starts at random
# times (both sides' at the same moments would meet on the air every time).
BLIND_JITTER_LOW = 0.3  # s at most
ANSWER_HOLD = 0.5  # s after a turn of ours: datagrams wait for its answer this long at most
EXCHANGE_IDLE = 1.0  # s without a turn: the message crossing in turns has stalled
