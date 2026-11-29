// Headless source/config assertions: exact release artifact names, no-admin
// packaging, window security baseline, and the degraded-tray UI contract.
import { strict as assert } from "node:assert";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import test from "node:test";

const root = new URL("../", import.meta.url);
const pkg = JSON.parse(readFileSync(fileURLToPath(new URL("package.json", root)), "utf8"));
const main = readFileSync(fileURLToPath(new URL("src/main.ts", root)), "utf8");

test("release artifacts use the exact required names (portable required, NSIS optional)", () => {
  assert.equal(pkg.build.portable.artifactName, "harness2-morphd-portable.${ext}");
  assert.equal(pkg.build.nsis.artifactName, "harness2-morphd-setup.${ext}");
  assert.deepEqual(pkg.build.win.target, ["nsis", "portable"]);
});

test("no admin rights and no per-machine writes (zero-residue portability)", () => {
  assert.equal(pkg.build.win.requestedExecutionLevel, "asInvoker");
  assert.equal(pkg.build.nsis.perMachine, false);
  // Deletion of the data dir is the uninstall path for the portable exe, so the
  // installer must not wipe shared app data behind the user's back either.
  assert.equal(pkg.build.nsis.deleteAppDataOnUninstall, false);
});

test("window keeps the sandbox baseline", () => {
  assert.match(main, /contextIsolation:\s*true/);
  assert.match(main, /nodeIntegration:\s*false/);
  assert.match(main, /sandbox:\s*true/);
});

test("degraded-tray flag is set only on genuine tray failure, never on user choice", () => {
  // The flag is the shell↔UI contract for PRD §4.5 / FR-C17 ("no fake tray"):
  // dataset.noTray === '1' → the Web UI renders the degradation banner.
  assert.match(main, /document\.documentElement\.dataset\.noTray = '1'/);
  // It lives inside the `if (!tray.start())` failure branch only …
  assert.match(main, /if \(!tray\.start\(\)\) \{[\s\S]{0,900}?dataset\.noTray/);
  // … and that whole branch is unreachable when the user disabled the tray
  // (settings.cadence.tray_enabled === false) or in config-only mode.
  assert.match(main, /trayEnabled = settings\.cadence\?\.tray_enabled !== false/);
  assert.match(main, /if \(mode !== "config" && trayEnabled\) \{/);
  // Exactly one statement in the shell sets the flag.
  assert.equal([...main.matchAll(/dataset\.noTray = '1'/g)].length, 1);
});
