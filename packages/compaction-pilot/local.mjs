import { createHash } from "node:crypto";
import { closeSync, mkdirSync, openSync } from "node:fs";
import { join, resolve } from "node:path";

/** Persist one claim per scope and evaluation revision under a host-private directory. */
export function localEvidenceClaims(directory) {
  const root = resolve(directory);
  return (scope, revision) => {
    const keys = Object.keys(scope).sort();
    const serialized = JSON.stringify([keys.map(key => [key, scope[key]]), revision]);
    const name = createHash("sha256").update(serialized).digest("hex");
    mkdirSync(root, { recursive: true, mode: 0o700 });
    try {
      // Exclusive creation serializes concurrent claims. The empty file is the claim.
      closeSync(openSync(join(root, name), "wx", 0o600));
      return true;
    } catch (error) {
      if (error.code === "EEXIST") return false;
      throw error;
    }
  };
}
