import assert from "node:assert/strict";
import test from "node:test";
import { applyApprovedPlan } from "../src/core/fill";
import { sha256Hex } from "../src/core/fingerprint";
import { inventoryDocument } from "../src/core/inventory";
import type { FillAction } from "../src/core/protocol";
import { parseApplicationTarget } from "../src/urls/application_target";
import { extensionFixture, fixture, withDom } from "./helpers";

const salt = "b".repeat(64);
const url = "https://job-boards.greenhouse.io/sample-board/jobs/987654";

test("fills approved blank text with normal events and can undo in page memory", async () => {
  await withDom(await fixture("greenhouse_basic.html"), url, async () => {
    const snapshot = await inventoryDocument({ document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt });
    const field = snapshot.inventory.fields.find((item) => item.semanticKey === "first_name")!;
    const input = snapshot.fields.get(field.fieldId) as HTMLInputElement;
    const events: string[] = [];
    for (const name of ["input", "change", "blur"]) input.addEventListener(name, () => events.push(name));
    let submitted = 0;
    document.querySelector("form")!.addEventListener("submit", (event) => { submitted += 1; event.preventDefault(); });
    const action: FillAction = {
      actionId: "c".repeat(64),
      kind: "set_text",
      fieldId: field.fieldId,
      semanticKey: "first_name",
      classification: "ready",
      displayLabel: "First Name",
      value: "Saved Given Name",
      expectedValueDigest: field.valueDigest,
    };
    const outcome = await applyApprovedPlan({
      snapshot,
      expectedFormFingerprint: snapshot.inventory.formFingerprint,
      actions: [action],
      sensitiveActionIds: new Set(),
      documents: {},
    });
    assert.equal(outcome.result.status, "filled");
    assert.equal(input.value, "Saved Given Name");
    assert.deepEqual(events, ["input", "change", "blur"]);
    assert.equal(submitted, 0);
    assert.deepEqual(outcome.undo?.undo(), { restored: 1, failed: 0 });
    assert.equal(input.value, "");
    assert.equal(submitted, 0);
  });
});

test("fills approved split-phone controls without touching submit", async () => {
  await withDom(await fixture("greenhouse_country_phone.html"), url, async () => {
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    const country = snapshot.inventory.fields.find(
      (item) => snapshot.fields.get(item.fieldId)?.id === "dial-code",
    )!;
    const national = snapshot.inventory.fields.find(
      (item) => snapshot.fields.get(item.fieldId)?.id === "national-phone",
    )!;
    const authorization = snapshot.inventory.fields.find(
      (item) => snapshot.fields.get(item.fieldId)?.id === "india-authorization",
    )!;
    const countryElement = snapshot.fields.get(country.fieldId) as HTMLSelectElement;
    const nationalElement = snapshot.fields.get(national.fieldId) as HTMLInputElement;
    const authorizationElement = snapshot.fields.get(authorization.fieldId) as HTMLSelectElement;
    let submitted = 0;
    document.querySelector("form")!.addEventListener("submit", (event) => {
      submitted += 1;
      event.preventDefault();
    });
    const actions: FillAction[] = [
      {
        actionId: "8".repeat(64), kind: "set_select", fieldId: country.fieldId,
        semanticKey: "phone_country", classification: "ready", displayLabel: country.label,
        optionValueHash: await sha256Hex("+91"), optionDisplayLabel: "india +91",
        expectedValueDigest: country.valueDigest, expectedOptionDigest: country.optionDigest!,
      },
      {
        actionId: "9".repeat(64), kind: "set_text", fieldId: national.fieldId,
        semanticKey: "phone_national_number", classification: "ready", displayLabel: national.label,
        value: "9876543210", expectedValueDigest: national.valueDigest,
      },
      {
        actionId: "a".repeat(64), kind: "set_select", fieldId: authorization.fieldId,
        semanticKey: "work_authorization:IN", classification: "review", displayLabel: authorization.label,
        optionValueHash: await sha256Hex("yes"), optionDisplayLabel: "yes",
        expectedValueDigest: authorization.valueDigest,
        expectedOptionDigest: authorization.optionDigest!,
      },
    ];
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions,
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "filled");
    assert.equal(countryElement.value, "+91");
    assert.equal(nationalElement.value, "9876543210");
    assert.equal(authorizationElement.value, "yes");
    assert.equal(submitted, 0);
    assert.deepEqual(outcome.undo?.undo(), { restored: 3, failed: 0 });
    assert.equal(countryElement.value, "");
    assert.equal(nationalElement.value, "");
    assert.equal(authorizationElement.value, "");
    assert.equal(submitted, 0);
  });
});

test("Undo preserves a manual edit made after Jobify filled the field", async () => {
  await withDom(await fixture("greenhouse_basic.html"), url, async () => {
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    const field = snapshot.inventory.fields.find((item) => item.semanticKey === "first_name")!;
    const input = snapshot.fields.get(field.fieldId) as HTMLInputElement;
    const action: FillAction = {
      actionId: "0".repeat(64), kind: "set_text", fieldId: field.fieldId,
      semanticKey: "first_name", classification: "ready", displayLabel: "First Name",
      value: "Saved Given Name", expectedValueDigest: field.valueDigest,
    };
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions: [action],
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "filled");
    input.value = "Applicant manual edit";
    assert.deepEqual(outcome.undo?.undo(), { restored: 0, failed: 1 });
    assert.equal(input.value, "Applicant manual edit");
  });
});

test("a changed form fingerprint produces zero mutations", async () => {
  await withDom(await fixture("greenhouse_basic.html"), url, async () => {
    const target = parseApplicationTarget(url)!;
    const original = await inventoryDocument({ document, locationUrl: url, target, sessionSalt: salt });
    const originalField = original.inventory.fields.find((item) => item.semanticKey === "first_name")!;
    (document.querySelector("#first_name") as HTMLInputElement).value = "Manual value";
    const current = await inventoryDocument({ document, locationUrl: url, target, sessionSalt: salt });
    const action: FillAction = {
      actionId: "d".repeat(64),
      kind: "set_text",
      fieldId: originalField.fieldId,
      semanticKey: "first_name",
      classification: "ready",
      displayLabel: "First Name",
      value: "Saved value",
      expectedValueDigest: originalField.valueDigest,
    };
    const outcome = await applyApprovedPlan({
      snapshot: current,
      expectedFormFingerprint: original.inventory.formFingerprint,
      actions: [action], sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "stale");
    assert.equal((document.querySelector("#first_name") as HTMLInputElement).value, "Manual value");
  });
});

test("duplicate visible select labels fail closed before mutation", async () => {
  await withDom(await fixture("greenhouse_basic.html"), url, async () => {
    const select = document.querySelector("#question_100") as HTMLSelectElement;
    const duplicate = document.createElement("option");
    duplicate.textContent = "Yes";
    duplicate.value = "yes-duplicate";
    select.add(duplicate);
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    const field = snapshot.inventory.fields.find((item) => item.fieldId && snapshot.fields.get(item.fieldId) === select)!;
    const action: FillAction = {
      actionId: "5".repeat(64), kind: "set_select", fieldId: field.fieldId,
      semanticKey: field.semanticKey!, classification: "review", displayLabel: field.label,
      optionValueHash: await sha256Hex("yes"), optionDisplayLabel: "yes",
      expectedValueDigest: field.valueDigest, expectedOptionDigest: field.optionDigest!,
    };
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions: [action],
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "manual_fallback");
    assert.equal(outcome.result.reasonCode, "approved_option_label_missing_or_ambiguous");
    assert.equal(select.value, "");
    assert.equal(outcome.undo, null);
  });
});

test("a later-field event race rolls back earlier Jobify mutations", async () => {
  await withDom(await extensionFixture("stale_between_actions.html"), url, async () => {
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    const first = snapshot.inventory.fields.find((item) => item.semanticKey === "first_name")!;
    const last = snapshot.inventory.fields.find((item) => item.semanticKey === "last_name")!;
    const firstInput = snapshot.fields.get(first.fieldId) as HTMLInputElement;
    const lastInput = snapshot.fields.get(last.fieldId) as HTMLInputElement;
    firstInput.addEventListener("input", () => {
      if (firstInput.value === "Saved Given Name") lastInput.value = "Applicant changed this";
    });
    let submitted = 0;
    document.querySelector("form")!.addEventListener("submit", (event) => { submitted += 1; event.preventDefault(); });
    const actions: FillAction[] = [
      {
        actionId: "1".repeat(64), kind: "set_text", fieldId: first.fieldId,
        semanticKey: "first_name", classification: "ready", displayLabel: "First Name",
        value: "Saved Given Name", expectedValueDigest: first.valueDigest,
      },
      {
        actionId: "2".repeat(64), kind: "set_text", fieldId: last.fieldId,
        semanticKey: "last_name", classification: "ready", displayLabel: "Last Name",
        value: "Saved Family Name", expectedValueDigest: last.valueDigest,
      },
    ];
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions,
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "stale");
    assert.equal(outcome.result.reasonCode, "field_value_changed_during_fill");
    assert.equal(outcome.result.failedActionId, "2".repeat(64));
    assert.deepEqual(outcome.result.appliedActionIds, []);
    assert.equal(outcome.undo, null);
    assert.equal(firstInput.value, "");
    assert.equal(lastInput.value, "Applicant changed this");
    assert.equal(submitted, 0);
  });
});

test("a first action that throws after mutation is rolled back immediately", async () => {
  await withDom(await fixture("greenhouse_basic.html"), url, async () => {
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    const field = snapshot.inventory.fields.find((item) => item.semanticKey === "first_name")!;
    const input = snapshot.fields.get(field.fieldId) as HTMLInputElement;
    const dispatch = input.dispatchEvent.bind(input);
    let failOnce = true;
    input.dispatchEvent = (event: Event): boolean => {
      if (failOnce && event.type === "input") {
        failOnce = false;
        throw new Error("post_mutation_event_failed");
      }
      return dispatch(event);
    };
    const action: FillAction = {
      actionId: "6".repeat(64), kind: "set_text", fieldId: field.fieldId,
      semanticKey: "first_name", classification: "ready", displayLabel: "First Name",
      value: "Saved Given Name", expectedValueDigest: field.valueDigest,
    };
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions: [action],
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "stale");
    assert.equal(outcome.result.reasonCode, "post_mutation_event_failed");
    assert.deepEqual(outcome.result.appliedActionIds, []);
    assert.equal(input.value, "");
    assert.equal(outcome.undo, null);
  });
});

test("a handler that reverts the only filled field cannot produce filled", async () => {
  await withDom(await fixture("greenhouse_basic.html"), url, async () => {
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    const field = snapshot.inventory.fields.find((item) => item.semanticKey === "first_name")!;
    const input = snapshot.fields.get(field.fieldId) as HTMLInputElement;
    input.addEventListener("input", () => {
      if (input.value === "Saved Given Name") input.value = "";
    });
    const action: FillAction = {
      actionId: "7".repeat(64), kind: "set_text", fieldId: field.fieldId,
      semanticKey: "first_name", classification: "ready", displayLabel: "First Name",
      value: "Saved Given Name", expectedValueDigest: field.valueDigest,
    };
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions: [action],
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "stale");
    assert.equal(outcome.result.reasonCode, "field_result_changed_during_fill");
    assert.equal(input.value, "");
  });
});

test("a later action changing an earlier field fails the final live fence", async () => {
  await withDom(await fixture("greenhouse_basic.html"), url, async () => {
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    const first = snapshot.inventory.fields.find((item) => item.semanticKey === "first_name")!;
    const last = snapshot.inventory.fields.find((item) => item.semanticKey === "last_name")!;
    const firstInput = snapshot.fields.get(first.fieldId) as HTMLInputElement;
    const lastInput = snapshot.fields.get(last.fieldId) as HTMLInputElement;
    lastInput.addEventListener("input", () => {
      if (lastInput.value === "Saved Family Name") firstInput.value = "ATS transformed earlier field";
    });
    const actions: FillAction[] = [
      {
        actionId: "8".repeat(64), kind: "set_text", fieldId: first.fieldId,
        semanticKey: "first_name", classification: "ready", displayLabel: "First Name",
        value: "Saved Given Name", expectedValueDigest: first.valueDigest,
      },
      {
        actionId: "9".repeat(64), kind: "set_text", fieldId: last.fieldId,
        semanticKey: "last_name", classification: "ready", displayLabel: "Last Name",
        value: "Saved Family Name", expectedValueDigest: last.valueDigest,
      },
    ];
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions,
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "manual_fallback");
    assert.equal(outcome.result.reasonCode, "stale_rollback_incomplete");
    assert.deepEqual(outcome.result.appliedActionIds, ["8".repeat(64)]);
    assert.equal(firstInput.value, "ATS transformed earlier field");
    assert.equal(lastInput.value, "");
  });
});

test("an incomplete automatic rollback reports sanitized manual fallback", async () => {
  await withDom(await extensionFixture("stale_between_actions.html"), url, async () => {
    const snapshot = await inventoryDocument({
      document, locationUrl: url, target: parseApplicationTarget(url)!, sessionSalt: salt,
    });
    const first = snapshot.inventory.fields.find((item) => item.semanticKey === "first_name")!;
    const last = snapshot.inventory.fields.find((item) => item.semanticKey === "last_name")!;
    const firstInput = snapshot.fields.get(first.fieldId) as HTMLInputElement;
    const lastInput = snapshot.fields.get(last.fieldId) as HTMLInputElement;
    firstInput.addEventListener("input", () => {
      if (firstInput.value === "Saved Given Name") lastInput.value = "Applicant changed this";
      if (firstInput.value === "") firstInput.value = "ATS prevented restoration";
    });
    const actions: FillAction[] = [
      {
        actionId: "3".repeat(64), kind: "set_text", fieldId: first.fieldId,
        semanticKey: "first_name", classification: "ready", displayLabel: "First Name",
        value: "Saved Given Name", expectedValueDigest: first.valueDigest,
      },
      {
        actionId: "4".repeat(64), kind: "set_text", fieldId: last.fieldId,
        semanticKey: "last_name", classification: "ready", displayLabel: "Last Name",
        value: "Saved Family Name", expectedValueDigest: last.valueDigest,
      },
    ];
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions,
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "manual_fallback");
    assert.equal(outcome.result.reasonCode, "stale_rollback_incomplete");
    assert.equal(outcome.result.failedActionId, "4".repeat(64));
    assert.deepEqual(outcome.result.appliedActionIds, ["3".repeat(64)]);
    assert.equal(outcome.undo, null);
    assert.equal(firstInput.value, "ATS prevented restoration");
    assert.equal(lastInput.value, "Applicant changed this");
  });
});

test("structural controls are exact, never submit, and require re-preview", async () => {
  const dynamicUrl = "https://boards.greenhouse.io/sample_board/jobs/1234567";
  await withDom(await fixture("greenhouse_dynamic.html"), dynamicUrl, async () => {
    const form = document.querySelector("form")!;
    let submitted = 0;
    form.addEventListener("submit", (event) => { submitted += 1; event.preventDefault(); });
    document.querySelector("#add-employment")!.addEventListener("click", () => {
      const section = document.createElement("section");
      section.className = "employment-entry";
      section.dataset.jobifySection = "employment";
      section.innerHTML = '<label>Job title <input name="employment[1][title]"></label>';
      form.insertBefore(section, document.querySelector("#add-employment"));
    });
    const snapshot = await inventoryDocument({
      document, locationUrl: dynamicUrl, target: parseApplicationTarget(dynamicUrl)!, sessionSalt: salt,
    });
    const control = snapshot.inventory.structuralControls.find((item) => item.action === "add_employment_section")!;
    const action: FillAction = {
      actionId: "e".repeat(64), kind: "add_employment_section", controlId: control.controlId,
      classification: "ready", displayLabel: "Add another position",
    };
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions: [action],
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.requiresRepreview, true);
    assert.equal(form.querySelectorAll(".employment-entry").length, 2);
    assert.equal(submitted, 0);
    assert.deepEqual(outcome.undo?.undo(), { restored: 1, failed: 0 });
    assert.equal(form.querySelectorAll(".employment-entry").length, 1);
  });
});

test("a previewed structural label changed to Submit or Delete is never clicked", async () => {
  const dynamicUrl = "https://boards.greenhouse.io/sample_board/jobs/1234567";
  for (const changedLabel of ["Submit application", "Delete employment"]) {
    await withDom(await fixture("greenhouse_dynamic.html"), dynamicUrl, async () => {
      const snapshot = await inventoryDocument({
        document, locationUrl: dynamicUrl, target: parseApplicationTarget(dynamicUrl)!, sessionSalt: salt,
      });
      const control = snapshot.inventory.structuralControls.find((item) => item.action === "add_employment_section")!;
      const button = snapshot.structuralControls.get(control.controlId)!;
      let clicks = 0;
      button.addEventListener("click", () => { clicks += 1; });
      button.textContent = changedLabel;
      const action: FillAction = {
        actionId: "c".repeat(64), kind: "add_employment_section", controlId: control.controlId,
        classification: "ready", displayLabel: "Add another position",
      };
      const outcome = await applyApprovedPlan({
        snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions: [action],
        sensitiveActionIds: new Set(), documents: {},
      });
      assert.equal(outcome.result.status, "stale", changedLabel);
      assert.equal(outcome.result.reasonCode, "structural_control_changed", changedLabel);
      assert.equal(clicks, 0, changedLabel);
      assert.equal(document.querySelectorAll(".employment-entry").length, 1, changedLabel);
    });
  }
});

test("a structural click adding multiple empty sections rolls back to zero residue", async () => {
  const dynamicUrl = "https://boards.greenhouse.io/sample_board/jobs/1234567";
  await withDom(await fixture("greenhouse_dynamic.html"), dynamicUrl, async () => {
    const form = document.querySelector("form")!;
    const button = document.querySelector("#add-employment") as HTMLButtonElement;
    button.addEventListener("click", () => {
      for (let index = 0; index < 2; index += 1) {
        const section = document.createElement("section");
        section.className = "employment-entry";
        section.dataset.jobifySection = "employment";
        section.innerHTML = `<label>Job title <input name="employment[${index + 1}][title]"></label>`;
        form.insertBefore(section, button);
      }
    });
    const snapshot = await inventoryDocument({
      document, locationUrl: dynamicUrl, target: parseApplicationTarget(dynamicUrl)!, sessionSalt: salt,
    });
    const control = snapshot.inventory.structuralControls.find((item) => item.action === "add_employment_section")!;
    const action: FillAction = {
      actionId: "a".repeat(64), kind: "add_employment_section", controlId: control.controlId,
      classification: "ready", displayLabel: "Add another position",
    };
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions: [action],
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "stale");
    assert.equal(outcome.result.reasonCode, "structural_result_not_exact");
    assert.deepEqual(outcome.result.appliedActionIds, []);
    assert.equal(form.querySelectorAll(".employment-entry").length, 1);
    assert.equal(outcome.undo, null);
  });
});

test("a nonempty unexpected structural section reports exact incomplete provenance", async () => {
  const dynamicUrl = "https://boards.greenhouse.io/sample_board/jobs/1234567";
  await withDom(await fixture("greenhouse_dynamic.html"), dynamicUrl, async () => {
    const form = document.querySelector("form")!;
    const button = document.querySelector("#add-employment") as HTMLButtonElement;
    button.addEventListener("click", () => {
      for (let index = 0; index < 2; index += 1) {
        const section = document.createElement("section");
        section.className = "employment-entry";
        section.dataset.jobifySection = "employment";
        section.innerHTML = `<label>Job title <input value="${index ? "ATS default" : ""}"></label>`;
        form.insertBefore(section, button);
      }
    });
    const snapshot = await inventoryDocument({
      document, locationUrl: dynamicUrl, target: parseApplicationTarget(dynamicUrl)!, sessionSalt: salt,
    });
    const control = snapshot.inventory.structuralControls.find((item) => item.action === "add_employment_section")!;
    const action: FillAction = {
      actionId: "b".repeat(64), kind: "add_employment_section", controlId: control.controlId,
      classification: "ready", displayLabel: "Add another position",
    };
    const outcome = await applyApprovedPlan({
      snapshot, expectedFormFingerprint: snapshot.inventory.formFingerprint, actions: [action],
      sensitiveActionIds: new Set(), documents: {},
    });
    assert.equal(outcome.result.status, "manual_fallback");
    assert.equal(outcome.result.reasonCode, "stale_rollback_incomplete");
    assert.deepEqual(outcome.result.appliedActionIds, [action.actionId]);
    assert.equal(form.querySelectorAll(".employment-entry").length, 2);
    assert.equal(outcome.undo, null);
  });
});
