# Design note: constant-time ML-DSA (and ML-KEM) on Android

Status: **built** (review item 4). What changed from the proposal below:
PQClean was archived read-only in 2026, so the library is built from its
maintained successors, **mldsa-native and mlkem-native** v2.1.0 (PQ Code
Package; portable C, constant-time, partly formally verified). The code is in
`native/airgap_pq/` (shared by the APK's CMake build and the desktop tests),
not under `android/`. The library is loaded from Kotlin at app start, and
`pq.py` checks it against a known FIPS 204 key before using it. The log and
Settings read "native (mldsa-native 2.1.0, mlkem-native 2.1.0;
constant-time)".

## What's there now

`airgap/core/protocol/pq.py` uses `cryptography`'s `mldsa` / `mlkem` when it has
them (desktop: cryptography 47+ on OpenSSL 3.5+). Android falls back to the
pure-Python `kyber-py` / `dilithium-py`, which are **not constant-time**.

The docstring's argument holds for ML-KEM: every key pair is used for one
handshake. It does not hold for ML-DSA. Every handshake is signed with the
**long-term** ML-DSA-65 identity key, so a timing side channel there builds up
over time. Who can make the phone sign:

- **Contacts:** any number of handshakes (12 a minute per connection).
- **Anyone on the same Wi-Fi/LAN/VPN:** a handshake from a non-contact is
  answered (and signed) after its Ed25519 check. That's up to 20 a minute from
  all strangers together (`STRANGER_HANDSHAKES_PER_MINUTE`), about 28,800 a day.
- **Not** strangers over the internet: TCP is closed to non-local addresses
  that aren't a contact's, Tor is contacts-only, and the radio is contacts-only.

Remote timing through Python, asyncio and a network adds a lot of noise, so
the risk is low but real, and it grows with time. Worth fixing.

## What I checked (the routes the item suggests)

| Route | Result |
|---|---|
| A newer `cryptography` from Chaquopy | **No.** Chaquopy's index (`chaquo.com/pypi-13.1`) has **42.0.8** only, for Python 3.11–3.13. ML-DSA/ML-KEM need 47+, built against OpenSSL 3.5+ (or AWS-LC). |
| A liboqs (or other PQ) binding from Chaquopy | **No.** Nothing in the index. |
| Build cryptography 47+ ourselves for Android | Possible in principle (Rust + maturin + OpenSSL 3.5 cross-compiled with the NDK, packaged in Chaquopy's wheel format), but heavy: a large toolchain to keep working, slow CI, and Chaquopy has no supported recipe for it. Not recommended. |

## Proposal

Compile a small, constant-time C implementation into the APK and call it from
Python with `ctypes`:

- **Source:** PQClean's `ml-dsa-65/clean` and `ml-kem-768/clean` (public
  domain / CC0, FIPS 204 / 203 final, constant-time "clean" C, used by liboqs
  too). Vendored, pinned to a commit, under `android/app/src/main/cpp/pqclean/`,
  with a `VENDOR.md` listing the commit and the SHA-256 of every file.
- **Build:** `externalNativeBuild { cmake }` in `android/app/build.gradle.kts`
  builds `libairgap_pq.so` for arm64-v8a (and x86_64 for emulators). A thin
  wrapper `airgap_pq.c` exposes:
  - `mldsa65_keypair_from_seed(seed32, pk, sk)`: our identity keys are derived
    from a 32-byte seed. PQClean draws randomness through `randombytes()`, which
    the wrapper implements: during key generation it returns the seed, and
    otherwise it calls `getrandom()`.
  - `mldsa65_sign_ctx(sk, msg, ctx, sig)` / `mldsa65_verify_ctx(...)`, with
    the `airgap-identity-v1` context, as now.
  - `mlkem768_keypair`, `mlkem768_enc`, `mlkem768_dec`.
- **Python:** `pq.py` gains a third backend, tried after `cryptography` and
  before the pure-Python one: `ctypes.CDLL("libairgap_pq.so")`. Chaquopy puts
  the app's native libraries on the loader path. The pure-Python path stays
  only as a last resort.
- **Visible:** the log line and *Settings → Privacy* already say which backend
  is in use (added in this change). On Android this would then read
  "native (PQClean)".

## How it's verified

- The same C sources build on Linux/macOS in CI as a test-only shared library.
  `tests/test_pq.py` gains a run with that backend. It must produce
  byte-identical public keys from the same seed as `cryptography` and
  `dilithium-py`. Its signatures must verify under `cryptography`, and the other
  way round. Its ML-KEM must decapsulate `cryptography`'s ciphertexts, and the
  other way round. These are the existing interoperability tests, run against
  a third backend.
- The Android workflow checks that `libairgap_pq.so` is in the APK. A small
  instrumented check at app start logs a sign/verify round trip.
- What I can't do here: build or run it on Android. This machine has no
  Android NDK. CI does (GitHub's Ubuntu runners include the NDK), so the first
  APK build is the real test, followed by a check on a phone.

## Cost and risks

- About 3–4k lines of vendored C (reviewed upstream, but it is now our
  dependency). Updates are rare: the FIPS versions are final.
- APK size +~150 KB per ABI.
- A wrong seed-to-key mapping would change identities. The interop tests
  (same seed gives the same public key) guard against that before release.

## Not doing

- Raising `cryptography` on Android, or building it ourselves: see above.
- Removing the pure-Python fallback entirely: it stays as the last resort, so
  an APK with a broken native library still works. The UI then says so.
