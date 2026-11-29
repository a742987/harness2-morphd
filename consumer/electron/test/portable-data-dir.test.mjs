// Headless functional tests for the portable data-dir launch arguments
// (PRD §4.3 / FR-C15): --data-dir <path> / --portable, with precedence
// --data-dir > --portable > MORPHD_HOME > %USERPROFILE%\.morphd.
// dist/engine.js is pure Node (no electron import), so this never launches a GUI.
import { strict as assert } from "node:assert";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import process from "node:process";
import test from "node:test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const { homeDir } = await import(new URL("../dist/engine.js", import.meta.url).href);

function withRuntime(argv, homeEnv, body) {
  const savedArgv = process.argv;
  const hadEnv = Object.prototype.hasOwnProperty.call(process.env, "MORPHD_HOME");
  const savedEnv = process.env.MORPHD_HOME;
  try {
    process.argv = ["C:\\apps\\electron.exe", ...argv];
    if (homeEnv === undefined) delete process.env.MORPHD_HOME;
    else process.env.MORPHD_HOME = homeEnv;
    return body();
  } finally {
    process.argv = savedArgv;
    if (hadEnv) process.env.MORPHD_HOME = savedEnv;
    else delete process.env.MORPHD_HOME;
  }
}

test("no flags: MORPHD_HOME wins over the %USERPROFILE% default and is trimmed", () => {
  const got = withRuntime([], "  D:\\stick\\morphd-home  ", () => homeDir());
  assert.equal(got, "D:\\stick\\morphd-home");
});

test("no flags and no env: falls back to ~/.morphd", () => {
  const got = withRuntime([], undefined, () => homeDir());
  assert.equal(got, join(homedir(), ".morphd"));
});

test("--data-dir with an absolute path beats --portable and MORPHD_HOME", () => {
  const abs = process.platform === "win32" ? "D:\\usb\\morphd-data" : "/usb/morphd-data";
  const got = withRuntime(["--data-dir", abs, "--portable"], "C:\\ignored", () => homeDir());
  assert.equal(got, resolve(abs));
});

test("--data-dir with a relative path resolves against the current directory", () => {
  const got = withRuntime(["--data-dir", "morphd-data"], "C:\\ignored", () => homeDir());
  assert.equal(got, resolve("morphd-data"));
  assert.ok(dirname(got) === process.cwd());
});

test("--portable is exe-relative and beats MORPHD_HOME", () => {
  const got = withRuntime(["--portable"], "C:\\ignored", () => homeDir());
  assert.equal(got, join(dirname(process.execPath), "morphd-data"));
});

test("empty --data-dir value falls through to MORPHD_HOME", () => {
  const got = withRuntime(["--data-dir", ""], "D:\\env\\home", () => homeDir());
  assert.equal(got, "D:\\env\\home");
});

test("--data-dir as the last argument (missing value) falls through to the default", () => {
  const got = withRuntime(["--data-dir"], undefined, () => homeDir());
  assert.equal(got, join(homedir(), ".morphd"));
});

test("--data-dir immediately followed by another flag falls through to --portable", () => {
  const got = withRuntime(["--data-dir", "--portable"], undefined, () => homeDir());
  assert.equal(got, join(dirname(process.execPath), "morphd-data"));
});

test("malformed argv never crashes homeDir()", () => {
  for (const argv of [[], ["--data-dir"], ["--data-dir", "--host", "dsh"], ["--portable2"], ["--"]]) {
    assert.doesNotThrow(() => withRuntime(argv, undefined, () => homeDir()));
  }
});

test("--portable prefers PORTABLE_EXECUTABLE_DIR (electron-builder portable wrapper)", () => {
  // The packaged portable exe extracts into a temp dir; the wrapper sets
  // PORTABLE_EXECUTABLE_DIR to the REAL exe folder (e.g. on the USB stick).
  const saved = process.env.PORTABLE_EXECUTABLE_DIR;
  try {
    process.env.PORTABLE_EXECUTABLE_DIR = "E:\\stick\\morphd";
    const got = withRuntime(["--portable"], "C:\\ignored", () => homeDir());
    assert.equal(got, join("E:\\stick\\morphd", "morphd-data"));
    process.env.PORTABLE_EXECUTABLE_DIR = "   ";
    const trimmed = withRuntime(["--portable"], undefined, () => homeDir());
    assert.equal(trimmed, join(dirname(process.execPath), "morphd-data"));
  } finally {
    if (saved === undefined) delete process.env.PORTABLE_EXECUTABLE_DIR;
    else process.env.PORTABLE_EXECUTABLE_DIR = saved;
  }
});

test("main.ts threads the argv-aware homeDir() into every consumer", () => {
  const main = readFileSync(fileURLToPath(new URL("../src/main.ts", import.meta.url)), "utf8");
  assert.match(main, /const home = homeDir\(\);/);
  assert.match(main, /spawnEngine\(\[[^\]]*\], home\)/);
  assert.match(main, /spawnHostWrapper\(host, home\)/);
  assert.match(main, /readServer\(home\)/);
});
