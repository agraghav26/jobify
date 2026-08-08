import assert from "node:assert/strict";
import test from "node:test";
import {
  classifyField,
  groupSemanticKey,
  isAllowedSemanticKey,
  normalizeFieldText,
} from "../src/core/field_policy";

function classify(label: string, name = "field", type = "text", autocomplete = "") {
  return classifyField({ label, name, id: name, autocomplete, type, tagName: "INPUT" });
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

test("split and combined phone semantics require explicit context", () => {
  assert.deepEqual(classify("Country code", "dial_code", "text", "section-app tel-country-code"), {
    semanticKey: "phone_country", classification: "ready", screeningQuestion: false,
  });
  assert.deepEqual(classify("Phone number", "phone", "tel", "tel-national"), {
    semanticKey: "phone_national_number", classification: "ready", screeningQuestion: false,
  });
  assert.equal(classify("Phone country code").semanticKey, "phone_country");
  assert.equal(classify("National phone number").semanticKey, "phone_national_number");
  assert.equal(classify("Phone", "phone", "tel", "tel").semanticKey, "phone");
  assert.deepEqual(classify("Country code", "country_code"), {
    semanticKey: null, classification: "review", screeningQuestion: true,
  });
});

test("country code and country name representations remain distinct", () => {
  assert.equal(classify("Country", "country", "text", "country").semanticKey, "country");
  assert.equal(
    classify("Country", "country_name", "text", "country-name").semanticKey,
    "country_name",
  );
  assert.equal(classify("Country").semanticKey, "country_name");
});

test("country-specific declarations are scoped only for exact recognized names", () => {
  for (const [country, code] of [
    ["India", "IN"],
    ["the United States", "US"],
    ["Canada", "CA"],
    ["the United Kingdom", "GB"],
    ["Australia", "AU"],
    ["Germany", "DE"],
  ]) {
    assert.deepEqual(classify(`Are you legally authorized to work in ${country}?`), {
      semanticKey: `work_authorization:${code}`, classification: "review", screeningQuestion: false,
    });
  }
  assert.deepEqual(classify("Will you require visa sponsorship to work in the United Kingdom?"), {
    semanticKey: "sponsorship:GB", classification: "review", screeningQuestion: false,
  });
  assert.deepEqual(classify("Are you authorized to work in the U.S.?"), {
    semanticKey: "work_authorization:US", classification: "review", screeningQuestion: false,
  });
  assert.deepEqual(classify("Will you now or in the future require sponsorship to work in Canada?"), {
    semanticKey: "sponsorship:CA", classification: "review", screeningQuestion: false,
  });
  assert.equal(isAllowedSemanticKey("work_authorization:IN", "review"), true);
  assert.equal(isAllowedSemanticKey("sponsorship:US", "review"), true);
  assert.equal(isAllowedSemanticKey("work_authorization:in", "review"), false);
  assert.equal(isAllowedSemanticKey("other_declaration:IN", "review"), false);
});

test("unrecognized declaration wording remains dedicated review, never ordinary screening", () => {
  assert.deepEqual(classify("Are you authorized to work in Singapore?"), {
    semanticKey: "work_authorization", classification: "review", screeningQuestion: false,
  });
  assert.deepEqual(classify("Please describe your authorization to work in France"), {
    semanticKey: "work_authorization", classification: "review", screeningQuestion: false,
  });
  assert.deepEqual(classify("Will employment sponsorship be required in Japan?"), {
    semanticKey: "sponsorship", classification: "review", screeningQuestion: false,
  });
  assert.deepEqual(classify("Please review the sponsorship agreement"), {
    semanticKey: null, classification: "review", screeningQuestion: true,
  });
  assert.deepEqual(classify("Tell us why you want to work in India"), {
    semanticKey: null, classification: "review", screeningQuestion: true,
  });
});
