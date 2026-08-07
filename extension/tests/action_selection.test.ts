import assert from "node:assert/strict";
import test from "node:test";
import {
  actionPreviewValue,
  affectedActionLabels,
  normalizeApprovedActionIds,
} from "../src/core/action_selection";
import type { FillAction } from "../src/core/protocol";

const actions: FillAction[] = [
  {
    actionId: "a".repeat(64), kind: "add_employment_section", controlId: "add_employment_section:0",
    classification: "ready", displayLabel: "Add employment",
  },
  {
    actionId: "b".repeat(64), kind: "set_text", fieldId: "c".repeat(64), semanticKey: "first_name",
    classification: "ready", displayLabel: "First name", value: "Saved", expectedValueDigest: "b".repeat(64),
  },
];

test("a selected structural action suppresses all value actions until re-preview", () => {
  assert.deepEqual(normalizeApprovedActionIds(actions, ["a".repeat(64), "b".repeat(64)]), ["a".repeat(64)]);
  assert.deepEqual(normalizeApprovedActionIds(actions, ["b".repeat(64)]), ["b".repeat(64)]);
});

test("incomplete rollback labels come only from approved action metadata", () => {
  assert.deepEqual(affectedActionLabels(actions, ["b".repeat(64)]), ["First name"]);
  assert.deepEqual(affectedActionLabels(actions, ["f".repeat(64)]), []);
});

test("ready, review, and sensitive select previews show the exact approved visible label", () => {
  for (const classification of ["ready", "review", "sensitive"] as const) {
    const action: FillAction = {
      actionId: "d".repeat(64), kind: "set_select", fieldId: "e".repeat(64),
      semanticKey: classification === "sensitive" ? "sensitive:citizenship" : "screening:answer",
      classification, displayLabel: "Saved answer", optionValueHash: "f".repeat(64),
      optionDisplayLabel: "yes", expectedValueDigest: "1".repeat(64),
      expectedOptionDigest: "2".repeat(64),
    };
    assert.equal(actionPreviewValue(action), "yes");
  }
});
