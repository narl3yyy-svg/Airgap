# Design note: keep the pure-Python UDP transport, or move to QUIC (aioquic)?

Status: **recommendation** (review item 13). Nothing changed.

## What's compared

- **Today:** `transports/udp.py` (1,768 lines). Its own reliable stream over
  the hole-punched UDP socket:
  - BBR-style congestion control;
  - selective acknowledgements and retransmission;
  - an AEAD per packet with keys from the punch exchange;
  - unreliable datagrams for call media;
  - connection migration across address changes;
  - path-MTU probing.
- **The alternative:** `aioquic` (pure Python QUIC + TLS 1.3, with C pieces
  for header protection and QPACK) running over the same socket after the
  punch.

## A quick benchmark

Loopback, one 100 MB stream, both pure Python on one core each (Python 3.14,
a 20-thread desktop). Three runs each with `scripts/bench_transport.py`
(written for this note, in the scratch area, not committed):

| | Throughput |
|---|---|
| Airgap `udp.py` | **41.1 / 41.4 / 41.1 MB/s** |
| aioquic 1.2.0 | 26.3 / 26.2 / 25.9 MB/s |

Both are CPU-bound in Python. On a phone (Chaquopy, a mid-range ARM core),
both would be roughly 3–5× slower; the ratio should hold. aioquic does more
per packet: TLS 1.3 record processing, frame types we don't need, flow
control at two levels. Lossy and mobile paths aren't compared here.
`scripts/bench_udp_path.py` covers `udp.py` on emulated LTE; aioquic would
need the same harness.

## Comparison

| | `udp.py` (keep) | aioquic |
|---|---|---|
| Throughput (loopback) | ~41 MB/s | ~26 MB/s |
| Size / maintenance | 1,768 lines we maintain; tested by our suite and the pentest | ~15k lines maintained upstream (active, used in production by others); our glue ~300 lines |
| Android | Pure Python, works today | Needs `pylsqpack` and aioquic's C extension built for Chaquopy (not in its index): the same problem as native PQ |
| Encryption | Session encryption (hybrid PQ) inside, plus the UDP layer's AEAD for headers and integrity | QUIC's TLS 1.3 needs certificates. We'd use raw public keys or self-signed certs bound to the session key. That's a **second, redundant handshake**, and TLS 1.3 here isn't post-quantum unless aioquic gets ML-KEM key exchange. Our session encryption stays on top either way |
| Call datagrams | Built in (unreliable, never behind file data; split in two when too big, 0.18.3) | QUIC DATAGRAM extension (RFC 9221), supported by aioquic |
| Connection migration | Built in (path switches tested) | QUIC migration, supported |
| Congestion control | BBR-style, tuned for mobile/LTE | NewReno or Cubic in aioquic (no BBR) |
| Hole punching | Ours, before the transport | Same: QUIC would only start after our punch |
| Compatibility | — | Both sides need the new version. A transition release would speak both and choose by capability |

## Recommendation: **keep `udp.py`**

- It's faster in the same language: about 1.6× here.
- It already does what QUIC would bring us: reliability, datagrams,
  migration.
- It's pure Python, so it works on Android without native builds.
- QUIC's TLS would duplicate our post-quantum session handshake without
  adding security.
- Its weak spots are best fixed **in place**:
  - an outside review of its framing and replay handling (security audit,
    item 2);
  - native packet batching (`recvmmsg`/`sendmmsg`, GSO) for > 30 MB/s on
    desktop, already on the roadmap;
  - the per-connection keys could join the session re-keying.

Revisit if a maintained QUIC stack with ML-KEM and BBR becomes available as
a wheel for Android, or if `udp.py` grows a class of bugs that QUIC's maturity
would have avoided.
