# Design note: the name "Airgap"

Status: **trade-offs only** (review item 14). Nothing renamed.

## The concern

"Air gap" means a computer with **no network connection at all**. Airgap uses
Wi-Fi, the internet (direct UDP/TCP), STUN while connecting, Tor for
rendezvous, and serial radios. A security-minded user could read the name as a
claim the app doesn't make, or think it misleading on purpose. Security
reviewers notice that kind of mismatch.

## Trade-offs

**For keeping it**
- It's established: v0.18, releases, a repository, installs on phones and
  desktops, and the Android signing key tied to `com.airgap.app`.
- The spirit fits part of the app: no servers, no accounts, works on a LAN
  or a radio with no internet, encrypted end to end.
- A rename costs a migration for every user (see below) and some trust ("why
  did it change?").

**For renaming**
- It removes a claim that's untrue in the strict sense. Better to fix early
  (0.x) than at 1.0.
- "Airgap" is also a crowded name (products, blogs and tools use it), which
  makes it harder to find and could raise trademark questions.
- Easier to be precise: the README could stop explaining "it's not actually
  air-gapped".

**Middle ground:** keep the name and say up front, in the README's first lines
and the app's first-run screen, that Airgap is *not* air-gapped software. It's
serverless, and works over the internet, Tor and radio. Cheap, and it removes
most of the "misleading" reading.

## What a rename would touch

| Area | Today | What changes / migration |
|---|---|---|
| Python package | `airgap/` (imports everywhere, `pyproject.toml`, `airgap` command) | Rename the package and command. A compatibility shim isn't needed (nobody imports it externally) |
| Data folders | `~/.airgap`, `%APPDATA%\Airgap`, `Airgap Desktop` (Electron), Android app data | On first start: move the old folder to the new name if the new one doesn't exist (atomic rename), keep a marker. Identity, contacts and chats survive |
| Env vars | `AIRGAP_*` (data dir, Tor, desktop) | Accept both for one or two releases, then drop the old ones |
| Android application id | `com.airgap.app` | **Can't change in place**: a different application id is a different app. Users would install the new one and move their data with *Backup → Restore* (it exists), or ship one last `com.airgap.app` release that hands off. The new id needs a new Play/F-Droid listing |
| Android signing | release key `airgap-release.jks` (alias `airgap`) | The key can stay (the alias name doesn't matter). Keep the same certificate so the new app can verify the hand-off |
| Desktop app ids | Electron `appId`, Windows AppUserModelID, macOS bundle id, tray names, `Airgap Desktop` userData | New ids are a new app to the OS: new install path, notifications re-allowed, macOS permissions (Screen Recording, camera) re-granted, Windows Start-menu entry changes. The installer can remove the old one |
| Mac signing cert | *narl3yyy-svg* (identity, not the name) | Unchanged |
| Update check / releases | GitHub `narl3yyy-svg/Airgap`, file names `Airgap-X.Y.Z-…`, `install.sh`, `install-mac.sh`, the release key | Rename the repository (GitHub redirects the old URLs); the install scripts accept both file-name patterns for a while |
| Protocol labels | KDF/signature contexts like `airgap-session-salt-v6`, `airgap-identity-v1`, `airgap-hs-v6` | **Leave them as they are.** They're domain separation strings, not branding. Changing them breaks compatibility and verification for nothing |
| Onion, safety numbers, keys | per identity | Unaffected |
| Docs, UI strings, icon | everywhere | Search and replace, new icon |

## If you decide to rename

Do it in one release:
1. the data migration on first start;
2. the env var aliases;
3. the install scripts accepting both names;
4. a clear notice in the release notes and the app ("Airgap is now X: your
   chats and contacts moved with you").

Before that, run a last `com.airgap.app` release whose only change is a
"move to the new app" screen.
