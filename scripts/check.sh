#!/usr/bin/env bash
# Airgap quality gate — lint, type-check, tests
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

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
pytest tests/ -q --cov=airgap --cov-report=term-missing --cov-fail-under=0

echo "All checks passed."