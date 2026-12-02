> Part of the [Airgap](../README.md) documentation.

# Performance notes

| Setting | Value | Rationale |
|---------|-------|-----------|
| Chunk / window | 1 MiB / 24 MiB direct TCP · 256 KiB / 24 MiB UDP · 8 KiB serial | Keeps each path full without flooding it |
| Tor | Doorbell only: swaps addresses, then the direct path carries everything | One Tor circuit tops out around 0.3 MB/s, far below a direct path |
| Compression | zstd (level 1 direct, 3 on slow paths) | Skipped for photos, videos, archives and data that doesn't shrink |
| Frame CRC | CRC32 | Cheap integrity check per frame |
| Hashing | SHA-256 while streaming, both sides | No extra pass over the file before or after |
| Off the event loop | read/hash/compress/encrypt and write/hash in worker threads | Chat, calls and UI stay responsive during big transfers |
| Memory | Streaming; bounded reorder buffer (48 MiB) | Never loads the full file into RAM |

**Tips for maximum speed:**

- Use wired Ethernet or USB 3 serial adapters at 115200+ baud
- Direct LAN/VPN/IPv6 paths are used automatically whenever they work (no hop in between)

---

# Development

## Desktop / Python

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
# Tests use AIRGAP_DATA_DIR automatically — do not run pytest against ~/.airgap

./run.sh web                    # HTTPS web UI + P2P node (open the ?token= link it prints)
./run.sh tor-setup              # download Tor for this computer (macOS arm64 / Linux / run.bat on Windows)
bash scripts/check.sh           # ruff + mypy + pytest (run before tagging)
pytest tests/ -v
```

| Command | Description |
|---------|-------------|
| `airgap web` | Web UI + P2P node |
| `airgap send` | One-shot CLI message |
| `airgap identity` | Show local hash IDs |
| `airgap url` | Print the private web UI link (with access token) |
| `python scripts/simulate.py` | Run three local nodes and drive their UIs end-to-end in Chromium (needs `pip install playwright`) |
| `bash scripts/tor_testnet.sh start DIR` + `python scripts/simulate_tor.py` | Two nodes talking only over a private, offline Tor network |
| `sudo bash scripts/simulate_udp.sh` | Two phones behind carrier NATs find each other over a private Tor network and punch a direct UDP connection; file speed; symmetric NAT waits |
| `python scripts/bench_udp_path.py` | Direct UDP speed and chat delay over emulated mobile paths (delay, jitter, deep buffers, loss); no root |
| `python scripts/bench_serial_file.py [KB] [baud] [loss]` | A file between two full nodes over simulated USB serial radios (line speed, USB packets, lost frames): speed and ping |
| `python scripts/pentest/pentest_local.py` | Automated penetration tests (node) |
| `sudo bash scripts/simulate_wireguard.sh` | Two "phones" + a server on a real WireGuard VPN in network namespaces: discovery, messaging, IP change |
| `bash scripts/sync-android-python.sh` | Copy `airgap/` into Android project before Gradle |
| `bash scripts/build-android.sh` | Full local APK build |
| `bash scripts/build_desktop.sh [win\|mac]` | Desktop apps: Windows x64 installer and macOS Apple-silicon app, plus a `.dmg` when built on a Mac (see [desktop/README.md](../desktop/README.md)). GitHub Actions builds the `.dmg` on every push to `main` ([macOS build](../.github/workflows/macos-dmg.yml)) |
| `xvfb-run -a node desktop/tests/smoke.js` | Desktop app test: node start, pinned certificate, tray, restart, clean quit |

**Releases** are built and published by GitHub Actions ([release.yml](../.github/workflows/release.yml)):

1. Bump the version in `airgap/__init__.py`, `pyproject.toml`, `desktop/package.json` and `android/app/build.gradle.kts` (`versionName`, and `versionCode` + 1), and add its section at the top of `airgap/RELEASE_NOTES.md`.
2. Push, then tag: `git tag vX.Y.Z && git push origin vX.Y.Z`.
3. The workflow builds the Windows installer, the macOS disk image, the Linux .deb, the Android APK (signed with the release key from the repository secrets `AIRGAP_KEYSTORE_BASE64` and `AIRGAP_KEYSTORE_PASSWORD`) and the source zip, each with a `.sha256`, and publishes them on [GitHub Releases](https://github.com/narl3yyy-svg/Airgap/releases) with that version's notes.

**Mac signing:** the repository secrets `MAC_SIGN_P12_BASE64` and `MAC_SIGN_P12_PASSWORD` hold Airgap's own code-signing certificate (self-signed, *narl3yyy-svg*); the Mac app is signed with it on every release, so its signature (and the permissions users gave it) stays the same across versions. Without them it's ad-hoc signed.

To publish a release again (e.g. after adding the signing secrets): *Actions → Release → Run workflow* on `main` rebuilds the tag of main's version and replaces its files.

---
