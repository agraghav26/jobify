import assert from "node:assert/strict";
import test from "node:test";
import { isValidPairingCode, validateLoopbackOrigin } from "../src/core/pairing";

test("accepts only the UUID-dot-base64url pairing-code contract", () => {
  assert.equal(isValidPairingCode("123e4567-e89b-42d3-a456-426614174000.Abcd_efgh-1234567890"), true);
  assert.equal(isValidPairingCode("123e4567-e89b-42d3-a456-426614174000.short"), false);
  assert.equal(isValidPairingCode("123e4567-e89b-42d3-a456-426614174000.Abcd+/efgh1234567890"), false);
  assert.equal(isValidPairingCode("not-a-uuid.Abcd_efgh-1234567890"), false);
});

test("allows only an explicit IPv4 loopback HTTP origin with a port", () => {
  assert.equal(validateLoopbackOrigin("http://127.0.0.1:8000"), "http://127.0.0.1:8000");
  for (const value of [
    "http://localhost:8000", "https://127.0.0.1:8000", "http://127.0.0.1",
    "http://127.0.0.1:8000/path", "http://user@127.0.0.1:8000", "http://0.0.0.0:8000",
  ]) assert.throws(() => validateLoopbackOrigin(value), /invalid_jobify_origin/);
});
