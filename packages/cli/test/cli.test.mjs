import { strict as assert } from "node:assert";
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import test from "node:test";

const cli = fileURLToPath(new URL("../dist/index.js", import.meta.url));

function fakeEngine(dir) {
  const script = join(dir, "engine.cmd");
  const log = join(dir, "calls.log");
  writeFileSync(script, `@echo off\r\necho %*>>"${log}"\r\nexit /b 0\r\n`);
  return { script, log };
}

function run(args, engine, extraEnv = {}) {
  return spawnSync(process.execPath, [cli, ...args], {
    encoding: "utf8",
    env: { ...process.env, MORPHD_ENGINE_BIN: engine, ...extraEnv },
    timeout: 30000,
  });
}

test("version and help do not need an engine", () => {
  const version = spawnSync(process.execPath, [cli, "--version"], { encoding: "utf8" });
  assert.equal(version.status, 0);
  assert.match(version.stdout, /^0\.6\.1/);
  const help = spawnSync(process.execPath, [cli, "help"], { encoding: "utf8" });
  assert.equal(help.status, 0);
  assert.match(help.stdout, /setup/);
  assert.match(help.stdout, /never runs sudo/);
});

test("doctor invokes the engine without leaking environment assumptions", () => {
  const dir = mkdtempSync(join(tmpdir(), "morphd-cli-"));
  const { script, log } = fakeEngine(dir);
  const result = run(["doctor"], script);
  assert.equal(result.status, 0, result.stderr);
  const calls = readFileSync(log, "utf8");
  assert.match(calls, /consumer-doctor/);
  assert.match(calls, /status/);
});

test("setup passes host and project through and --no-ui exits", () => {
  const dir = mkdtempSync(join(tmpdir(), "morphd-cli-"));
  const { script, log } = fakeEngine(dir);
  const result = run(["setup", "--host", "dsh", "--project", "/tmp/project", "--no-ui"], script);
  assert.equal(result.status, 0, result.stderr);
  assert.match(readFileSync(log, "utf8"), /setup --host dsh --project \/tmp\/project/);
  assert.match(result.stdout, /setup complete/);
});

test("uninstall reads the install manifest and removes each host", () => {
  const dir = mkdtempSync(join(tmpdir(), "morphd-cli-"));
  const { script, log } = fakeEngine(dir);
  const home = join(dir, "home");
  const manifest = JSON.stringify({ version: 1, hosts: [{ host: "dsh" }, { host: "claude-code" }] });
  writeFileSync(join(dir, "install.json"), manifest);
  // The engine receives the same home, so put the manifest in it.
  mkdirSync(home);
  copyFileSync(join(dir, "install.json"), join(home, "install.json"));
  const result = run(["uninstall", "--home", home], script);
  assert.equal(result.status, 0, result.stderr);
  const calls = readFileSync(log, "utf8");
  assert.match(calls, /uninstall --host dsh/);
  assert.match(calls, /uninstall --host claude-code/);
});

test("offline smoke: doctor and setup run against the local engine fixture with no registry access", () => {
  // Proves the documented offline procedure: with MORPHD_ENGINE_BIN pointing at the
  // local fixture, setup/doctor never need the npm registry or any network. PATH is
  // reduced to the temp dir so a hidden `npm` shell-out would not resolve, and the
  // registry env var points at an unroutable port.
  const dir = mkdtempSync(join(tmpdir(), "morphd-cli-offline-"));
  const { script, log } = fakeEngine(dir);
  const offlineEnv = {
    PATH: dir,
    npm_config_registry: "http://127.0.0.1:9/",
    npm_config_offline: "true",
  };
  const doctor = run(["doctor"], script, offlineEnv);
  assert.equal(doctor.status, 0, `doctor must work offline: ${doctor.stderr}`);
  assert.match(doctor.stdout, /doctor: checks complete/);
  const setup = run(["setup", "--yes", "--no-ui"], script, offlineEnv);
  assert.equal(setup.status, 0, `setup must work offline: ${setup.stderr}`);
  assert.match(readFileSync(log, "utf8"), /setup --yes/);
  assert.match(setup.stdout, /setup complete/);
});

test("help documents the setup confirmation and --yes", () => {
  const help = spawnSync(process.execPath, [cli, "help"], { encoding: "utf8" });
  assert.equal(help.status, 0);
  assert.match(help.stdout, /setup \[--host [^\]]*\] \[--project DIR\] \[--yes\]/);
  assert.match(help.stdout, /asks \[y\/N\] before adapting/);
});

test("missing platform package is actionable", () => {
  const result = spawnSync(process.execPath, [cli, "doctor"], {
    encoding: "utf8",
    env: { ...process.env, MORPHD_ENGINE_BIN: "/does/not/exist" },
  });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /missing file/);
});

test("invalid uninstall target never falls back to all hosts", () => {
  const dir = mkdtempSync(join(tmpdir(), "morphd-cli-"));
  const { script, log } = fakeEngine(dir);
  writeFileSync(join(dir, "install.json"), JSON.stringify({ hosts: [{ host: "dsh" }] }));
  for (const args of [["--host"], ["--host", "--delete-data"], ["--host", "bad"],
    ["--host=codex"], ["--host", "codex", "--host", "dsh"], ["--hos"]]) {
    const result = run(["uninstall", "--home", dir, ...args], script);
    assert.notEqual(result.status, 0, JSON.stringify(args));
    assert.match(result.stderr, /host/);
  }
  assert.throws(() => readFileSync(log), { code: "ENOENT" });
});
