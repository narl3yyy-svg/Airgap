#!/usr/bin/env bash
# Remove Airgap configs, identities, certs, uploads, and received files.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

YES=false
for arg in "$@"; do
  case "$arg" in
    -y|--yes) YES=true ;;
    -h|--help)
      echo "Usage: ./uninstall.sh [--yes]"
      echo "Removes ~/.airgap, any custom incoming/shared folders from settings,"
      echo "and the launcher and menu entry ./install.sh --source added."
      exit 0
      ;;
  esac
done

DATA_DIR="$(python3 "${ROOT}/uninstall_paths.py" --data-dir)"
mapfile -t EXTRA_PATHS < <(python3 "${ROOT}/uninstall_paths.py")

echo "Airgap uninstall will remove:"
echo "  ${DATA_DIR}/"
echo "    settings, identities, trusted peers, TLS certs,"
echo "    uploads, transfers/incoming, shared (defaults)"
if ((${#EXTRA_PATHS[@]} > 0)); then
  echo "  Custom folders from your saved settings:"
  for path in "${EXTRA_PATHS[@]}"; do
    echo "    ${path}/"
  done
fi

if ! $YES; then
  read -r -p "Continue? [y/N] " answer
  case "${answer}" in
    y|Y|yes|YES) ;;
    *) echo "Cancelled."; exit 0 ;;
  esac
fi

if [[ -d "${DATA_DIR}" ]]; then
  rm -rf "${DATA_DIR}"
  echo "Removed ${DATA_DIR}"
fi

for path in "${EXTRA_PATHS[@]}"; do
  if [[ -e "${path}" ]]; then
    rm -rf "${path}"
    echo "Removed ${path}"
  fi
done

# What ./install.sh --source added: the launcher, the menu entry, the icon.
for path in "$HOME/.local/bin/airgap" "$HOME/.local/share/applications/airgap.desktop" \
            "$HOME/.local/share/icons/hicolor/256x256/apps/airgap.png"; do
  if [[ -f "${path}" ]] && { [[ "${path}" != */bin/airgap ]] || grep -q "made by install.sh" "${path}"; }; then
    rm -f "${path}"
    echo "Removed ${path}"
  fi
done

echo "Airgap data removed. Re-run ./install.sh or ./run.sh web for a fresh setup."
if command -v dpkg >/dev/null && dpkg -s airgap >/dev/null 2>&1; then
  echo "The Airgap desktop app (.deb) is still installed: sudo apt remove airgap"
fi