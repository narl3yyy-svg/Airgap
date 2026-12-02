# Code signing and signed releases

What each release is signed with, what to set up for more, and exactly which
secrets the workflows look for. Every step **signs when its secrets exist and
skips cleanly when they don't**: a release without them is built and published
as before.

Repository secrets go in *GitHub → the repository → Settings → Secrets and
variables → Actions → Secrets*. Variables (not secret) go in the *Variables*
tab next to it.

## Summary

| What | How | Needs | Status |
|---|---|---|---|
| **SHA256SUMS** (all release files) | minisign signature, checked by `install.sh` and `install-mac.sh` | secret `MINISIGN_SECRET_KEY` | key generated; add the secret |
| **Android APK** | Android release key | `AIRGAP_KEYSTORE_BASE64`, `AIRGAP_KEYSTORE_PASSWORD` (+ optional `AIRGAP_KEY_ALIAS`) | set up |
| **macOS app** (stable, free) | self-signed certificate *narl3yyy-svg* | `MAC_SIGN_P12_BASE64`, `MAC_SIGN_P12_PASSWORD` | certificate made; add the secrets |
| **macOS app** (no warning) | Apple Developer ID + notarization | `APPLE_DEVELOPER_ID_P12_BASE64`, `APPLE_DEVELOPER_ID_P12_PASSWORD`, `APPLE_API_KEY_P8`, `APPLE_API_KEY_ID`, `APPLE_API_ISSUER` | needs the paid Apple Developer Program |
| **Windows installer** | SignPath (free for open source) | secret `SIGNPATH_API_TOKEN`, variable `SIGNPATH_ORGANIZATION_ID` (+ optional `SIGNPATH_PROJECT_SLUG`, `SIGNPATH_SIGNING_POLICY_SLUG`) | needs a SignPath account |

## Signed checksums (all platforms)

`release.yml` writes `SHA256SUMS` (every file of the release) and, with the
secret `MINISIGN_SECRET_KEY`, signs it as `SHA256SUMS.minisig` in
[minisign](https://jedisct1.github.io/minisign/)'s format, using
`scripts/release_sign.py`. CI doesn't need the minisign program.

- **Public key:** `airgap-release.pub` in the repository, also built into
  `install.sh` and `install-mac.sh`:
  `RWRnIgh2JKQOFPo0s37jrj3bhEPf4QPBlXe4RlW+MW7ASFuO2VtI3ZTb`
- **Secret key:** `ReleaseSigningKeys/airgap-release.key`, next to the
  repository on the release maintainer's computer. Keep a backup. Paste the
  whole file (both lines) as the secret `MINISIGN_SECRET_KEY`.
- **Checking a release by hand:**
  `minisign -Vm SHA256SUMS -P RWRnIgh2JKQOFPo0s37jrj3bhEPf4QPBlXe4RlW+MW7ASFuO2VtI3ZTb`,
  then `sha256sum -c --ignore-missing SHA256SUMS`.
- **`install.sh`** (Linux) checks the signature with `minisign` if it's
  installed, otherwise with OpenSSL 3 (Ubuntu 22.04+, Debian 12+). It refuses
  to install if the signature or the checksum doesn't match. A release without
  a signature (older versions) falls back to its `.sha256`.
- **`install-mac.sh`** checks it with `minisign` (`brew install minisign`).
  Without minisign it says so and checks the SHA-256 only. macOS ships
  LibreSSL, which can't check Ed25519 signatures.
- **A new key**, if this one is ever lost or leaked:
  `python3 scripts/release_sign.py keygen <folder>`. Then replace
  `airgap-release.pub`, the key in both install scripts and the secret.
  Releases signed with the old key no longer check against the new one.

## macOS

### Now (free): Airgap's own certificate

A self-signed code-signing certificate issued to **narl3yyy-svg** (valid to
2036), in `AppleReleaseKeys/` next to the repository:

- `MAC_SIGN_P12_BASE64` is the contents of `airgap-mac-signing-base64.txt`.
- `MAC_SIGN_P12_PASSWORD` is the contents of `airgap-mac-signing-password.txt`.

Every version carries the same signature, so macOS keeps the Screen Recording,
camera and microphone permissions across updates. macOS doesn't recognise the
certificate as a known developer, though. Opening the `.dmg` needs *System
Settings → Privacy & Security → Open Anyway* once. `install-mac.sh` avoids
that: what curl downloads isn't quarantined.

### With the Apple Developer Program (no warning at all)

1. Join the [Apple Developer Program](https://developer.apple.com/programs/)
   ($99/year; individual or organization). Fee waivers exist only for
   nonprofits, accredited schools and government bodies.
2. Create a **Developer ID Application** certificate (Xcode → Settings →
   Accounts → Manage Certificates, or the developer website). Export it from
   Keychain Access as a `.p12` with a password.
   - `APPLE_DEVELOPER_ID_P12_BASE64`: `base64 -i DeveloperID.p12`
   - `APPLE_DEVELOPER_ID_P12_PASSWORD`: its password
3. For notarization, create an **App Store Connect API key** (Users and Access
   → Integrations → App Store Connect API → Team keys; role *Developer*).
   - `APPLE_API_KEY_P8`: the downloaded `AuthKey_XXXX.p8` file's contents
   - `APPLE_API_KEY_ID`: its Key ID
   - `APPLE_API_ISSUER`: the Issuer ID shown above the list

With the Developer ID secrets, `macos-dmg.yml` signs with the hardened runtime
and `desktop/build/entitlements.mac.plist`, which allows JIT and unsigned
executable memory (Electron), library loading (bundled Python and Tor), and
the camera and microphone. With the API key secrets too, it notarizes the
`.dmg` with `notarytool`, staples the ticket and checks it with `spctl`. The
Developer ID takes precedence over the self-signed certificate when both are
set.

## Windows: SignPath (free for open-source projects)

[SignPath Foundation](https://signpath.org/) signs open-source projects for
free, with a certificate issued to the foundation. Users see the publisher
*SignPath Foundation* and no "unknown publisher" warning (SmartScreen
reputation builds up over time).

1. Apply at signpath.org ("Apply for free code signing"). They check that the
   project is open source (a recognised licence) and built by a public CI.
   This repository already builds the installer in GitHub Actions.
2. In SignPath, connect the GitHub repository as a **trusted build system**,
   and create a project (slug `Airgap`) with a signing policy (slug
   `release-signing`) and an artifact configuration for a single `.exe`.
3. Create a CI user API token.
   - secret `SIGNPATH_API_TOKEN`: the token
   - variable `SIGNPATH_ORGANIZATION_ID`: your organization ID
   - variables `SIGNPATH_PROJECT_SLUG` / `SIGNPATH_SIGNING_POLICY_SLUG`:
     only if you chose other slugs than `Airgap` / `release-signing`

`windows-exe.yml` then uploads the unsigned installer as a short-lived
artifact. `signpath/github-action-submit-signing-request` sends it for
signing and waits. The signed installer replaces the unsigned one, its
Authenticode signature is checked, and its checksum is taken again. The
unsigned artifact is never part of a release: `release.yml` only takes
artifacts named `Airgap-*`.

Alternatives, all paid: an OV/EV code-signing certificate from a CA (needs a
hardware token or cloud HSM), or Azure Trusted Signing (monthly fee; for
individuals only in some countries).

## Android

`android-apk.yml` signs with the release key from `AIRGAP_KEYSTORE_BASE64` and
`AIRGAP_KEYSTORE_PASSWORD` (optional `AIRGAP_KEY_ALIAS`). The key and its files
are in `AndroidReleaseKeys/`. Every APK must be signed with the same key, or
it won't install over the previous one. Its certificate's SHA-256 is pinned
with the variable `AIRGAP_RELEASE_CERT_SHA256` (optional).
