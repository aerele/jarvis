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

  // Node 18.16 does not support recursive readdirSync or Dirent.parentPath.
  const directories = [outputDir];
  while (directories.length) {
    const directory = directories.pop();
    for (const file of readdirSync(directory, { withFileTypes: true })) {
      const filePath = path.join(directory, file.name);
      if (file.isDirectory()) directories.push(filePath);
      if (!file.isFile()) continue;
      const content = readFileSync(filePath);
      const marker = markers.find((value) => content.includes(value));
      if (marker) {
        return `${path.relative(
          outputDir,
          filePath
        )} contains stub marker "${marker}".`;
      }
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
