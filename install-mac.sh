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
# The release signing key (minisign; airgap-release.pub in the repository).
RELEASE_KEY="RWRnIgh2JKQOFPo0s37jrj3bhEPf4QPBlXe4RlW+MW7ASFuO2VtI3ZTb"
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

# verify_minisig FILE SIGFILE PUBKEY_BASE64 -> 0 if good (minisign or OpenSSL 3)
verify_minisig() {
  local file="$1" sig="$2" pub="$3" w
  if command -v minisign >/dev/null; then
    minisign -Vqm "$file" -x "$sig" -P "$pub" >/dev/null 2>&1
    return
  fi
  command -v openssl >/dev/null && openssl version | grep -q "^OpenSSL [3-9]" || return 2
  w="$(mktemp -d)"
  # The public key: "Ed" + key id (8) + Ed25519 key (32) -> a PEM OpenSSL reads.
  printf '%s' "$pub" | base64 -d > "$w/pk" 2>/dev/null || { rm -rf "$w"; return 1; }
  [[ "$(head -c 2 "$w/pk")" == "Ed" && "$(stat -c %s "$w/pk" 2>/dev/null || wc -c < "$w/pk")" -eq 42 ]] || { rm -rf "$w"; return 1; }
  { printf '\x30\x2a\x30\x05\x06\x03\x2b\x65\x70\x03\x21\x00'; tail -c 32 "$w/pk"; } > "$w/pk.der"
  openssl pkey -pubin -inform DER -in "$w/pk.der" -out "$w/pk.pem" 2>/dev/null || { rm -rf "$w"; return 1; }
  # The signature: "ED" (BLAKE2b-512 prehashed) + key id + 64 bytes; then the
  # trusted comment and its own signature.
  sed -n 2p "$sig" | base64 -d > "$w/s" 2>/dev/null
  sed -n 4p "$sig" | base64 -d > "$w/gs" 2>/dev/null
  local trusted; trusted="$(sed -n 3p "$sig")"; trusted="${trusted#trusted comment: }"
  [[ "$(head -c 2 "$w/s")" == "ED" ]] || { rm -rf "$w"; return 1; }
  [[ "$(head -c 10 "$w/s" | tail -c 8 | od -An -tx1 | tr -d ' \n')" == "$(head -c 10 "$w/pk" | tail -c 8 | od -An -tx1 | tr -d ' \n')" ]] || { rm -rf "$w"; return 1; }
  tail -c 64 "$w/s" > "$w/sig64"
  openssl dgst -blake2b512 -binary "$file" > "$w/digest"
  { cat "$w/sig64"; printf '%s' "$trusted"; } > "$w/global"
  if openssl pkeyutl -verify -pubin -inkey "$w/pk.pem" -rawin -in "$w/digest" -sigfile "$w/sig64" >/dev/null 2>&1 \
     && openssl pkeyutl -verify -pubin -inkey "$w/pk.pem" -rawin -in "$w/global" -sigfile "$w/gs" >/dev/null 2>&1; then
    rm -rf "$w"; return 0
  fi
  rm -rf "$w"; return 1
}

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
  base="${url%/*}"
  want=""
  if curl -fsSL --proto '=https' --tlsv1.2 "$base/SHA256SUMS" -o "$TMP/SHA256SUMS" 2>/dev/null \
     && curl -fsSL --proto '=https' --tlsv1.2 "$base/SHA256SUMS.minisig" -o "$TMP/SHA256SUMS.minisig" 2>/dev/null; then
    rc=0; verify_minisig "$TMP/SHA256SUMS" "$TMP/SHA256SUMS.minisig" "$RELEASE_KEY" || rc=$?
    if [[ $rc -eq 0 ]]; then
      say "Signature OK (Airgap release key)."
    elif [[ $rc -eq 2 ]]; then
      say "To also check the release signature, install minisign (brew install minisign). Checking SHA-256 only."
    else
      die "The release's signature doesn't match Airgap's key. Nothing was installed."
    fi
    want="$(awk -v f="$(basename "$url")" '$2 == f {print $1}' "$TMP/SHA256SUMS")"
  fi
  if [[ -z "$want" ]]; then
    curl -fsSL --proto '=https' --tlsv1.2 "$url.sha256" -o "$TMP/sum" || die "Couldn't download the checksum."
    want="$(awk '{print $1}' "$TMP/sum")"
  fi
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
