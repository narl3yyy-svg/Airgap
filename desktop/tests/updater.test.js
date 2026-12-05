// The desktop updater's checks (desktop/updater.js), without Electron:
//   node tests/updater.test.js
// BLAKE2b against Node's own, the real 0.19.3 release signature, forged or
// changed files refused, and a signed installer accepted only as signed.
"use strict";
const assert = require("assert");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");
const u = require("../updater");

let failed = 0;
async function test(name, fn) {
  try {
    await fn();
    console.log("ok:", name);
  } catch (e) {
    failed++;
    console.error("FAIL:", name, "\n ", e.stack || e);
  }
}

// A minisign key and signature made here (as scripts/release_sign.py does).
function testKey() {
  const { publicKey, privateKey } = crypto.generateKeyPairSync("ed25519");
  const raw = publicKey.export({ format: "der", type: "spki" }).subarray(-32);
  const keyId = crypto.randomBytes(8);
  return { privateKey, keyId, pub: Buffer.concat([Buffer.from("Ed"), keyId, raw]).toString("base64") };
}
function sign(key, data, trusted = "timestamp:1\tfile:SHA256SUMS\tprehashed") {
  const hash = crypto.createHash("blake2b512").update(data).digest();
  const sig = crypto.sign(null, hash, key.privateKey);
  const global = crypto.sign(null, Buffer.concat([sig, Buffer.from(trusted)]), key.privateKey);
  return ["untrusted comment: test", Buffer.concat([Buffer.from("ED"), key.keyId, sig]).toString("base64"),
    `trusted comment: ${trusted}`, global.toString("base64"), ""].join("\n");
}

(async () => {
  await test("BLAKE2b-512 matches Node's, every length around the block size", () => {
    assert.strictEqual(u.blake2b512(Buffer.from("abc")).toString("hex"),
      "ba80a53f981c4d0d6a2797b69f12f6e94c212f14685ac4b74b12bb6fdbffa2d1"
      + "7d87c5392aab792dc252d5de4533cc9518d38aa8dbf1925ab92386edd4009923");
    for (const n of [0, 1, 63, 64, 127, 128, 129, 255, 256, 257, 1000, 4096]) {
      const data = crypto.randomBytes(n);
      assert.strictEqual(u.blake2b512(data).toString("hex"),
        crypto.createHash("blake2b512").update(data).digest("hex"), `length ${n}`);
    }
  });

  const sums = fs.readFileSync(path.join(__dirname, "fixtures", "SHA256SUMS-0.19.3"));
  const sig = fs.readFileSync(path.join(__dirname, "fixtures", "SHA256SUMS-0.19.3.minisig"), "utf8");
  await test("the real 0.19.3 release signature verifies with the built-in key", () => {
    assert.match(u.verifyMinisig(sums, sig), /file:SHA256SUMS/);
  });
  await test("a changed SHA256SUMS is refused", () => {
    const changed = Buffer.from(sums);
    changed[10] ^= 1;
    assert.throws(() => u.verifyMinisig(changed, sig), /bad signature/);
  });
  await test("another key's signature is refused", () => {
    const other = testKey();
    assert.throws(() => u.verifyMinisig(sums, sign(other, sums)), /different key/);
  });
  await test("a changed trusted comment is refused", () => {
    assert.throws(() => u.verifyMinisig(sums, sig.replace(/^trusted comment: /m, "trusted comment: x")), /bad signature/);
  });
  await test("garbage isn't a signature", () => {
    assert.throws(() => u.verifyMinisig(sums, "hello"), /not a minisign/);
  });
  await test("the checksum line for a file", () => {
    assert.strictEqual(u.expectedSha256(sums.toString(), "Airgap-0.19.3-linux-amd64.deb"),
      "7add62ebea229a583ebbb7a079d752543a604efc240fdd15b5a265ce8100e91f");
    assert.strictEqual(u.expectedSha256(sums.toString(), "Airgap-0.19.3-linux-amd64"), null);
  });

  // An installer as the node leaves it: the file, SHA256SUMS and its signature.
  const key = testKey();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "airgap-updater-test-"));
  const release = (files, signer = key) => {
    fs.rmSync(dir, { recursive: true, force: true });
    fs.mkdirSync(dir);
    let list = "";
    for (const [name, data] of Object.entries(files)) {
      fs.writeFileSync(path.join(dir, name), data);
      list += `${crypto.createHash("sha256").update(data).digest("hex")}  ${name}\n`;
    }
    fs.writeFileSync(path.join(dir, "SHA256SUMS"), list);
    fs.writeFileSync(path.join(dir, "SHA256SUMS.minisig"), sign(signer, Buffer.from(list)));
  };
  const opts = { publicKey: key.pub };
  for (const [kind, name] of [["deb", "Airgap-9.9.9-linux-amd64.deb"],
    ["nsis", "Airgap-9.9.9-windows-x64-setup.exe"], ["dmg", "Airgap-9.9.9-macos-arm64.dmg"]]) {
    await test(`a signed installer is accepted (${kind})`, async () => {
      release({ [name]: crypto.randomBytes(300_000) });
      assert.strictEqual(await u.verifiedInstaller(dir, kind, "9.9.9", opts), path.join(dir, name));
    });
  }
  await test("an installer changed after signing is refused", async () => {
    release({ "Airgap-9.9.9-linux-amd64.deb": Buffer.from("real") });
    fs.writeFileSync(path.join(dir, "Airgap-9.9.9-linux-amd64.deb"), "evil");
    await assert.rejects(u.verifiedInstaller(dir, "deb", "9.9.9", opts), /signed checksum/);
  });
  await test("signed by another key: refused", async () => {
    release({ "Airgap-9.9.9-linux-amd64.deb": Buffer.from("x") }, testKey());
    await assert.rejects(u.verifiedInstaller(dir, "deb", "9.9.9", opts), /different key/);
  });
  await test("…and by the test key against the real release key: refused", async () => {
    release({ "Airgap-9.9.9-linux-amd64.deb": Buffer.from("x") });
    await assert.rejects(u.verifiedInstaller(dir, "deb", "9.9.9"), /different key/);
  });
  await test("an installer the signed list doesn't name: refused", async () => {
    release({ "Airgap-9.9.8-linux-amd64.deb": Buffer.from("x") });
    fs.writeFileSync(path.join(dir, "Airgap-9.9.9-linux-amd64.deb"), "x");
    await assert.rejects(u.verifiedInstaller(dir, "deb", "9.9.9", opts), /don't list/);
  });
  await test("a bad version or kind: refused", async () => {
    await assert.rejects(u.verifiedInstaller(dir, "deb", "../../etc", opts), /bad version/);
    await assert.rejects(u.verifiedInstaller(dir, "zip", "9.9.9", opts), /can't update itself/);
  });
  if (process.platform !== "win32") {
    await test("a symlink instead of the installer: refused", async () => {
      release({ "Airgap-9.9.9-linux-amd64.deb": Buffer.from("x") });
      const f = path.join(dir, "Airgap-9.9.9-linux-amd64.deb");
      fs.renameSync(f, `${f}.real`);
      fs.symlinkSync(`${f}.real`, f);
      await assert.rejects(u.verifiedInstaller(dir, "deb", "9.9.9", opts), /isn't a file/);
    });
  }
  fs.rmSync(dir, { recursive: true, force: true });

  await test("what updates itself: only an installed copy", () => {
    assert.strictEqual(u.installKind({ platform: "win32", packaged: true }), "nsis");
    assert.strictEqual(u.installKind({ platform: "win32", packaged: false }), "");
    assert.strictEqual(u.installKind({ platform: "darwin", execPath: "/Applications/Airgap.app/Contents/MacOS/Airgap" }), "dmg");
    assert.strictEqual(u.installKind({ platform: "darwin", execPath: "/tmp/airgap/electron" }), "");
    assert.strictEqual(u.installKind({ platform: "linux", execPath: "/home/me/airgap/electron" }), "");
  });

  // Linux: pkexec + apt; cancelling the password prompt isn't an error.
  const fakeSpawn = (code, out = "") => (cmd, args) => {
    fakeSpawn.calls.push([cmd, ...args]);
    const { EventEmitter } = require("events");
    const child = new EventEmitter();
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();
    child.kill = () => {};
    setImmediate(() => { child.stderr.emit("data", Buffer.from(out)); child.emit("close", code); });
    return child;
  };
  fakeSpawn.calls = [];
  await test("Linux: installed with apt through pkexec", async () => {
    const r = await u.installDeb(fakeSpawn(0), "/x/Airgap-9.9.9-linux-amd64.deb");
    assert.deepStrictEqual(r, { ok: true });
    const call = fakeSpawn.calls.at(-1);
    assert.strictEqual(call[0], "pkexec");
    assert.strictEqual(call.at(-1), "/x/Airgap-9.9.9-linux-amd64.deb");
  });
  await test("Linux: no password given → not installed, said plainly", async () => {
    const r = await u.installDeb(fakeSpawn(126), "/x/a.deb");
    assert.strictEqual(r.ok, false);
    assert.strictEqual(r.cancelled, true);
  });
  await test("Linux: apt fails → its last lines are shown", async () => {
    const r = await u.installDeb(fakeSpawn(100, "E: Could not get lock /var/lib/dpkg/lock-frontend\n"), "/x/a.deb");
    assert.strictEqual(r.ok, false);
    assert.match(r.message, /Could not get lock/);
  });

  if (process.platform !== "win32") {
    // macOS: the script that swaps the new Airgap.app in once the old one quit.
    const { spawnSync } = require("child_process");
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "airgap-swap-test-"));
    const bundle = path.join(root, "Airgap.app");
    const staged = path.join(root, ".Airgap-update-1.app");
    const opened = path.join(root, "opened");
    const fakeOpen = path.join(root, "open.sh");
    fs.writeFileSync(fakeOpen, `#!/bin/sh\necho "$1" > "${opened}"\n`, { mode: 0o755 });
    await test("macOS: the new app replaces the old one, then opens", () => {
      fs.mkdirSync(path.join(bundle, "Contents"), { recursive: true });
      fs.writeFileSync(path.join(bundle, "Contents", "v"), "old");
      fs.mkdirSync(path.join(staged, "Contents"), { recursive: true });
      fs.writeFileSync(path.join(staged, "Contents", "v"), "new");
      const { cmd, args } = u.macSwap(999999, staged, bundle, fakeOpen);
      const r = spawnSync(cmd, args, { encoding: "utf8", timeout: 20000 });
      assert.strictEqual(r.status, 0, r.stderr);
      assert.strictEqual(fs.readFileSync(path.join(bundle, "Contents", "v"), "utf8"), "new");
      assert.ok(!fs.existsSync(staged));
      assert.deepStrictEqual(fs.readdirSync(root).sort(), ["Airgap.app", "open.sh", "opened"]);
      assert.strictEqual(fs.readFileSync(opened, "utf8").trim(), bundle);
    });
    await test("macOS: a failed swap keeps the old app and opens it", () => {
      fs.rmSync(staged, { recursive: true, force: true }); // (nothing to swap in)
      fs.writeFileSync(path.join(bundle, "Contents", "v"), "old");
      const { cmd, args } = u.macSwap(999999, staged, bundle, fakeOpen);
      spawnSync(cmd, args, { encoding: "utf8", timeout: 20000 });
      assert.strictEqual(fs.readFileSync(path.join(bundle, "Contents", "v"), "utf8"), "old");
      assert.deepStrictEqual(fs.readdirSync(root).sort(), ["Airgap.app", "open.sh", "opened"]);
    });
    fs.rmSync(root, { recursive: true, force: true });
  }

  if (process.platform !== "win32") {
    await test("Linux: the app starts again only once the old copy has quit", async () => {
      const { spawn: spawnChild } = require("child_process");
      const root = fs.mkdtempSync(path.join(os.tmpdir(), "airgap-relaunch-"));
      const mark = path.join(root, "started");
      const old = spawnChild("/bin/sh", ["-c", "sleep 0.6"]);
      const { cmd, args } = u.relaunchCommand(old.pid, "/usr/bin/touch", [mark]);
      assert.strictEqual(cmd, "/bin/sh");
      const child = spawnChild(cmd, args, { stdio: "ignore" });
      await new Promise((r) => setTimeout(r, 300));
      assert.ok(!fs.existsSync(mark), "started while the old copy still ran");
      await new Promise((r) => child.on("close", r));
      assert.ok(fs.existsSync(mark), "never started");
      fs.rmSync(root, { recursive: true, force: true });
    });
  }

  console.log(failed ? `${failed} FAILED` : "UPDATER TESTS PASSED");
  process.exitCode = failed ? 1 : 0;
})();
