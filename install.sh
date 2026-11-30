#!/usr/bin/env bash
# Install Airgap on Linux.
#
#   ./install.sh            Ubuntu / Debian (x64): the desktop app (.deb), from
#                           a .deb next to this script or the latest release;
#                           other Linux: from source (see --source)
#   ./install.sh --deb      the .deb, whatever the system looks like
#   ./install.sh --source   from this folder: Python environment, an `airgap`
#                           command and an Airgap entry in the app menu
#   ./install.sh --yes      don't ask (e.g. about the serial-port group)
#
# Remove it again with ./uninstall.sh (and `sudo apt remove airgap` for the .deb).
set -euo pipefail

REPO="narl3yyy-svg/Airgap"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE=auto
YES=false
TMP=""
trap '[[ -n "$TMP" ]] && rm -rf "$TMP"' EXIT

say() { printf '[airgap] %s\n' "$*"; }
die() { printf '[airgap] %s\n' "$*" >&2; exit 1; }

for arg in "$@"; do
  case "$arg" in
    --deb) MODE=deb ;;
    --source) MODE=source ;;
    -y|--yes) YES=true ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $arg (see ./install.sh --help)" ;;
  esac
done

[[ "$(uname -s)" == "Linux" ]] || die "This installer is for Linux. On macOS use the .dmg or ./run.sh; on Windows the installer or run.bat."

ask() {  # ask "question" -> 0 for yes
  $YES && return 0
  local answer
  read -r -p "[airgap] $1 [y/N] " answer || return 1
  [[ "$answer" =~ ^([yY]|[yY][eE][sS])$ ]]
}

fetch() {  # fetch URL FILE
  if command -v curl >/dev/null; then
    curl -fL --proto '=https' --tlsv1.2 --retry 3 -o "$2" "$1"
  elif command -v wget >/dev/null; then
    wget -q --https-only -O "$2" "$1"
  else
    die "Needs curl or wget to download (sudo apt install curl)."
  fi
}

serial_group() {  # USB serial radios need the dialout (or uucp) group
  local group=""
  if getent group dialout >/dev/null; then group=dialout
  elif getent group uucp >/dev/null; then group=uucp
  else return 0
  fi
  id -nG | grep -qw "$group" && return 0
  if ask "Add $USER to the '$group' group, for USB serial radios? (log out and back in afterwards)"; then
    sudo usermod -aG "$group" "$USER" && say "Added. Log out and back in before using a serial radio."
  fi
}

install_deb() {
  [[ "$(dpkg --print-architecture 2>/dev/null)" == "amd64" ]] ||
    die "The .deb is for x64 (amd64) systems. Use ./install.sh --source instead."
  command -v apt-get >/dev/null || die "The .deb needs apt (Ubuntu / Debian). Use ./install.sh --source instead."

  local deb
  deb="$(ls -t "$ROOT"/Airgap-*-linux-amd64.deb 2>/dev/null | head -1 || true)"
  if [[ -n "$deb" ]]; then
    say "Installing $(basename "$deb") from this folder."
  else
    say "Looking up the latest release..."
    TMP="$(mktemp -d)"
    fetch "https://api.github.com/repos/$REPO/releases/latest" "$TMP/release.json" >/dev/null 2>&1 ||
      die "Couldn't reach GitHub. Download Airgap-X.Y.Z-linux-amd64.deb from https://github.com/$REPO/releases, put it next to this script and run it again."
    local url
    url="$(grep -o '"browser_download_url": *"[^"]*-linux-amd64\.deb"' "$TMP/release.json" |
           head -1 | sed 's/.*"\(https[^"]*\)"$/\1/')"
    [[ -n "$url" ]] || die "The latest release has no .deb. Try ./install.sh --source."
    deb="$TMP/$(basename "$url")"
    say "Downloading $(basename "$url")..."
    fetch "$url" "$deb"
    fetch "$url.sha256" "$deb.sha256" >/dev/null 2>&1 || die "Couldn't download the checksum for $(basename "$url")."
    (cd "$TMP" && sha256sum -c --status <(awk -v f="$(basename "$url")" '{print $1 "  " f}' "$deb.sha256")) ||
      die "The download doesn't match its checksum. Nothing was installed; try again."
    say "Checksum OK."
  fi
  sudo apt-get install -y "$deb"
  serial_group
  say "Done. Start Airgap from the app menu, or run: airgap-desktop"
}

find_python() {
  local c
  for c in python3.13 python3.12 python3; do
    command -v "$c" >/dev/null || continue
    "$c" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null || continue
    command -v "$c"
    return 0
  done
  return 1
}

install_source() {
  [[ -f "$ROOT/pyproject.toml" && -d "$ROOT/airgap" ]] ||
    die "--source needs the Airgap source folder (git clone https://github.com/$REPO)."
  local py
  py="$(find_python)" || die "Needs Python 3.12 or newer (e.g. sudo apt install python3.12 python3.12-venv)."
  say "Setting up Python ($py)..."
  [[ -f "$ROOT/.venv/bin/activate" ]] || "$py" -m venv "$ROOT/.venv" ||
    die "Couldn't create a virtual environment (sudo apt install python3-venv)."
  "$ROOT/.venv/bin/python" -m pip install -q --upgrade pip
  "$ROOT/.venv/bin/python" -m pip install -q -e "$ROOT"

  local bin="$HOME/.local/bin" apps="$HOME/.local/share/applications"
  local icons="$HOME/.local/share/icons/hicolor/256x256/apps"
  mkdir -p "$bin" "$apps" "$icons"
  cat > "$bin/airgap" <<EOF
#!/usr/bin/env bash
# Airgap launcher (made by install.sh): ./run.sh in $ROOT
exec "$ROOT/run.sh" "\$@"
EOF
  chmod 755 "$bin/airgap"
  install -m 644 "$ROOT/desktop/build/icons/256x256.png" "$icons/airgap.png"
  cat > "$apps/airgap.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Airgap
GenericName=Secure Messenger
Comment=Direct, end-to-end encrypted chat, calls and files
Exec=$bin/airgap web
Icon=airgap
Terminal=true
Categories=Network;Chat;
Keywords=chat;messenger;p2p;file transfer;serial;tor;
EOF
  command -v update-desktop-database >/dev/null && update-desktop-database "$apps" >/dev/null 2>&1 || true

  serial_group
  "$ROOT/.venv/bin/python" -m airgap.utils.tor_setup || true  # (offers Tor once)
  say "Done. Start Airgap from the app menu, or run: airgap web"
  case ":$PATH:" in *":$bin:"*) ;; *) say "(Add $bin to your PATH to run 'airgap' from any folder.)" ;; esac
}

if [[ "$MODE" == auto ]]; then
  if command -v apt-get >/dev/null && [[ "$(dpkg --print-architecture 2>/dev/null)" == "amd64" ]]; then
    MODE=deb
  else
    MODE=source
  fi
fi

if [[ "$MODE" == deb ]]; then
  install_deb
else
  install_source
fi
