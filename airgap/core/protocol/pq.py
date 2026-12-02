"""Post-quantum primitives: ML-KEM-768 (FIPS 203) and ML-DSA-65 (FIPS 204).

Used alongside X25519 and Ed25519, never instead of them ("hybrid"): a
session key needs both the X25519 and the ML-KEM secret, and a handshake
needs both the Ed25519 and the ML-DSA signature. Breaking one algorithm,
with a quantum computer or a new attack, is not enough.

Three implementations; the first one available is used:

1. ``cryptography`` (47+, OpenSSL 3.5+): the desktop builds.
2. ``libairgap_pq``: mldsa-native / mlkem-native compiled into the Android
   APK (native/airgap_pq), called with ctypes. Android's ``cryptography`` is
   too old to have ML-KEM / ML-DSA.
3. ``kyber-py`` / ``dilithium-py``, pure Python: only if the native library
   is missing or fails its self-test. They aren't constant-time, which
   matters for the long-term ML-DSA identity key (it signs every handshake),
   so the log and Settings say when this one is in use.

All three derive byte-identical keys from the same seed and accept each
other's ciphertexts and signatures (tests/test_pq.py).
"""

from __future__ import annotations

import ctypes
import hashlib
import logging
import os
from typing import Any

log = logging.getLogger(__name__)

KEM_PUBLIC_SIZE = 1184
KEM_PRIVATE_SIZE = 2400
KEM_CIPHERTEXT_SIZE = 1088
KEM_SHARED_SIZE = 32
DSA_PUBLIC_SIZE = 1952
DSA_PRIVATE_SIZE = 4032
DSA_SIGNATURE_SIZE = 3309
DSA_SEED_SIZE = 32
DSA_CONTEXT = b"airgap-identity-v1"

# SHA-256 of the ML-DSA-65 public key for the seed bytes(range(32)), as
# cryptography and dilithium-py derive it (FIPS 204 KeyGen_internal). The
# native library must reproduce it before it's used: a wrong seed-to-key
# mapping would silently change every identity's post-quantum key.
_KNOWN_SEED = bytes(range(32))
_KNOWN_PUBLIC_SHA256 = "d666806e11cee19a7c989f7445f90dd419cf4d2d51db8c0fdb4c0f0a542238c9"


# ── The implementations ──


class _Cryptography:
    name = "cryptography"

    def __init__(self) -> None:
        from cryptography.hazmat.primitives.asymmetric import mldsa, mlkem

        self._mldsa, self._mlkem = mldsa, mlkem

    def description(self) -> str:
        import cryptography

        return f"native (cryptography {cryptography.__version__}, OpenSSL; constant-time)"

    def kem_keygen(self) -> tuple[bytes, Any]:
        private = self._mlkem.MLKEM768PrivateKey.generate()
        return private.public_key().public_bytes_raw(), private

    def kem_encapsulate(self, public: bytes) -> tuple[bytes, bytes]:
        shared, ciphertext = self._mlkem.MLKEM768PublicKey.from_public_bytes(public).encapsulate()
        return bytes(shared), bytes(ciphertext)

    def kem_decapsulate(self, private: Any, ciphertext: bytes) -> bytes:
        return bytes(private.decapsulate(ciphertext))

    def dsa_derive(self, seed: bytes) -> tuple[bytes, Any]:
        key = self._mldsa.MLDSA65PrivateKey.from_seed_bytes(seed)
        return key.public_key().public_bytes_raw(), key

    def dsa_sign(self, private: Any, message: bytes) -> bytes:
        return bytes(private.sign(message, DSA_CONTEXT))

    def dsa_verify(self, public: bytes, message: bytes, signature: bytes) -> bool:
        try:
            self._mldsa.MLDSA65PublicKey.from_public_bytes(public).verify(
                signature, message, DSA_CONTEXT
            )
        except Exception:  # noqa: BLE001 - InvalidSignature or malformed key
            return False
        return True


class _NativeLib:
    """libairgap_pq (native/airgap_pq): mldsa-native and mlkem-native."""

    name = "native"

    def __init__(self, path: str) -> None:
        lib = ctypes.CDLL(path)
        buf, size = ctypes.c_char_p, ctypes.c_size_t
        for fn, args in (
            ("ag_mldsa65_keypair_from_seed", [buf, buf, buf]),
            ("ag_mldsa65_sign", [buf, buf, size, buf, size, buf]),
            ("ag_mldsa65_verify", [buf, buf, size, buf, size, buf]),
            ("ag_mlkem768_keypair", [buf, buf]),
            ("ag_mlkem768_enc", [buf, buf, buf]),
            ("ag_mlkem768_dec", [buf, buf, buf]),
        ):
            f = getattr(lib, fn)
            f.argtypes, f.restype = args, ctypes.c_int
        lib.ag_version.argtypes, lib.ag_version.restype = [], ctypes.c_char_p
        self._lib = lib
        self.version = lib.ag_version().decode()

    def description(self) -> str:
        return f"native ({self.version}; constant-time)"

    @staticmethod
    def _check(rc: int, what: str) -> None:
        if rc != 0:
            raise ValueError(f"{what} failed ({rc})")

    def kem_keygen(self) -> tuple[bytes, Any]:
        pk = ctypes.create_string_buffer(KEM_PUBLIC_SIZE)
        sk = ctypes.create_string_buffer(KEM_PRIVATE_SIZE)
        self._check(self._lib.ag_mlkem768_keypair(pk, sk), "ML-KEM key generation")
        return pk.raw, sk

    def kem_encapsulate(self, public: bytes) -> tuple[bytes, bytes]:
        ct = ctypes.create_string_buffer(KEM_CIPHERTEXT_SIZE)
        ss = ctypes.create_string_buffer(KEM_SHARED_SIZE)
        self._check(self._lib.ag_mlkem768_enc(ct, ss, public), "ML-KEM encapsulation")
        return ss.raw, ct.raw

    def kem_decapsulate(self, private: Any, ciphertext: bytes) -> bytes:
        ss = ctypes.create_string_buffer(KEM_SHARED_SIZE)
        self._check(self._lib.ag_mlkem768_dec(ss, ciphertext, private), "ML-KEM decapsulation")
        return ss.raw

    def dsa_derive(self, seed: bytes) -> tuple[bytes, Any]:
        pk = ctypes.create_string_buffer(DSA_PUBLIC_SIZE)
        sk = ctypes.create_string_buffer(DSA_PRIVATE_SIZE)
        self._check(self._lib.ag_mldsa65_keypair_from_seed(seed, pk, sk), "ML-DSA key derivation")
        return pk.raw, sk

    def dsa_sign(self, private: Any, message: bytes) -> bytes:
        sig = ctypes.create_string_buffer(DSA_SIGNATURE_SIZE)
        rc = self._lib.ag_mldsa65_sign(
            sig, message, len(message), DSA_CONTEXT, len(DSA_CONTEXT), private
        )
        self._check(rc, "ML-DSA signing")
        return sig.raw

    def dsa_verify(self, public: bytes, message: bytes, signature: bytes) -> bool:
        rc = self._lib.ag_mldsa65_verify(
            signature, message, len(message), DSA_CONTEXT, len(DSA_CONTEXT), public
        )
        return bool(rc == 0)


class _PurePython:
    name = "pure-python"

    def description(self) -> str:
        return "pure Python (kyber-py / dilithium-py; not constant-time)"

    def kem_keygen(self) -> tuple[bytes, Any]:
        from kyber_py.ml_kem import ML_KEM_768

        ek, dk = ML_KEM_768.keygen()
        return ek, dk

    def kem_encapsulate(self, public: bytes) -> tuple[bytes, bytes]:
        from kyber_py.ml_kem import ML_KEM_768

        shared, ciphertext = ML_KEM_768.encaps(public)
        return bytes(shared), bytes(ciphertext)

    def kem_decapsulate(self, private: Any, ciphertext: bytes) -> bytes:
        from kyber_py.ml_kem import ML_KEM_768

        return bytes(ML_KEM_768.decaps(private, ciphertext))

    def dsa_derive(self, seed: bytes) -> tuple[bytes, Any]:
        from dilithium_py.ml_dsa import ML_DSA_65

        public, private = ML_DSA_65.key_derive(seed)
        return bytes(public), private

    def dsa_sign(self, private: Any, message: bytes) -> bytes:
        from dilithium_py.ml_dsa import ML_DSA_65

        return bytes(ML_DSA_65.sign(private, message, ctx=DSA_CONTEXT))

    def dsa_verify(self, public: bytes, message: bytes, signature: bytes) -> bool:
        from dilithium_py.ml_dsa import ML_DSA_65

        try:
            return bool(ML_DSA_65.verify(public, message, signature, ctx=DSA_CONTEXT))
        except Exception:  # noqa: BLE001 - malformed input
            return False


def _self_test(backend: Any) -> None:
    """Raises unless ``backend`` derives the known key and round-trips."""
    public, private = backend.dsa_derive(_KNOWN_SEED)
    if hashlib.sha256(public).hexdigest() != _KNOWN_PUBLIC_SHA256:
        raise ValueError("ML-DSA key derivation does not match FIPS 204")
    sig = backend.dsa_sign(private, b"self-test")
    if not backend.dsa_verify(public, b"self-test", sig):
        raise ValueError("ML-DSA signature does not verify")
    if backend.dsa_verify(public, b"self-tesT", sig):
        raise ValueError("ML-DSA accepts a wrong message")
    ek, dk = backend.kem_keygen()
    shared, ct = backend.kem_encapsulate(ek)
    if backend.kem_decapsulate(dk, ct) != shared:
        raise ValueError("ML-KEM round trip failed")


def load_native(path: str | None = None) -> _NativeLib:
    """Loads and self-tests libairgap_pq. Without ``path``: $AIRGAP_PQ_LIB,
    then the library by name (on Android: the APK's native libraries)."""
    candidates = [path] if path else [os.environ.get("AIRGAP_PQ_LIB", ""), "libairgap_pq.so"]
    error: Exception | None = None
    for candidate in filter(None, candidates):
        try:
            backend = _NativeLib(candidate)
        except OSError as e:
            error = e
            continue
        _self_test(backend)
        return backend
    raise OSError(f"libairgap_pq not found ({error})")


def _choose() -> Any:
    try:
        return _Cryptography()
    except ImportError:  # older cryptography: Android
        pass
    try:
        return load_native()
    except Exception as e:  # noqa: BLE001 - missing or broken: fall back, and say so
        log.warning("Native post-quantum library unavailable (%s); using pure Python", e)
    return _PurePython()


_backend: Any = _choose()


def backend_name() -> str:
    return str(_backend.name)


def backend_description() -> str:
    """For the log and Settings: which implementation does the post-quantum
    half of every handshake, and whether it runs in constant time."""
    return str(_backend.description())


# ── ML-KEM-768 ──


class _KemPrivate:
    """A one-handshake ML-KEM private key, tied to the implementation that
    made it."""

    __slots__ = ("backend", "key")

    def __init__(self, backend: Any, key: Any) -> None:
        self.backend, self.key = backend, key


def kem_keygen() -> tuple[bytes, _KemPrivate]:
    """Fresh key pair for one handshake: (public key, private handle)."""
    public, private = _backend.kem_keygen()
    return public, _KemPrivate(_backend, private)


def kem_encapsulate(public: bytes) -> tuple[bytes, bytes]:
    """(shared secret, ciphertext) for the holder of ``public``."""
    if len(public) != KEM_PUBLIC_SIZE:
        raise ValueError("bad ML-KEM public key")
    shared, ciphertext = _backend.kem_encapsulate(public)
    return shared, ciphertext


def kem_decapsulate(private: _KemPrivate, ciphertext: bytes) -> bytes:
    if len(ciphertext) != KEM_CIPHERTEXT_SIZE:
        raise ValueError("bad ML-KEM ciphertext")
    return bytes(private.backend.kem_decapsulate(private.key, ciphertext))


# ── ML-DSA-65 ──


class DsaKey:
    """An ML-DSA-65 signing key, derived from a stored 32-byte seed."""

    def __init__(self, seed: bytes) -> None:
        if len(seed) != DSA_SEED_SIZE:
            raise ValueError("ML-DSA seed must be 32 bytes")
        self.seed = seed
        self._backend = _backend
        self.public, self._private = _backend.dsa_derive(seed)

    def sign(self, message: bytes) -> bytes:
        return bytes(self._backend.dsa_sign(self._private, message))


def dsa_verify(public: bytes, message: bytes, signature: bytes) -> bool:
    if len(public) != DSA_PUBLIC_SIZE or len(signature) != DSA_SIGNATURE_SIZE:
        return False
    return bool(_backend.dsa_verify(public, message, signature))
