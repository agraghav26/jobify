import assert from "node:assert/strict";
import test from "node:test";
import { canonicalJson, planFingerprint, sha256Hex, valueDigest } from "../src/core/fingerprint";
import {
  assertPreviewResponse,
  MAPPING_CONTRACT_VERSION,
} from "../src/core/protocol";

test("canonical JSON and hashes are stable", async () => {
  assert.equal(canonicalJson({ z: 1, a: { d: 4, b: 2 } }), '{"a":{"b":2,"d":4},"z":1}');
  assert.equal(await sha256Hex("jobify"), "79437881260ecc5de4ed42b3286f9de4797f58ae10aa39176e649e33c1b99df9");
  assert.equal(await valueDigest("private value", "a".repeat(64)), await valueDigest("private value", "a".repeat(64)));
  assert.notEqual(await valueDigest("private value", "a".repeat(64)), await valueDigest("private value", "b".repeat(64)));
});

test("plan fingerprint binds form, revision, documents, and ordered actions", async () => {
  const base = {
    formFingerprint: "a".repeat(64),
    profileRevisionId: "revision-1",
    applicationCountry: "IN",
    mappingContractVersion: 2,
    documentHashes: ["c".repeat(64), "b".repeat(64)],
    actionIds: ["first", "second"],
  };
  const fingerprint = await planFingerprint(base);
  // This value is also asserted through Python's canonical_hash contract.
  assert.equal(fingerprint, "d59cd727e1da8ec1ac3ad20aa7f679bff69f6c93ead6d0386ec827bc87639851");
  assert.equal(fingerprint, await planFingerprint({ ...base, documentHashes: [...base.documentHashes].reverse() }));
  assert.notEqual(fingerprint, await planFingerprint({ ...base, actionIds: [...base.actionIds].reverse() }));
  assert.notEqual(fingerprint, await planFingerprint({ ...base, applicationCountry: "US" }));
  assert.notEqual(fingerprint, await planFingerprint({ ...base, mappingContractVersion: 3 }));
});

test("protocol v2 accepts only its exact mapping contract", () => {
  const preview = {
    previewId: "preview-1",
    expiresAt: "2030-01-01T00:00:00Z",
    formFingerprint: "a".repeat(64),
    planFingerprint: "b".repeat(64),
    profileRevisionId: "revision-1",
    applicationCountry: null,
    mappingContractVersion: MAPPING_CONTRACT_VERSION,
    job: {},
    actions: [],
    unresolved: [],
  };
  assert.doesNotThrow(() => assertPreviewResponse(preview));
  for (const incompatible of [null, 1, 3, 2.5]) {
    assert.throws(
      () => assertPreviewResponse({
        ...preview,
        mappingContractVersion: incompatible,
      }),
      /invalid_mapping_contract_version/,
    );
  }
});
