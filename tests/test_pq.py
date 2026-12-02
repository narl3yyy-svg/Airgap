"""Hybrid post-quantum handshake: X25519 + ML-KEM-768, Ed25519 + ML-DSA-65."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidSignature

from airgap.core.identity import Identity, IdentityStore
from airgap.core.protocol import pq
from airgap.core.protocol.crypto import CryptoBox, KeyExchange, SessionKeys


def handshake(
    a: Identity, b: Identity, *, tamper: str = ""
) -> tuple[SessionKeys, SessionKeys]:
    """a initiates, b responds; returns (a's keys, b's keys)."""
    a_kx = KeyExchange(a.private_key, a.pq)
    ek = a_kx.start_kem()
    b_kx = KeyExchange(b.private_key, b.pq)
    # Responder checks the initiator's hello.
    b_kx.respond_kem(ek)
    b_keys = b_kx.complete(
        a_kx.ephemeral_public, a_kx.sign_ephemeral(a.hash_id, b.hash_id), a.public_key,
        peer_timestamp=a_kx.timestamp, own_hash=b.hash_id, peer_hash=a.hash_id,
        peer_kem=ek, peer_pq_public=a.pq.public,
        peer_pq_signature=a_kx.sign_pq(a.hash_id, b.hash_id),
    )
    ct = b_kx.kem_sent
    pq_public = b.pq.public
    pq_sig = b_kx.sign_pq(b.hash_id, a.hash_id)
    if tamper == "ciphertext":
        ct = bytes([ct[0] ^ 1]) + ct[1:]
    elif tamper == "pq_key":  # attacker swaps in their own ML-DSA key and signature
        mallory = Identity.generate("mallory", "tcp")
        pq_public = mallory.pq.public
        pq_sig = mallory.pq.sign(b"anything")
    a_keys = a_kx.complete(
        b_kx.ephemeral_public, b_kx.sign_ephemeral(b.hash_id, a.hash_id), b.public_key,
        peer_timestamp=b_kx.timestamp, own_hash=a.hash_id, peer_hash=b.hash_id,
        peer_kem=ct, peer_pq_public=pq_public, peer_pq_signature=pq_sig,
    )
    return a_keys, b_keys


def test_hybrid_keys_agree_and_encrypt() -> None:
    alice, bob = Identity.generate("alice", "tcp"), Identity.generate("bob", "tcp")
    a_keys, b_keys = handshake(alice, bob)
    assert a_keys.send_key == b_keys.recv_key and a_keys.recv_key == b_keys.send_key
    assert CryptoBox(b_keys).decrypt(CryptoBox(a_keys).encrypt(b"hi")) == b"hi"


def test_tampered_kem_ciphertext_is_rejected() -> None:
    alice, bob = Identity.generate("alice", "tcp"), Identity.generate("bob", "tcp")
    with pytest.raises(InvalidSignature):  # the ciphertext is covered by the signature
        handshake(alice, bob, tamper="ciphertext")


def test_swapped_post_quantum_key_is_rejected() -> None:
    alice, bob = Identity.generate("alice", "tcp"), Identity.generate("bob", "tcp")
    with pytest.raises(InvalidSignature):
        handshake(alice, bob, tamper="pq_key")


def test_classic_only_handshake_is_refused() -> None:
    """No silent downgrade: without ML-KEM / ML-DSA the handshake fails."""
    alice, bob = Identity.generate("alice", "tcp"), Identity.generate("bob", "tcp")
    a_kx, b_kx = KeyExchange(alice.private_key), KeyExchange(bob.private_key)
    with pytest.raises(ValueError):
        b_kx.complete(
            a_kx.ephemeral_public, a_kx.sign_ephemeral(alice.hash_id, bob.hash_id),
            alice.public_key, peer_timestamp=a_kx.timestamp,
            own_hash=bob.hash_id, peer_hash=alice.hash_id,
        )


def test_handshake_is_bound_to_its_recipient() -> None:
    alice, bob, carol = (Identity.generate(n, "tcp") for n in ("alice", "bob", "carol"))
    a_kx = KeyExchange(alice.private_key, alice.pq)
    ek = a_kx.start_kem()
    c_kx = KeyExchange(carol.private_key, carol.pq)
    c_kx.respond_kem(ek)
    with pytest.raises(InvalidSignature):
        c_kx.complete(
            a_kx.ephemeral_public, a_kx.sign_ephemeral(alice.hash_id, bob.hash_id),
            alice.public_key, peer_timestamp=a_kx.timestamp,
            own_hash=carol.hash_id, peer_hash=alice.hash_id, peer_kem=ek,
            peer_pq_public=alice.pq.public,
            peer_pq_signature=a_kx.sign_pq(alice.hash_id, bob.hash_id),
        )


@pytest.fixture(scope="module")
def native_lib(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """libairgap_pq built from native/airgap_pq for this machine, as the
    Android APK builds it."""
    if not shutil.which(os.environ.get("CC", "cc")):
        pytest.skip("no C compiler")
    out = tmp_path_factory.mktemp("pq") / "libairgap_pq.so"
    root = Path(__file__).resolve().parent.parent
    subprocess.run([str(root / "native/airgap_pq/build.sh"), str(out)], check=True)
    return pq.load_native(str(out))


def _backends(native_lib: Any) -> list[Any]:
    found = [native_lib, pq._PurePython()]
    with contextlib.suppress(ImportError):
        found.append(pq._Cryptography())
    return found


def test_every_backend_derives_the_same_identity_keys(native_lib: Any) -> None:
    """A wrong seed-to-key mapping would change every identity's
    post-quantum key: all implementations must agree."""
    for seed in (bytes(32), bytes(range(32)), secrets.token_bytes(32)):
        publics = {b.name: b.dsa_derive(seed)[0] for b in _backends(native_lib)}
        assert len(set(publics.values())) == 1, publics.keys()


def test_every_backend_accepts_the_others(native_lib: Any) -> None:
    """Android (native or pure Python) and desktop (cryptography) verify each
    other's signatures and decapsulate each other's ciphertexts."""
    backends = _backends(native_lib)
    for a in backends:
        public, private = a.dsa_derive(b"\x07" * 32)
        ek, dk = a.kem_keygen()
        for b in backends:
            sig = a.dsa_sign(private, b"m")
            assert b.dsa_verify(public, b"m", sig), (a.name, b.name)
            assert not b.dsa_verify(public, b"M", sig), (a.name, b.name)
            shared, ct = b.kem_encapsulate(ek)
            assert a.kem_decapsulate(dk, ct) == shared, (a.name, b.name)


def test_native_rejects_bad_input(native_lib: Any) -> None:
    public, private = native_lib.dsa_derive(bytes(32))
    sig = native_lib.dsa_sign(private, b"m")
    flipped = bytes([sig[0] ^ 1]) + sig[1:]
    assert not native_lib.dsa_verify(public, b"m", flipped)
    other, _ = native_lib.dsa_derive(bytes([1]) * 32)
    assert not native_lib.dsa_verify(other, b"m", sig)
    with pytest.raises(ValueError):  # FIPS 203 encapsulation-key check
        native_lib.kem_encapsulate(b"\xff" * pq.KEM_PUBLIC_SIZE)
    ek, dk = native_lib.kem_keygen()
    shared, ct = native_lib.kem_encapsulate(ek)
    tampered = bytes([ct[0] ^ 1]) + ct[1:]
    assert native_lib.kem_decapsulate(dk, tampered) != shared  # implicit rejection


def test_handshake_over_the_native_backend(
    native_lib: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole hybrid handshake, as an Android phone runs it, against a
    desktop identity."""
    desktop = Identity.generate("desktop", "tcp")
    monkeypatch.setattr(pq, "_backend", native_lib)
    phone = Identity.generate("phone", "tcp")
    assert phone.pq._backend is native_lib
    for a, b in ((phone, desktop), (desktop, phone)):
        a_keys, b_keys = handshake(a, b)
        assert CryptoBox(b_keys).decrypt(CryptoBox(a_keys).encrypt(b"hi")) == b"hi"


def test_a_broken_native_library_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """A library that derives other keys than FIPS 204 fails the self-test,
    and the app falls back to pure Python rather than change identities."""

    class Wrong(pq._PurePython):
        def dsa_derive(self, seed: bytes) -> tuple[bytes, Any]:
            return super().dsa_derive(bytes(32))

    with pytest.raises(ValueError, match="FIPS 204"):
        pq._self_test(Wrong())
    monkeypatch.setattr(pq, "_Cryptography", _no_cryptography)
    monkeypatch.setattr(pq, "load_native", _missing_library)
    assert pq._choose().name == "pure-python"


def _no_cryptography() -> Any:
    raise ImportError("cryptography 42")


def _missing_library(path: str | None = None) -> Any:
    raise OSError("libairgap_pq.so: not found")


def test_old_identity_gets_a_post_quantum_key(tmp_path: Path) -> None:
    store = IdentityStore(tmp_path)
    old = Identity.generate("me", "tcp")
    path = tmp_path / "identities" / "identity_tcp.json"
    data = old.to_dict()
    data.pop("pq_seed")  # as written by 0.8
    path.write_text(json.dumps(data))
    loaded = store.load_or_create("me", "tcp")
    assert loaded.hash_id == old.hash_id
    assert len(loaded.pq.public) == pq.DSA_PUBLIC_SIZE
    again = store.load_or_create("me", "tcp")
    assert again.pq.public == loaded.pq.public  # saved, stable
    assert (path.stat().st_mode & 0o077) == 0  # owner-only


async def test_changed_post_quantum_key_is_refused(tmp_path: Path) -> None:
    """The contact's ML-DSA key is pinned at the first handshake; someone who
    later shows up with the right Ed25519 key but another ML-DSA key (or a
    quantum attacker forging Ed25519) is refused."""
    import secrets

    from tests.test_e2e_nodes import make_node, trust

    a, b = make_node(tmp_path, "alice"), make_node(tmp_path, "bob")
    await a.start()
    await b.start()
    trust(a, b)
    trust(b, a)
    try:
        bh, ah = b.identities["tcp"].hash_id, a.identities["tcp"].hash_id
        await a.connect_to_peer(bh)
        assert await a.wait_for_handshake(bh, timeout=8)
        assert a.trusted.get(bh).pq_key == b.identities["tcp"].pq.public.hex()
        await a.disconnect_peer(bh)
        await b.disconnect_peer(ah)
        ident = b.identities["tcp"]
        ident.pq_seed, ident._pq = secrets.token_bytes(32), None  # new PQ key, same Ed25519
        await a.connect_to_peer(bh)
        assert not await a.wait_for_handshake(bh, timeout=3)
    finally:
        await a.stop()
        await b.stop()


def test_the_backend_in_use_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """The log and Settings say which implementation signs and encapsulates,
    and whether it runs in constant time (the pure-Python one doesn't)."""
    assert "constant-time" in pq.backend_description()
    monkeypatch.setattr(pq, "_backend", pq._PurePython())
    assert "not constant-time" in pq.backend_description()
    assert pq.backend_name() == "pure-python"


def test_the_native_backend_is_named(native_lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pq, "_backend", native_lib)
    assert pq.backend_name() == "native"
    assert "mldsa-native" in pq.backend_description()
    assert "not constant-time" not in pq.backend_description()
