#!/usr/bin/env bash
# Install (or update) Airgap on a Mac with Apple silicon (M1 and newer), macOS 12+.
#
#   curl -fsSL https://raw.githubusercontent.com/narl3yyy-svg/Airgap/main/install-mac.sh | bash
#
# or, from a copy of the repository:   ./install-mac.sh   (optionally: a .dmg you downloaded)
#
# It downloads the latest Airgap release from GitHub, checks it against its
# published SHA-256, copies Airgap.app into /Applications and opens it. Files
# fetched this way aren't marked "downloaded from the internet", so macOS
# doesn't stop Airgap with an "unidentified developer" warning on first open
# (Airgap is signed with its own certificate, not Apple's paid Developer ID).
set -euo pipefail

REPO="narl3yyy-svg/Airgap"
DEST="/Applications/Airgap.app"
TMP=""
MNT=""

say() { printf '[airgap] %s\n' "$*"; }
die() { printf '[airgap] %s\n' "$*" >&2; exit 1; }
cleanup() {
  if [[ -n "$MNT" ]]; then hdiutil detach -quiet "$MNT" 2>/dev/null || true; fi
  if [[ -n "$TMP" ]]; then rm -rf "$TMP"; fi
}
trap cleanup EXIT

[[ "$(uname -s)" == "Darwin" ]] || die "This installer is for macOS. On Linux use ./install.sh; on Windows the installer."
[[ "$(uname -m)" == "arm64" ]] || die "Airgap for Mac needs Apple silicon (M1 or newer)."
major="$(sw_vers -productVersion | cut -d. -f1)"
(( major >= 12 )) || die "Airgap needs macOS 12 or newer."

TMP="$(mktemp -d)"
DMG="${1:-}"
if [[ -n "$DMG" ]]; then
  [[ -f "$DMG" ]] || die "No such file: $DMG"
  say "Installing from $(basename "$DMG")"
else
  say "Looking up the latest release..."
  curl -fsSL --proto '=https' --tlsv1.2 "https://api.github.com/repos/$REPO/releases/latest" -o "$TMP/release.json" \
    || die "Couldn't reach GitHub. Try again, or download the .dmg from https://github.com/$REPO/releases"
  url="$(grep -o '"browser_download_url": *"[^"]*-macos-arm64\.dmg"' "$TMP/release.json" | head -1 \
         | sed 's/.*"\(https[^"]*\)"$/\1/')"
  [[ -n "$url" ]] || die "The latest release has no Mac disk image."
  DMG="$TMP/$(basename "$url")"
  say "Downloading $(basename "$url")..."
  curl -fL --proto '=https' --tlsv1.2 --retry 3 --progress-bar "$url" -o "$DMG"
  curl -fsSL --proto '=https' --tlsv1.2 "$url.sha256" -o "$TMP/sum" || die "Couldn't download the checksum."
  want="$(awk '{print $1}' "$TMP/sum")"
  have="$(shasum -a 256 "$DMG" | awk '{print $1}')"
  [[ -n "$want" && "$want" == "$have" ]] || die "The download doesn't match its checksum. Nothing was installed; try again."
  say "Checksum OK."
fi

MNT="$TMP/mnt"
mkdir -p "$MNT"
hdiutil attach -nobrowse -readonly -quiet -mountpoint "$MNT" "$DMG" || die "Couldn't open the disk image."
[[ -d "$MNT/Airgap.app" ]] || die "The disk image has no Airgap.app."

if pgrep -xq Airgap; then
  say "Closing the running Airgap..."
  osascript -e 'quit app "Airgap"' >/dev/null 2>&1 || true
  for _ in $(seq 1 20); do pgrep -xq Airgap || break; sleep 0.5; done
fi

SUDO=""
if [[ -e "$DEST" && ! -w "$DEST" ]] || [[ ! -w "$(dirname "$DEST")" ]]; then
  say "Your password is needed to write to /Applications."
  SUDO="sudo"
fi
$SUDO rm -rf "$DEST"
$SUDO ditto "$MNT/Airgap.app" "$DEST"
# (Nothing here came through a browser, so nothing is quarantined; this only
# clears a mark copied along from a disk image you downloaded yourself.)
$SUDO xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true

say "Installed $(defaults read "$DEST/Contents/Info" CFBundleShortVersionString 2>/dev/null || echo Airgap) in /Applications."
say "To share your screen in calls, allow Airgap in System Settings → Privacy & Security → Screen & System Audio Recording (Airgap shows you the way the first time)."
open "$DEST"
