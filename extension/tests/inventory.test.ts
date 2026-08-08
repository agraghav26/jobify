import assert from "node:assert/strict";
import test from "node:test";
import { inventoryDocument } from "../src/core/inventory";
import { parseApplicationTarget } from "../src/urls/application_target";
import { fixture, withDom } from "./helpers";

const salt = "a".repeat(64);

test("Greenhouse inventory excludes submit controls and classifies uploads and sensitive fields", async () => {
  const html = await fixture("greenhouse_basic.html");
  const url = "https://job-boards.greenhouse.io/sample-board/jobs/987654";
  await withDom(html, url, async () => {
    const target = parseApplicationTarget(url)!;
    const snapshot = await inventoryDocument({ document, locationUrl: url, target, sessionSalt: salt });
    assert.equal(snapshot.inventory.adapter, "greenhouse_v1");
    assert.equal(snapshot.inventory.fields.some((field) => field.semanticKey === "resume"), true);
    assert.equal(snapshot.inventory.fields.some((field) => field.semanticKey?.startsWith("sensitive:")), true);
    assert.equal(snapshot.inventory.fields.find((field) => field.label === "Current location")?.classificationHint, "unsupported");
    assert.equal(snapshot.inventory.fields.some((field) => field.label.includes("Submit application")), false);
    assert.equal(snapshot.inventory.fields.find((field) => field.label.includes("certify"))?.classificationHint, "unsupported");
    assert.match(snapshot.inventory.formFingerprint, /^[a-f0-9]{64}$/);
  });
});

test("Lever final type=button is never exposed as a structural or fill control", async () => {
  const html = await fixture("lever_basic.html");
  const url = "https://jobs.lever.co/sample-board/123e4567-e89b-42d3-a456-426614174000/apply";
  await withDom(html, url, async () => {
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    assert.equal(snapshot.inventory.adapter, "lever_v1");
    assert.deepEqual(snapshot.inventory.structuralControls, []);
    assert.equal(snapshot.fields.size, snapshot.inventory.fields.length);
    assert.equal(snapshot.inventory.fields.some((field) => field.semanticKey === "resume"), true);
    assert.equal(snapshot.inventory.fields.some((field) => field.semanticKey === "linkedin_url"), true);
    assert.equal(snapshot.inventory.fields.some((field) => field.semanticKey === "city"), true);
  });
});

test("dynamic groups receive ordered employment and education semantics", async () => {
  const html = await fixture("greenhouse_dynamic.html");
  const url = "https://boards.greenhouse.io/sample_board/jobs/1234567";
  await withDom(html, url, async () => {
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    const employer = snapshot.inventory.fields.find((field) => field.semanticKey === "employment.employer");
    const degree = snapshot.inventory.fields.find((field) => field.semanticKey === "education.degree");
    assert.equal(employer?.groupKind, "employment");
    assert.equal(employer?.groupIndex, 0);
    assert.equal(degree?.groupKind, "education");
    assert.equal(degree?.groupIndex, 0);
    assert.deepEqual(snapshot.inventory.structuralControls.map((item) => item.action).sort(), [
      "add_education_section", "add_employment_section",
    ]);
  });
});

test("unknown adapter roots fail closed", async () => {
  const html = await fixture("greenhouse_unknown_version.html");
  const url = "https://boards.greenhouse.io/sample_board/jobs/1234567";
  await withDom(html, url, async () => {
    await assert.rejects(
      inventoryDocument({ document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt }),
      /supported_application_form_not_found/,
    );
  });
});

test("Greenhouse inventory distinguishes split-phone fields and country-scoped declarations", async () => {
  const html = await fixture("greenhouse_country_phone.html");
  const url = "https://job-boards.greenhouse.io/sample-board/jobs/987654";
  await withDom(html, url, async () => {
    const target = parseApplicationTarget(url)!;
    const first = await inventoryDocument({ document, locationUrl: url, target, sessionSalt: salt });
    const byElementId = (id: string) => first.inventory.fields.find(
      (field) => first.fields.get(field.fieldId)?.id === id,
    );
    assert.equal(byElementId("dial-code")?.semanticKey, "phone_country");
    assert.equal(byElementId("national-phone")?.semanticKey, "phone_national_number");
    assert.equal(byElementId("ambiguous-code")?.semanticKey?.startsWith("screening:"), true);
    assert.equal(byElementId("india-authorization")?.semanticKey, "work_authorization:IN");
    assert.equal(byElementId("canada-sponsorship")?.semanticKey, "sponsorship:CA");
    assert.equal(byElementId("unrecognized-authorization")?.semanticKey, "work_authorization");
    assert.equal(byElementId("ordinary-question")?.semanticKey?.startsWith("screening:"), true);

    const repeat = await inventoryDocument({ document, locationUrl: url, target, sessionSalt: salt });
    assert.equal(repeat.inventory.formFingerprint, first.inventory.formFingerprint);
    document.querySelector("#dial-code")!.removeAttribute("autocomplete");
    const changed = await inventoryDocument({ document, locationUrl: url, target, sessionSalt: salt });
    assert.notEqual(changed.inventory.formFingerprint, first.inventory.formFingerprint);
    const changedDialCode = changed.inventory.fields.find(
      (field) => changed.fields.get(field.fieldId)?.id === "dial-code",
    );
    assert.equal(changedDialCode?.semanticKey?.startsWith("screening:"), true);
  });
});

test("Lever inventory recognizes explicit labels without broad country-code guessing", async () => {
  const html = await fixture("lever_country_phone.html");
  const url = "https://jobs.lever.co/sample-board/123e4567-e89b-42d3-a456-426614174000/apply";
  await withDom(html, url, async () => {
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    const semantics = snapshot.inventory.fields.map((field) => field.semanticKey);
    assert.equal(snapshot.inventory.adapter, "lever_v1");
    assert.equal(semantics.includes("phone_country"), true);
    assert.equal(semantics.includes("phone_national_number"), true);
    assert.equal(semantics.includes("work_authorization:US"), true);
    assert.equal(semantics.includes("sponsorship:GB"), true);
    assert.equal(semantics.includes("work_authorization"), true);
    assert.deepEqual(snapshot.inventory.structuralControls, []);
  });
});
