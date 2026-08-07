import assert from "node:assert/strict";
import test from "node:test";
import { canonicalJson, planFingerprint, sha256Hex, valueDigest } from "../src/core/fingerprint";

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
    documentHashes: ["c".repeat(64), "b".repeat(64)],
    actionIds: ["first", "second"],
  };
  const fingerprint = await planFingerprint(base);
  assert.equal(fingerprint, await planFingerprint({ ...base, documentHashes: [...base.documentHashes].reverse() }));
  assert.notEqual(fingerprint, await planFingerprint({ ...base, actionIds: [...base.actionIds].reverse() }));
});
