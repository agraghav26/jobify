import { build } from "esbuild";
import { mkdir, readdir, rm } from "node:fs/promises";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const extensionDir = path.resolve(scriptDir, "..");
const testDir = path.join(extensionDir, "tests");
const outputDir = path.join(extensionDir, ".test-dist");

await rm(outputDir, { recursive: true, force: true });
await mkdir(outputDir, { recursive: true });
const tests = (await readdir(testDir))
  .filter((name) => name.endsWith(".test.ts"))
  .sort()
  .map((name) => path.join(testDir, name));
if (!tests.length) throw new Error("no extension tests found");

await build({
  entryPoints: tests,
  outdir: outputDir,
  outExtension: { ".js": ".mjs" },
  bundle: true,
  packages: "external",
  platform: "node",
  format: "esm",
  target: "node20",
  charset: "utf8",
  legalComments: "none",
  minify: false,
  sourcemap: false,
  logLevel: "warning",
});

await build({
  entryPoints: [path.join(testDir, "browser_harness.ts")],
  outfile: path.join(outputDir, "browser_harness.js"),
  bundle: true,
  platform: "browser",
  format: "iife",
  target: "chrome116",
  charset: "utf8",
  legalComments: "none",
  minify: false,
  sourcemap: false,
  logLevel: "warning",
});

const builtTests = (await readdir(outputDir))
  .filter((name) => name.endsWith(".test.mjs"))
  .sort()
  .map((name) => path.join(outputDir, name));
const child = spawn(process.execPath, ["--test", ...builtTests], {
  cwd: path.resolve(extensionDir, ".."),
  stdio: "inherit",
  env: { ...process.env, TZ: "UTC" },
});
const exitCode = await new Promise((resolve, reject) => {
  child.once("error", reject);
  child.once("exit", (code, signal) => signal ? reject(new Error(`tests terminated by ${signal}`)) : resolve(code ?? 1));
});
process.exitCode = exitCode;
