import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import path from "node:path";
import test from "node:test";

const root = process.cwd();

test("manifest uses only reviewed permissions and has no persistent ATS access", async () => {
  const manifest = JSON.parse(await readFile(path.join(root, "extension/manifest.json"), "utf8")) as Record<string, unknown>;
  assert.deepEqual(manifest.permissions, ["activeTab", "scripting", "storage", "sidePanel"]);
  assert.equal(manifest.minimum_chrome_version, "116");
  assert.equal("host_permissions" in manifest, false);
  assert.deepEqual(manifest.optional_host_permissions, ["http://127.0.0.1/*"]);
  assert.deepEqual(Object.keys(manifest.commands as object), ["open-reviewed-autofill"]);
  for (const forbidden of ["content_scripts", "externally_connectable", "web_accessible_resources"]) {
    assert.equal(forbidden in manifest, false);
  }
});

test("portal bridge has no submit primitive and exactly one guarded structural click", async () => {
  const paths = [
    "extension/src/content/form_bridge.ts",
    "extension/src/core/fill.ts",
    "extension/src/core/undo.ts",
    "extension/src/adapters/greenhouse_v1.ts",
    "extension/src/adapters/lever_v1.ts",
  ];
  const source = (await Promise.all(paths.map((item) => readFile(path.join(root, item), "utf8")))).join("\n");
  assert.doesNotMatch(source, /\brequestSubmit\s*\(/);
  assert.doesNotMatch(source, /\.submit\s*\(/);
  assert.doesNotMatch(source, /new\s+SubmitEvent\b/);
  assert.doesNotMatch(source, /chrome\.tabs\.update\s*\(/);
  assert.equal((source.match(/\.click\s*\(\s*\)/g) ?? []).length, 1);
  assert.match(source, /safeStructuralButton\(button, descriptor\.label\)/);
  assert.match(source, /button\.type === "button"/);
  assert.match(source, /!button\.hasAttribute\("formaction"\)/);
});

test("production protocol cannot carry generic selectors, scripts, URLs, or submit operations", async () => {
  const source = await readFile(path.join(root, "extension/src/core/protocol.ts"), "utf8");
  assert.match(source, /forbidden_fill_action_key/);
  for (const forbidden of ["selector", "script", "url", "click", "submit", "html"]) {
    assert.match(source, new RegExp(`"${forbidden}"`));
  }
});

test("rollback provenance stays internal while normal undo remains count-only", async () => {
  const undo = await readFile(path.join(root, "extension/src/core/undo.ts"), "utf8");
  const content = await readFile(path.join(root, "extension/src/content/form_bridge.ts"), "utf8");
  const worker = await readFile(path.join(root, "extension/src/background/service_worker.ts"), "utf8");
  assert.match(undo, /undo\(\): \{ restored: number; failed: number \}/);
  assert.match(undo, /rollback\(\): RollbackResult/);
  assert.match(content, /const outcome = lastUndo\.undo\(\)/);
  assert.doesNotMatch(content, /failedActionIds/);
  assert.match(worker, /return \{ restored: Number\(outcome\.restored\), failed: Number\(outcome\.failed\), recorded \}/);
});

test("sidepanel renders mutation and audit failures before any result report retry", async () => {
  const panel = await readFile(path.join(root, "extension/src/sidepanel/sidepanel.ts"), "utf8");
  const html = await readFile(path.join(root, "extension/src/sidepanel/sidepanel.html"), "utf8");
  assert.match(html, /Some fields may still be changed\./);
  assert.match(html, /The local fill audit was not recorded\./);
  assert.match(panel, /affectedActionLabels\(state\.approval\?\.actions \?\? \[\], result\.appliedActionIds\)/);
  assert.match(panel, /state\.resultIdempotencyKey \?\?= crypto\.randomUUID\(\)/);
  assert.match(panel, /if \(!state\.active \|\| !state\.captured \|\| !state\.approval \|\| state\.fillResult\) return/);
  assert.ok(panel.indexOf("renderResult(state.fillResult)") < panel.indexOf("await reportCurrentResult()"));
});

test("Chromium-authenticated bridge reads use POST without relaxing exact-origin checks", async () => {
  const worker = await readFile(path.join(root, "extension/src/background/service_worker.ts"), "utf8");
  assert.match(
    worker,
    /case "GET_SESSION":[\s\S]*?bridgeJson\("\/session", \{ method: "POST" \}\)/,
  );
  assert.doesNotMatch(worker, /bridgeJson\("\/session", \{ method: "GET" \}\)/);
  assert.match(
    worker,
    /previews\/\$\{approval\.previewId\}\/document\/\$\{action\.documentKind\}`,[\s\S]*?method: "POST"/,
  );
  assert.match(worker, /Authorization: `Bearer \$\{pairing\.accessToken\}`/);
  assert.match(worker, /"X-Jobify-Installation": pairing\.installationId/);
  assert.match(worker, /"X-Jobify-Protocol": String\(PROTOCOL_VERSION\)/);
});

test("the toolbar action grants temporary active-tab access before opening", async () => {
  const worker = await readFile(path.join(root, "extension/src/background/service_worker.ts"), "utf8");
  assert.match(worker, /chrome\.action\.onClicked\.addListener\(\(tab\) =>/);
  assert.match(worker, /chrome\.sidePanel\.open\(\{ tabId: tab\.id \}\)/);
  assert.match(worker, /setPanelBehavior\(\{ openPanelOnActionClick: false \}\)/);
  assert.doesNotMatch(worker, /openPanelOnActionClick: true/);
});
