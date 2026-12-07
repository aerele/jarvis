import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";
import { checkBuild } from "./check-pcal-v2-no-stub.mjs";

function tempDir(t) {
  const dir = mkdtempSync(path.join(tmpdir(), "pcal-v2-no-stub-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test("a missing build output directory fails", (t) => {
  const dir = path.join(tempDir(t), "missing");
  assert.match(checkBuild(dir), /Build output directory is missing.*missing/);
});

test("a clean build output directory passes", (t) => {
  const dir = tempDir(t);
  writeFileSync(path.join(dir, "index.js"), "export const total = 100;");
  assert.equal(checkBuild(dir), null);
});

for (const [file, marker] of [
  ["chunk.js", "pcal_stub"],
  ["chunk.json", "PINV-26-04190"],
]) {
  test(`a nested output file with ${marker} fails`, (t) => {
    const dir = tempDir(t);
    const assets = path.join(dir, "assets");
    mkdirSync(assets);
    writeFileSync(path.join(assets, file), JSON.stringify(marker));

    assert.equal(
      checkBuild(dir),
      `${path.join("assets", file)} contains stub marker "${marker}".`
    );
  });
}
