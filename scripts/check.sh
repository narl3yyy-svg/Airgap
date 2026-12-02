#!/usr/bin/env bash
# Airgap quality gate: lint, type-check, tests.
#
#   scripts/check.sh          the fast set (everything but the tests marked "slow")
#   scripts/check.sh --full   everything (as CI runs on pull requests to main and releases)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

FULL=false
for arg in "$@"; do
  case "$arg" in
    --full) FULL=true ;;
    *) echo "Unknown option: $arg (use --full for the slow tests too)" >&2; exit 2 ;;
  esac
done

if [[ ! -d .venv ]]; then
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q -e ".[dev]"

echo "==> ruff"
ruff check airgap tests

echo "==> mypy"
mypy airgap

echo "==> pytest"
if $FULL; then
  pytest tests/ -q --timeout=120 -p no:cacheprovider
else
  pytest tests/ -q --timeout=60 -m "not slow" -p no:cacheprovider
fi

echo "All checks passed."
