// Installing an Airgap update in the desktop app (Windows, macOS, Linux).
//
// The node (airgap/core/updates.py) finds the release and downloads this
// computer's installer into the app's own update folder, after checking that
// SHA256SUMS carries the Airgap release signature and the file matches it.
// Before running anything, this checks both again itself (the same release
// key, built in below), so only a file signed by the Airgap release key is
// ever installed. Then:
// - Windows: the installer runs silently over this copy and starts Airgap again;
// - macOS: the new Airgap.app replaces this one when Airgap quits, then opens;
// - Linux (.deb): the system asks for your password (pkexec) and installs it
//   with apt, then Airgap starts again.
// Elsewhere (not installed from a release, or no permission) it opens the
// file or the download page instead.
"use strict";

const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

// The release signing key (airgap-release.pub; tests/test_updates.py checks it matches).
const RELEASE_PUBLIC_KEY = "RWRnIgh2JKQOFPo0s37jrj3bhEPf4QPBlXe4RlW+MW7ASFuO2VtI3ZTb";

const ASSET_NAMES = {
  deb: (v) => `Airgap-${v}-linux-amd64.deb`,
  nsis: (v) => `Airgap-${v}-windows-x64-setup.exe`,
  dmg: (v) => `Airgap-${v}-macos-arm64.dmg`,
};

// ── BLAKE2b-512 (RFC 7693): minisign signs the file's BLAKE2b hash, and
// Electron's crypto (BoringSSL) has no BLAKE2b. Only for SHA256SUMS (a few
// hundred bytes), so BigInt arithmetic is quick enough. ──

const MASK = (1n << 64n) - 1n;
const IV = [
  0x6a09e667f3bcc908n, 0xbb67ae8584caa73bn, 0x3c6ef372fe94f82bn, 0xa54ff53a5f1d36f1n,
  0x510e527fade682d1n, 0x9b05688c2b3e6c1fn, 0x1f83d9abfb41bd6bn, 0x5be0cd19137e2179n,
];
const SIGMA = [
  [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
  [14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3],
  [11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4],
  [7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8],
  [9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13],
  [2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9],
  [12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11],
  [13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10],
  [6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5],
  [10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0],
];
const rotr = (x, n) => ((x >> n) | (x << (64n - n))) & MASK;

function compress(h, block, t, last) {
  const m = [];
  for (let i = 0; i < 16; i++) m.push(block.readBigUInt64LE(i * 8));
  const v = [...h, ...IV];
  v[12] ^= t & MASK;
  v[13] ^= (t >> 64n) & MASK;
  if (last) v[14] ^= MASK;
  const g = (a, b, c, d, x, y) => {
    v[a] = (v[a] + v[b] + x) & MASK; v[d] = rotr(v[d] ^ v[a], 32n);
    v[c] = (v[c] + v[d]) & MASK; v[b] = rotr(v[b] ^ v[c], 24n);
    v[a] = (v[a] + v[b] + y) & MASK; v[d] = rotr(v[d] ^ v[a], 16n);
    v[c] = (v[c] + v[d]) & MASK; v[b] = rotr(v[b] ^ v[c], 63n);
  };
  for (let r = 0; r < 12; r++) {
    const s = SIGMA[r % 10];
    g(0, 4, 8, 12, m[s[0]], m[s[1]]);
    g(1, 5, 9, 13, m[s[2]], m[s[3]]);
    g(2, 6, 10, 14, m[s[4]], m[s[5]]);
    g(3, 7, 11, 15, m[s[6]], m[s[7]]);
    g(0, 5, 10, 15, m[s[8]], m[s[9]]);
    g(1, 6, 11, 12, m[s[10]], m[s[11]]);
    g(2, 7, 8, 13, m[s[12]], m[s[13]]);
    g(3, 4, 9, 14, m[s[14]], m[s[15]]);
  }
  for (let i = 0; i < 8; i++) h[i] ^= v[i] ^ v[i + 8];
}

/** BLAKE2b with a 64-byte digest, no key. */
function blake2b512(data) {
  const buf = Buffer.from(data);
  const h = [...IV];
  h[0] ^= 0x01010000n ^ 64n; // (digest length 64, no key, fanout 1, depth 1)
  const blocks = Math.max(1, Math.ceil(buf.length / 128));
  for (let i = 0; i < blocks; i++) {
    const block = Buffer.alloc(128);
    buf.copy(block, 0, i * 128, Math.min(buf.length, (i + 1) * 128));
    const last = i === blocks - 1;
    compress(h, block, BigInt(last ? buf.length : (i + 1) * 128), last);
  }
  const out = Buffer.alloc(64);
  h.forEach((x, i) => out.writeBigUInt64LE(x, i * 8));
  return out;
}

// ── The release signature (minisign) ──

function ed25519Key(raw) {
  // (an Ed25519 public key as DER SubjectPublicKeyInfo)
  const prefix = Buffer.from("302a300506032b6570032100", "hex");
  return crypto.createPublicKey({ key: Buffer.concat([prefix, raw]), format: "der", type: "spki" });
}

/** Throws unless `minisig` is a good signature of `data` by the release key.
 * Returns the trusted comment. (As airgap/core/updates.py verify_minisig.) */
function verifyMinisig(data, minisig, publicKeyB64 = RELEASE_PUBLIC_KEY) {
  const pub = Buffer.from(publicKeyB64, "base64");
  if (pub.length !== 42 || pub.subarray(0, 2).toString("latin1") !== "Ed") {
    throw new Error("bad release public key");
  }
  const keyId = pub.subarray(2, 10);
  const key = ed25519Key(pub.subarray(10));
  const lines = String(minisig).split(/\r?\n/).filter((l) => l.trim());
  if (lines.length < 4 || !lines[2].startsWith("trusted comment: ")) {
    throw new Error("not a minisign signature");
  }
  const blob = Buffer.from(lines[1].trim(), "base64");
  if (blob.length !== 74) throw new Error("not a minisign signature");
  const kind = blob.subarray(0, 2).toString("latin1");
  const sigKeyId = blob.subarray(2, 10);
  const signature = blob.subarray(10);
  if (!sigKeyId.equals(keyId)) throw new Error("signed with a different key");
  let message;
  if (kind === "ED") message = blake2b512(data);
  else if (kind === "Ed") message = Buffer.from(data);
  else throw new Error("unknown signature kind");
  const trusted = lines[2].slice("trusted comment: ".length);
  const globalSig = Buffer.from(lines[3].trim(), "base64");
  if (!crypto.verify(null, message, key, signature)
      || !crypto.verify(null, Buffer.concat([signature, Buffer.from(trusted, "utf8")]), key, globalSig)) {
    throw new Error("bad signature");
  }
  return trusted;
}

function expectedSha256(sums, filename) {
  for (const line of String(sums).split(/\r?\n/)) {
    const parts = line.trim().split(/\s+/);
    if (parts.length === 2 && parts[1].replace(/^\*/, "") === filename && /^[0-9a-f]{64}$/.test(parts[0])) {
      return parts[0];
    }
  }
  return null;
}

function sha256File(file) {
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash("sha256");
    const stream = fs.createReadStream(file);
    stream.on("data", (chunk) => hash.update(chunk));
    stream.on("error", reject);
    stream.on("end", () => resolve(hash.digest("hex")));
  });
}

/**
 * The verified installer for `version` in `folder` (the node downloaded it
 * there with SHA256SUMS and its signature). Throws if anything is off.
 */
async function verifiedInstaller(folder, kind, version, { publicKey = RELEASE_PUBLIC_KEY } = {}) {
  if (!ASSET_NAMES[kind]) throw new Error("This copy of Airgap can't update itself");
  if (!/^\d+(\.\d+){1,3}$/.test(String(version || ""))) throw new Error("bad version");
  const name = ASSET_NAMES[kind](version);
  const file = path.join(folder, name);
  const sums = fs.readFileSync(path.join(folder, "SHA256SUMS"), "utf8");
  const sig = fs.readFileSync(path.join(folder, "SHA256SUMS.minisig"), "utf8");
  verifyMinisig(Buffer.from(sums, "utf8"), sig, publicKey);
  const want = expectedSha256(sums, name);
  if (!want) throw new Error("The signed checksums don't list this installer");
  const stat = fs.lstatSync(file);
  if (!stat.isFile()) throw new Error("The update isn't a file");
  if ((await sha256File(file)) !== want) throw new Error("The update doesn't match the signed checksum");
  return file;
}

/** How this copy of Airgap updates itself: "deb", "nsis", "dmg" or "" (it can't). */
function installKind({ platform = process.platform, packaged = true, execPath = process.execPath } = {}) {
  if (!packaged) return "";
  if (platform === "win32") return "nsis";
  if (platform === "darwin") return macAppBundle(execPath) ? "dmg" : "";
  if (platform === "linux") {
    // Installed from the .deb (in /opt/Airgap, listed by dpkg).
    return fs.existsSync("/var/lib/dpkg/info/airgap.list") && execPath.startsWith("/opt/") ? "deb" : "";
  }
  return "";
}

/** /Applications/Airgap.app for …/Airgap.app/Contents/MacOS/Airgap. */
function macAppBundle(execPath = process.execPath) {
  const bundle = path.resolve(execPath, "..", "..", "..");
  return bundle.endsWith(".app") ? bundle : "";
}

/** Run a program and collect its output (no shell). */
function run(spawn, cmd, args, { timeout = 10 * 60_000 } = {}) {
  return new Promise((resolve) => {
    let out = "";
    let child;
    try {
      child = spawn(cmd, args, { stdio: ["ignore", "pipe", "pipe"], windowsHide: true });
    } catch (e) {
      resolve({ code: -1, out: String(e.message || e) });
      return;
    }
    const keep = (c) => { out = (out + c.toString("utf8")).slice(-4000); };
    child.stdout?.on("data", keep);
    child.stderr?.on("data", keep);
    const timer = setTimeout(() => { try { child.kill(); } catch (_) { /* gone */ } }, timeout);
    child.on("error", (e) => { clearTimeout(timer); resolve({ code: -1, out: String(e.message || e) }); });
    child.on("close", (code) => { clearTimeout(timer); resolve({ code: code ?? -1, out }); });
  });
}

/**
 * macOS: copy Airgap.app out of the disk image next to this one, ready to
 * swap in. Returns the shell script (and its arguments) that swaps it in
 * once this app has quit and opens it, or throws (the caller then opens the
 * disk image for you to drag it over).
 */
async function stageMacUpdate(spawn, dmg, bundle, pid) {
  const parent = path.dirname(bundle);
  if (bundle.includes("/AppTranslocation/") || bundle.startsWith("/Volumes/")) {
    throw new Error("Airgap runs from the disk image or a quarantine copy, not from Applications");
  }
  fs.accessSync(parent, fs.constants.W_OK); // (throws: not allowed to replace it)
  const mount = fs.mkdtempSync(path.join(require("os").tmpdir(), "airgap-update-"));
  const staged = path.join(parent, `.Airgap-update-${process.hrtime.bigint()}.app`);
  const attach = await run(spawn, "/usr/bin/hdiutil",
    ["attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mount, dmg]);
  if (attach.code !== 0) throw new Error(`Couldn't open the disk image: ${attach.out.trim()}`);
  try {
    const app = path.join(mount, "Airgap.app");
    if (!fs.existsSync(app)) throw new Error("The disk image has no Airgap.app");
    const copy = await run(spawn, "/usr/bin/ditto", [app, staged]);
    if (copy.code !== 0) throw new Error(`Couldn't copy the new Airgap: ${copy.out.trim()}`);
    const check = await run(spawn, "/usr/bin/codesign", ["--verify", "--deep", "--strict", staged]);
    if (check.code !== 0) throw new Error(`The new Airgap's code signature is broken: ${check.out.trim()}`);
  } catch (e) {
    fs.rmSync(staged, { recursive: true, force: true });
    throw e;
  } finally {
    await run(spawn, "/usr/bin/hdiutil", ["detach", mount, "-force"]);
    try {
      fs.rmdirSync(mount); // (empty once detached; left alone if it isn't)
    } catch (_) { /* still mounted: macOS clears its temp folder */ }
  }
  return macSwap(pid, staged, bundle);
}

/** The shell script (and its arguments) that waits (up to a minute) for
 * this Airgap to quit, swaps the new bundle in, opens it; puts the old one
 * back if the swap fails. */
function macSwap(pid, staged, bundle, open = "/usr/bin/open") {
  const script = [
    'i=0; while kill -0 "$1" 2>/dev/null && [ $i -lt 600 ]; do sleep 0.1; i=$((i+1)); done',
    'old="$3.old-$$"',
    'if mv "$3" "$old" && mv "$2" "$3"; then rm -rf "$old"; else',
    '  if [ -d "$old" ] && [ ! -e "$3" ]; then mv "$old" "$3"; fi; rm -rf "$2"; fi',
    '"$4" "$3"',
  ].join("\n");
  return { cmd: "/bin/sh", args: ["-c", script, "airgap-update", String(pid), staged, bundle, open] };
}

/** Linux: the command that starts this app again once this copy (``pid``)
 * has quit (waiting up to a minute), as an ordinary process. Not
 * app.relaunch(): Chromium starts that copy with "no new privileges" set,
 * and such a process can never run pkexec, the password prompt that
 * installs an update (every in-app update failed at once, "no permission
 * given", without asking). */
function relaunchCommand(pid, execPath, args) {
  const script = [
    'i=0; while kill -0 "$1" 2>/dev/null && [ $i -lt 600 ]; do sleep 0.1; i=$((i+1)); done',
    'shift',
    'exec "$@"',
  ].join("\n");
  return { cmd: "/bin/sh", args: ["-c", script, "airgap-relaunch", String(pid), execPath, ...args] };
}

/** Linux: install the .deb with apt (pkexec asks for your password). */
async function installDeb(spawn, deb) {
  const apt = fs.existsSync("/usr/bin/apt-get");
  const args = apt
    ? ["/usr/bin/apt-get", "install", "-y", "--allow-downgrades", "-o", "Dpkg::Options::=--force-confold", deb]
    : ["/usr/bin/dpkg", "-i", deb];
  const result = await run(spawn, "pkexec", args);
  if (result.code === 0) return { ok: true };
  if (result.code === 126 || result.code === 127) {
    return { ok: false, cancelled: true, message: "The update wasn't installed (no permission given)." };
  }
  return { ok: false, message: `The update couldn't be installed: ${result.out.trim().split("\n").slice(-3).join(" ")}` };
}

module.exports = {
  ASSET_NAMES,
  RELEASE_PUBLIC_KEY,
  blake2b512,
  expectedSha256,
  installDeb,
  installKind,
  macAppBundle,
  macSwap,
  relaunchCommand,
  sha256File,
  stageMacUpdate,
  verifiedInstaller,
  verifyMinisig,
};
