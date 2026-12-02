#!/usr/bin/env bash
# Build the Airgap desktop apps (on Linux, macOS or Windows/WSL):
#   desktop/dist/Airgap-<version>-windows-x64-setup.exe   (Windows 10/11, x64)
#   desktop/dist/Airgap-<version>-macos-arm64.zip         (macOS 12+, Apple silicon)
#   desktop/dist/Airgap-<version>-macos-arm64.dmg         (same app as a disk image; built on a Mac)
#   desktop/dist/Airgap-<version>-linux-amd64.deb         (Ubuntu / Kubuntu / Debian, x64)
#
#   bash scripts/build_desktop.sh            # Windows and macOS
#   bash scripts/build_desktop.sh win        # only Windows
#   bash scripts/build_desktop.sh mac        # only macOS
#   bash scripts/build_desktop.sh linux      # only Linux (.deb; build it on Linux)
#
# Needs: Node.js 20+, Python 3.12, and for the Windows installer on Linux/macOS
# Wine (64- and 32-bit: wine64 + wine32). With MAC_SIGN_IDENTITY set (a
# certificate in the keychain) the Mac app is signed with it; otherwise it's ad-hoc signed with
# Apple's codesign on a Mac, or rcodesign (https://github.com/indygreg/apple-platform-rs)
# anywhere else; without either it isn't signed and macOS won't open it.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/desktop"
WHAT="${1:-all}"
VERSION="$(python3 -c 'import re,sys; print(re.search(r"__version__ = \"([^\"]+)\"", open(sys.argv[1]).read()).group(1))' "$ROOT/airgap/__init__.py")"
PY="${PYTHON:-python3.12}"

# The app's version follows Airgap's.
node -e '
  const fs = require("fs"); const p = JSON.parse(fs.readFileSync("package.json"));
  p.version = process.argv[1]; fs.writeFileSync("package.json", JSON.stringify(p, null, 2) + "\n");
' "$VERSION"

[[ -d node_modules ]] || npm ci --no-audit --no-fund

if [[ "$WHAT" == "all" || "$WHAT" == "win" ]]; then
  "$PY" scripts/prepare_backend.py win-x64
  WINEDEBUG=-all npx electron-builder --win --x64
  echo "[desktop] dist/Airgap-$VERSION-windows-x64-setup.exe"
fi

if [[ "$WHAT" == "linux" ]]; then
  "$PY" scripts/prepare_backend.py linux-x64
  npx electron-builder --linux deb --x64
  echo "[desktop] dist/Airgap-$VERSION-linux-amd64.deb"
fi

if [[ "$WHAT" == "all" || "$WHAT" == "mac" ]]; then
  "$PY" scripts/prepare_backend.py mac-arm64
  npx electron-builder --mac --arm64
  APP="dist/mac-arm64/Airgap.app"
  if [[ "$(uname -s)" == "Darwin" && -n "${MAC_SIGN_IDENTITY:-}" && "${MAC_SIGN_DEVELOPER_ID:-}" == "1" ]]; then
    # An Apple Developer ID (docs/CODE_SIGNING.md): hardened runtime and a
    # secure timestamp, as notarization requires; every binary inside
    # (Electron, Python and its libraries, Tor) is signed too.
    codesign --force --deep --options runtime --timestamp \
      --entitlements build/entitlements.mac.plist --sign "$MAC_SIGN_IDENTITY" "$APP"
    codesign -dvv "$APP" 2>&1 | grep -q "Authority=Developer ID Application" || {
      echo "[desktop] not signed with the Developer ID" >&2; exit 1; }
  elif [[ "$(uname -s)" == "Darwin" && -n "${MAC_SIGN_IDENTITY:-}" ]]; then
    # Signed with Airgap's own certificate (narl3yyy-svg; see
    # .github/workflows/macos-dmg.yml): the same signature every version, so
    # macOS keeps the Screen Recording, camera and microphone permissions you
    # gave Airgap when you update it.
    codesign --force --deep --timestamp=none --sign "$MAC_SIGN_IDENTITY" "$APP"
    codesign -dvv "$APP" 2>&1 | grep -q "Authority=narl3yyy-svg" || {
      echo "[desktop] signed with the wrong certificate" >&2; exit 1; }
  elif [[ "$(uname -s)" == "Darwin" ]]; then
    codesign --force --deep --sign - "$APP"
  elif command -v rcodesign >/dev/null; then
    rcodesign sign "$APP" >/dev/null
  else
    echo "[desktop] WARNING: no codesign / rcodesign — the Mac app is NOT signed and won't open." >&2
  fi
  ZIP="dist/Airgap-$VERSION-macos-arm64.zip"
  rm -f "$ZIP"
  (cd dist/mac-arm64 && zip -qry "../$(basename "$ZIP")" Airgap.app)  # (-y: keep the frameworks' symlinks)
  echo "[desktop] $ZIP"
  if [[ "$(uname -s)" == "Darwin" ]]; then
    # Disk image: Airgap.app next to a link to Applications (drag to install).
    DMG="dist/Airgap-$VERSION-macos-arm64.dmg"
    STAGE="$(mktemp -d)"
    cp -R "$APP" "$STAGE/"
    ln -s /Applications "$STAGE/Applications"
    rm -f "$DMG"
    hdiutil create -volname "Airgap $VERSION" -srcfolder "$STAGE" -fs HFS+ \
      -format UDZO -imagekey zlib-level=9 -ov "$DMG" >/dev/null
    rm -rf "$STAGE"
    hdiutil verify "$DMG" >/dev/null
    echo "[desktop] $DMG"
  fi
fi
