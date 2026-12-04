"""The compact (binary) handshake and the beacon flags that choose it."""

from __future__ import annotations

import base64
import contextlib
import os
import time

import pytest

from airgap.core.protocol import beacon, compact_hello


def _fields(**over: object) -> dict[str, object]:
    base: dict[str, object] = dict(
        version=3, timestamp=1_700_000_000, ephemeral=os.urandom(32), signature=os.urandom(64),
        public_key=os.urandom(32), hash_id="ab" * 16, name="Alice ✈", kem=os.urandom(1184),
        pq_signature=os.urandom(3309), pq_public=os.urandom(1952),
    )
    base.update(over)
    return base


def test_round_trip_reads_like_the_json_handshake() -> None:
    f = _fields(answering=os.urandom(32))
    body = compact_hello.encode(**f)  # type: ignore[arg-type]
    assert compact_hello.is_compact(body) and not compact_hello.is_compact(b"{}")
    data = compact_hello.decode(body)
    assert data["hash_id"] == f["hash_id"] and data["name"] == f["name"]
    assert data["version"] == 3 and data["timestamp"] == f["timestamp"]
    assert bytes.fromhex(data["ephemeral"]) == f["ephemeral"]
    assert bytes.fromhex(data["signature"]) == f["signature"]
    assert bytes.fromhex(data["public_key"]) == f["public_key"]
    assert bytes.fromhex(data["re"]) == f["answering"]
    assert base64.b64decode(data["kem"]) == f["kem"]
    assert base64.b64decode(data["pq_public"]) == f["pq_public"]
    assert base64.b64decode(data["pq_signature"]) == f["pq_signature"]


def test_much_smaller_than_json_and_smaller_again_without_the_pq_key() -> None:
    full = compact_hello.encode(**_fields())  # type: ignore[arg-type]
    pinned = compact_hello.encode(**_fields(pq_public=None))  # type: ignore[arg-type]
    data = compact_hello.decode(pinned)
    assert "pq_public" not in data and "re" not in data
    assert len(full) < 6700 and len(pinned) < 4700  # (JSON: ~9 KB)
    assert len(full) - len(pinned) == 1952 + 2


def test_long_names_are_cut_on_a_character_boundary() -> None:
    body = compact_hello.encode(**_fields(name="✈" * 200))  # type: ignore[arg-type]
    name = compact_hello.decode(body)["name"]
    assert set(name) == {"✈"} and len(name.encode()) <= 255


@pytest.mark.parametrize("damage", ["truncate", "trailing", "flags", "format", "magic", "huge"])
def test_malformed_compact_handshakes_are_refused(damage: str) -> None:
    body = bytearray(compact_hello.encode(**_fields()))  # type: ignore[arg-type]
    if damage == "truncate":
        body = body[:-1]
    elif damage == "trailing":
        body += b"\x00"
    elif damage == "flags":
        body[2] |= 0x80
    elif damage == "format":
        body[1] = 9
    elif damage == "magic":
        body[0] = ord("{")
    else:
        body += b"\x00" * compact_hello.MAX_SIZE
    with pytest.raises(ValueError):
        compact_hello.decode(bytes(body))


def test_bad_key_sizes_are_not_encoded() -> None:
    with pytest.raises(ValueError):
        compact_hello.encode(**_fields(ephemeral=b"short"))  # type: ignore[arg-type]


def test_garbage_never_crashes_the_decoder() -> None:
    for n in range(0, 400, 7):
        with contextlib.suppress(ValueError):
            compact_hello.decode(compact_hello.MAGIC + os.urandom(n))


# ── Beacon flags and the local network beacon ──


def test_beacons_say_compact_and_which_pq_keys_are_pinned() -> None:
    k1, k2, k3 = os.urandom(32), os.urandom(32), os.urandom(32)
    heard = beacon.parse(beacon.build([k1, k2], pinned=[k2, k3]))
    assert heard is not None and heard.compact
    assert heard.names(k1) and heard.names(k2) and not heard.names(k3)
    assert heard.pinned(k2) and not heard.pinned(k1)
    assert not heard.pinned(k3)  # (only for contacts the beacon names)


def test_pinned_tags_never_push_the_beacon_past_its_size_limit() -> None:
    keys = [os.urandom(32) for _ in range(beacon.MAX_TAGS)]
    heard = beacon.parse(beacon.build(keys, pinned=keys))
    assert heard is not None and len(heard.tags) == beacon.MAX_TAGS
    assert all(heard.names(k) for k in keys)


def test_lan_beacons_carry_the_port_and_never_pass_for_radio_ones() -> None:
    key = os.urandom(32)
    lan = beacon.build([key], port=7825)
    radio = beacon.build([key])
    heard = beacon.parse(lan, lan=True)
    assert heard is not None and heard.port == 7825 and heard.names(key)
    assert beacon.parse(lan) is None and beacon.parse(radio, lan=True) is None
    assert beacon.parse(beacon.build([key], port=0), lan=True) is None


def test_the_port_is_authenticated() -> None:
    key = os.urandom(32)
    body = bytearray(beacon.build([key], port=7825))
    body[beacon.HEAD.size + 1] ^= 1  # another port, the same tags
    heard = beacon.parse(bytes(body), lan=True)
    assert heard is not None and not heard.names(key)


def test_old_lan_beacons_are_ignored() -> None:
    old = beacon.build([os.urandom(32)], port=7825, now=time.time() - beacon.MAX_AGE - 5)
    assert beacon.parse(old, lan=True) is None
