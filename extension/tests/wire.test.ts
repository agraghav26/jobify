import assert from "node:assert/strict";
import test from "node:test";
import { assertFillAction, type FormInventory } from "../src/core/protocol";
import { toWireInventory } from "../src/core/wire";

test("wire inventory uses strict snake_case while preserving fingerprint inputs", () => {
  const inventory: FormInventory = {
    adapter: "greenhouse_v1",
    target: {
      platform: "greenhouse",
      sourceScope: "sample",
      sourceJobId: "123",
      canonicalUrl: "https://boards.greenhouse.io/sample/jobs/123",
    },
    fields: [{
      fieldId: "a".repeat(64), semanticKey: "first_name", classificationHint: "ready",
      controlType: "text", label: "First Name", required: true, disabled: false,
      readonly: false, nonblank: false, valueDigest: "b".repeat(64), optionDigest: null,
      options: [], groupKind: null, groupIndex: null,
    }],
    structuralControls: [{
      action: "add_employment_section", controlId: "add_employment_section:0", label: "add employment",
    }],
    formFingerprint: "c".repeat(64),
    capturedAt: "2026-08-06T00:00:00.000Z",
  };
  const wire = toWireInventory(inventory);
  assert.deepEqual(wire.structural_controls, [{
    action: "add_employment_section", control_id: "add_employment_section:0", label: "add employment",
  }]);
  assert.equal(wire.fields[0]?.field_id, "a".repeat(64));
  assert.equal("fieldId" in wire.fields[0]!, false);
});

test("fill actions reject any generic selector or submit capability", () => {
  const safe = {
    actionId: "a".repeat(64), kind: "set_text", fieldId: "b".repeat(64),
    semanticKey: "first_name", classification: "ready", displayLabel: "First Name",
    value: "Saved", expectedValueDigest: "c".repeat(64),
  };
  assert.doesNotThrow(() => assertFillAction(safe));
  for (const property of ["selector", "script", "url", "click", "submit", "html"]) {
    assert.throws(() => assertFillAction({ ...safe, [property]: "forbidden" }), /forbidden_fill_action_key/);
  }
});

test("select actions require one exact normalized visible option label", () => {
  const select = {
    actionId: "d".repeat(64), kind: "set_select", fieldId: "e".repeat(64),
    semanticKey: "screening:answer", classification: "review", displayLabel: "Saved answer",
    optionValueHash: "f".repeat(64), optionDisplayLabel: "yes",
    expectedValueDigest: "1".repeat(64), expectedOptionDigest: "2".repeat(64),
  };
  assert.doesNotThrow(() => assertFillAction(select));
  const { optionDisplayLabel: _omitted, ...missing } = select;
  assert.throws(() => assertFillAction(missing), /invalid_option_display_label/);
  assert.throws(
    () => assertFillAction({ ...select, optionDisplayLabel: " Yes " }),
    /invalid_option_display_label/,
  );
});
