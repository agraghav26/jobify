import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { parseApplicationTarget } from "../src/urls/application_target";

interface Cases {
  valid: Array<{
    url: string;
    platform: "greenhouse" | "lever";
    source_scope: string;
    source_job_id: string;
    canonical_url: string;
  }>;
  invalid: string[];
}

test("strictly parses only direct supported Greenhouse and Lever application URLs", async () => {
  const cases = JSON.parse(
    await readFile(path.join(process.cwd(), "tests/fixtures/ats_application_url_cases.json"), "utf8"),
  ) as Cases;
  for (const item of cases.valid) {
    assert.deepEqual(parseApplicationTarget(item.url), {
      platform: item.platform,
      sourceScope: item.source_scope,
      sourceJobId: item.source_job_id,
      canonicalUrl: item.canonical_url,
    }, item.url);
  }
  for (const url of cases.invalid) assert.equal(parseApplicationTarget(url), null, url);
});
