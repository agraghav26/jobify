import assert from "node:assert/strict";
import test from "node:test";
import { classifyField, groupSemanticKey, normalizeFieldText } from "../src/core/field_policy";

function classify(label: string, name = "field", type = "text") {
  return classifyField({ label, name, id: name, autocomplete: "", type, tagName: "INPUT" });
}

test("normalization is deterministic and removes only presentation noise", () => {
  assert.equal(normalizeFieldText("  First\u00a0Name *  "), "first name");
  assert.equal(normalizeFieldText("Will you require sponsorship?"), "will you require sponsorship");
});

test("known, review, sensitive, prohibited, and exact-screening fields fail closed", () => {
  assert.deepEqual(classify("First Name"), {
    semanticKey: "first_name", classification: "ready", screeningQuestion: false,
  });
  assert.equal(classify("Work authorization").classification, "review");
  assert.equal(classify("Gender identity").classification, "sensitive");
  assert.equal(classify("Have you ever been convicted of an offence?").classification, "sensitive");
  assert.equal(classify("Previous salary").classification, "sensitive");
  assert.equal(classify("Disability signature", "eeo[disabilitySignature]").classification, "unsupported");
  assert.equal(classify("I acknowledge the privacy policy").classification, "unsupported");
  for (const label of [
    "I hereby attest that my answers are accurate",
    "Applicant declaration",
    "Consent to the background check",
    "Accept the terms",
    "Government identification number",
    "National ID number",
    "Taxpayer identification number",
    "Aadhaar number",
    "PAN card",
    "Permanent account number",
  ]) assert.equal(classify(label).classification, "unsupported", label);
  for (const label of ["Age", "Citizenship", "Nationality", "Citizen of India"]) {
    assert.equal(classify(label).classification, "sensitive", label);
  }
  for (const label of ["Interview stage", "Recruiting agency", "Programming language"]) {
    assert.equal(classify(label).classification, "review", label);
  }
  assert.deepEqual(classify("Describe a saved factual item"), {
    semanticKey: null, classification: "review", screeningQuestion: true,
  });
  assert.equal(classify("Resume/CV", "resume", "file").semanticKey, "resume");
  assert.equal(classify("Portfolio", "portfolio", "file").classification, "unsupported");
});

test("dynamic employment and education semantics are exact and group-aware", () => {
  assert.deepEqual(groupSemanticKey("Current employer", "employment[0][employer]", "employment"), {
    key: "employment.employer", classification: "ready",
  });
  assert.deepEqual(groupSemanticKey("Job title", "employment[0][title]", "employment"), {
    key: "employment.title", classification: "ready",
  });
  assert.deepEqual(groupSemanticKey("School", "education[0][school]", "education"), {
    key: "education.institution", classification: "ready",
  });
  assert.deepEqual(groupSemanticKey("GPA", "education[0][gpa]", "education"), {
    key: "education.gpa", classification: "review",
  });
  assert.equal(groupSemanticKey("Unrecognized narrative", "custom", "employment"), null);
});
