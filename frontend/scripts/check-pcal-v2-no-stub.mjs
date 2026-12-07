// Run after `vite build`.
import { readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

// The stub's query token and a voucher ID from its fixtures survive minification.
const markers = ["pcal_stub", "PINV-26-04190"];

export function checkBuild(outputDir) {
  if (!statSync(outputDir, { throwIfNoEntry: false })?.isDirectory()) {
    return `Build output directory is missing at ${outputDir}. Run vite build first.`;
  }

  for (const file of readdirSync(outputDir, {
    recursive: true,
    withFileTypes: true,
  })) {
    if (!file.isFile()) continue;
    const filePath = path.join(file.parentPath, file.name);
    const content = readFileSync(filePath);
    const marker = markers.find((value) => content.includes(value));
    if (marker) {
      return `${path.relative(
        outputDir,
        filePath
      )} contains stub marker "${marker}".`;
    }
  }
  return null;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const outputDir = fileURLToPath(
    new URL("../../jarvis/public/frontend", import.meta.url)
  );
  const problem = checkBuild(outputDir);
  if (problem) {
    console.error(`check-pcal-v2-no-stub: ${problem}`);
    process.exitCode = 1;
  } else {
    console.log(
      "check-pcal-v2-no-stub: ok (no stub markers in the build output)"
    );
  }
}
