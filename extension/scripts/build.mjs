import { build } from "esbuild";
import { cp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const extensionDir = path.resolve(scriptDir, "..");
const outputDir = path.join(extensionDir, "dist");
const testOutputDir = path.join(extensionDir, ".test-dist");

await rm(outputDir, { recursive: true, force: true });
await mkdir(path.join(outputDir, "background"), { recursive: true });
await mkdir(path.join(outputDir, "content"), { recursive: true });
await mkdir(path.join(outputDir, "sidepanel"), { recursive: true });
await mkdir(testOutputDir, { recursive: true });

const manifest = JSON.parse(await readFile(path.join(extensionDir, "manifest.json"), "utf8"));
validateManifest(manifest);
await writeFile(
  path.join(outputDir, "manifest.json"),
  `${JSON.stringify(manifest, null, 2)}\n`,
  { encoding: "utf8", mode: 0o644 },
);

const common = {
  bundle: true,
  charset: "utf8",
  legalComments: "none",
  minify: false,
  sourcemap: false,
  target: "chrome116",
  treeShaking: true,
  logLevel: "warning",
};

await build({
  ...common,
  entryPoints: [path.join(extensionDir, "src/background/service_worker.ts")],
  outfile: path.join(outputDir, "background/service_worker.js"),
  format: "esm",
  platform: "browser",
});
await build({
  ...common,
  entryPoints: [path.join(extensionDir, "src/content/form_bridge.ts")],
  outfile: path.join(outputDir, "content/form_bridge.js"),
  format: "iife",
  platform: "browser",
});
await build({
  ...common,
  entryPoints: [path.join(extensionDir, "src/sidepanel/sidepanel.ts")],
  outfile: path.join(outputDir, "sidepanel/sidepanel.js"),
  format: "esm",
  platform: "browser",
});
await cp(
  path.join(extensionDir, "src/sidepanel/sidepanel.html"),
  path.join(outputDir, "sidepanel/sidepanel.html"),
);
await cp(
  path.join(extensionDir, "src/sidepanel/sidepanel.css"),
  path.join(outputDir, "sidepanel/sidepanel.css"),
);

// Browser acceptance harness: deliberately outside dist and excluded from packaging.
await build({
  ...common,
  entryPoints: [path.join(extensionDir, "tests/browser_harness.ts")],
  outfile: path.join(testOutputDir, "browser_harness.js"),
  format: "iife",
  platform: "browser",
});

function validateManifest(value) {
  const exactPermissions = ["activeTab", "scripting", "storage", "sidePanel"];
  if (JSON.stringify(value.permissions) !== JSON.stringify(exactPermissions)) {
    throw new Error("manifest permissions differ from the reviewed allowlist");
  }
  if (value.host_permissions || JSON.stringify(value.optional_host_permissions) !== JSON.stringify(["http://127.0.0.1/*"])) {
    throw new Error("only optional loopback host access is allowed");
  }
  for (const forbidden of ["content_scripts", "externally_connectable", "web_accessible_resources"]) {
    if (forbidden in value) throw new Error(`manifest must not declare ${forbidden}`);
  }
}
