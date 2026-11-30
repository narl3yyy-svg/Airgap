# Contributing to Airgap

Thank you for helping improve Airgap. This document covers local development, quality gates, and how to submit changes.

## Prerequisites

- Python **3.12+**
- Linux, macOS, or Windows (WSL recommended on Windows)
- Optional: **JDK 17+**, Android SDK API 34, Python 3.12 for [local APK builds](android/README.md)

## Quick Start

```bash
git clone https://github.com/narl3yyy-svg/Airgap.git
cd Airgap
./run.sh web --debug
```

Open the URL printed in the terminal (`https://127.0.0.1:9876/?token=…`; `airgap url` prints it again).

### Test connections between networks

```bash
sudo bash scripts/simulate_udp.sh   # two carrier NATs, private Tor network as the doorbell
sudo bash scripts/simulate_nat.sh   # two home routers; VPN phone + home Wi-Fi phone
python scripts/bench_udp_path.py    # direct UDP speed over emulated mobile paths (no root)
```

Two local clients: `./run.sh web --name alice` and `./run.sh web --name bob --port 9877 --tcp-port 7835 --discovery-port 7836`. Penetration tests: `python scripts/pentest/pentest_local.py`.

## Development Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Run the full quality gate (matches GitHub Checks workflow):

```bash
bash scripts/check.sh
```

Or individually:

```bash
ruff check airgap tests
mypy airgap
pytest tests/ -v
```

End-to-end UI simulation (three local nodes driven in Chromium — pairing, chat, files, calls, phone layout, discovery, offline delivery):

```bash
pip install playwright && playwright install chromium
python scripts/simulate.py --out /tmp/airgap-shots
```

Real WireGuard test (Linux, root; needs iproute2, wireguard-tools and the WireGuard kernel module or `wireguard-go`):

```bash
sudo bash scripts/simulate_wireguard.sh
```

Android NFC protocol unit tests: `cd android && ./gradlew testDebugUnitTest`.

## Pre-commit (recommended)

```bash
pip install pre-commit
pre-commit install
pre-commit run --all-files
```

## Project Layout

| Path | Purpose |
|------|---------|
| `airgap/core/` | Messaging, handshake, transfers, discovery |
| `airgap/core/messaging/paths.py`, `punch.py` | Address exchange, Tor → direct switching, hole punching |
| `airgap/core/messaging/pairing.py` | Contact cards (QR / link / NFC) |
| `airgap/web/static/calls.js` | WebRTC voice/video calls |
| `airgap/transports/` | TCP and serial transports |
| `airgap/web/` | HTTPS web UI and static assets |
| `airgap/routes/` | REST API handlers |
| `android/` | Gradle + Chaquopy Android app |
| `scripts/` | `check.sh`, `build-android.sh`, `sync-android-python.sh`, `simulate.py`, `simulate_wireguard.sh` |
| `tests/` | Pytest suite (`test_e2e_nodes.py` runs real nodes over loopback) |

## Coding Standards

- **Python**: type hints on public functions, `ruff` clean, prefer explicit error handling over bare `except`.
- **Security**: never log session keys, private keys, or decrypted payloads at INFO level. See [SECURITY.md](SECURITY.md).
- **UI**: match existing CSS variables and component patterns in `app.css` / `app.js`.
- **Tests**: add regression tests for bugs you fix; use `pytest-asyncio` for async code.

## Pull Requests

1. Fork and create a feature branch from `main`.
2. Keep changes focused — one logical fix or feature per PR.
3. Update `airgap/RELEASE_NOTES.md` for user-visible changes.
4. Bump `__version__` in `airgap/__init__.py` only when preparing a release (maintainers may do this).
5. Ensure `bash scripts/check.sh` passes (same as GitHub Checks).
6. Fill out the PR template completely.

## Android Builds

APKs are built **locally**, not in GitHub Actions.

```bash
export ANDROID_HOME="$HOME/Android/Sdk"
bash scripts/build-android.sh
```

See [android/README.md](android/README.md). Run `bash scripts/sync-android-python.sh` before Gradle whenever you change Python code.

## GitHub / releases

- Run **`bash scripts/check.sh`** locally before opening a PR or tagging a release.
- **APK builds are local** (`bash scripts/build-android.sh`) — attach release APKs to GitHub Releases when tagging.
- Do not re-add cloud APK workflows without maintainer discussion.

## Questions

Open a [GitHub Discussion](https://github.com/narl3yyy-svg/Airgap/discussions) or issue for non-security questions. Security issues: see [SECURITY.md](SECURITY.md).