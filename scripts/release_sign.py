#!/usr/bin/env python3
"""Sign release checksums in minisign's format (https://jedisct1.github.io/minisign/).

    python3 scripts/release_sign.py keygen DIR      # once: DIR/airgap-release.key (secret)
                                                    #       DIR/airgap-release.pub
    python3 scripts/release_sign.py sign FILE       # FILE.minisig, with the secret key
                                                    # from $MINISIGN_SECRET_KEY (the
                                                    # .key file's contents)
    python3 scripts/release_sign.py verify FILE PUBKEY

Anyone can check a release with the standard tool:

    minisign -Vm SHA256SUMS -P <public key>

(install.sh does it with minisign if installed, otherwise with OpenSSL 3.)

The signature is minisign's default "ED" kind: Ed25519 over the BLAKE2b-512
hash of the file, plus a signed "trusted comment". The secret key is stored
without a password (it lives only in a GitHub secret and your keys folder).
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

SIG_ALG = b"Ed"  # in keys; also the legacy (non-prehashed) signature kind
PREHASHED = b"ED"  # signatures over BLAKE2b-512 (minisign's default)
KDF_NONE = b"\x00\x00"
CHECKSUM_ALG = b"B2"


def _b2(data: bytes, size: int = 64) -> bytes:
    return hashlib.blake2b(data, digest_size=size).digest()


def keygen(folder: Path) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    key_id = secrets.token_bytes(8)
    private = Ed25519PrivateKey.generate()
    seed = private.private_bytes_raw()
    public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    secret_key = seed + public  # (libsodium's 64-byte Ed25519 secret key)
    checksum = _b2(SIG_ALG + key_id + secret_key, 32)
    blob = (SIG_ALG + KDF_NONE + CHECKSUM_ALG + bytes(32) + bytes(8) + bytes(8)
            + key_id + secret_key + checksum)
    hexid = key_id[::-1].hex().upper()
    key_path, pub_path = folder / "airgap-release.key", folder / "airgap-release.pub"
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"untrusted comment: Airgap release signing secret key {hexid}\n")
        f.write(base64.b64encode(blob).decode() + "\n")
    pub_path.write_text(
        f"untrusted comment: Airgap release signing public key {hexid}\n"
        + base64.b64encode(SIG_ALG + key_id + public).decode() + "\n"
    )
    return key_path, pub_path


def _load_secret(text: str) -> tuple[bytes, Ed25519PrivateKey]:
    lines = [ln for ln in text.strip().splitlines() if ln and not ln.startswith("untrusted comment:")]
    blob = base64.b64decode(lines[0])
    if blob[:2] != SIG_ALG or blob[2:4] != KDF_NONE or blob[4:6] != CHECKSUM_ALG:
        raise ValueError("not an unencrypted minisign Ed25519 secret key")
    key_id, secret_key, checksum = blob[54:62], blob[62:126], blob[126:158]
    if _b2(SIG_ALG + key_id + secret_key, 32) != checksum:
        raise ValueError("secret key checksum doesn't match")
    return key_id, Ed25519PrivateKey.from_private_bytes(secret_key[:32])


def _load_public(text: str) -> tuple[bytes, Ed25519PublicKey]:
    lines = [ln for ln in text.strip().splitlines() if ln and not ln.startswith("untrusted comment:")]
    blob = base64.b64decode(lines[-1])
    if len(blob) != 42 or blob[:2] != SIG_ALG:
        raise ValueError("not a minisign Ed25519 public key")
    return blob[2:10], Ed25519PublicKey.from_public_bytes(blob[10:])


def sign(path: Path, secret_text: str, trusted: str | None = None) -> Path:
    key_id, private = _load_secret(secret_text)
    data = path.read_bytes()
    signature = private.sign(_b2(data))
    trusted = trusted or f"timestamp:{int(time.time())}\tfile:{path.name}\tprehashed"
    global_sig = private.sign(signature + trusted.encode())
    out = path.with_name(path.name + ".minisig")
    out.write_text(
        "untrusted comment: signature from the Airgap release key\n"
        + base64.b64encode(PREHASHED + key_id + signature).decode() + "\n"
        + f"trusted comment: {trusted}\n"
        + base64.b64encode(global_sig).decode() + "\n"
    )
    return out


def verify(path: Path, public_text: str) -> str:
    """Raise ValueError unless ``path``.minisig is a good signature; returns
    the trusted comment."""
    key_id, public = _load_public(public_text)
    lines = path.with_name(path.name + ".minisig").read_text().splitlines()
    blob = base64.b64decode(lines[1])
    trusted_line = lines[2]
    if not trusted_line.startswith("trusted comment: "):
        raise ValueError("signature file has no trusted comment")
    trusted = trusted_line[len("trusted comment: "):]
    global_sig = base64.b64decode(lines[3])
    kind, sig_key_id, signature = blob[:2], blob[2:10], blob[10:]
    if sig_key_id != key_id:
        raise ValueError("signed with a different key")
    message = _b2(path.read_bytes()) if kind == PREHASHED else path.read_bytes()
    if kind not in (PREHASHED, SIG_ALG):
        raise ValueError("unknown signature kind")
    public.verify(signature, message)
    public.verify(global_sig, signature + trusted.encode())
    return trusted


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "keygen":
        key, pub = keygen(Path(argv[1]))
        print(f"secret key: {key}\npublic key: {pub}\n{pub.read_text()}")
        return 0
    if len(argv) >= 2 and argv[0] == "sign":
        secret = os.environ.get("MINISIGN_SECRET_KEY", "")
        if not secret:
            print("MINISIGN_SECRET_KEY isn't set", file=sys.stderr)
            return 2
        print(sign(Path(argv[1]), secret))
        return 0
    if len(argv) >= 3 and argv[0] == "verify":
        print(verify(Path(argv[1]), Path(argv[2]).read_text()))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
