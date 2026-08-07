import assert from "node:assert/strict";
import test from "node:test";
import { assertCurrentWorkerEpoch } from "../src/core/worker_epoch";

test("an old worker epoch fences approval and fill before either can mutate", () => {
  const current = "worker-after-restart";
  let mutations = 0;
  const guarded = (provided: string): void => {
    assertCurrentWorkerEpoch(provided, current);
    mutations += 1;
  };
  for (const operation of ["approval", "fill"]) {
    assert.throws(
      () => guarded(`old-${operation}-worker`),
      /extension_restarted_repreview_required/,
    );
  }
  assert.equal(mutations, 0);
  guarded(current);
  assert.equal(mutations, 1);
});
