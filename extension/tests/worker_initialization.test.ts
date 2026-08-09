import assert from "node:assert/strict";
import test from "node:test";
import { installationId } from "../src/background/service_worker";

test("fresh installation ID initialization is single-flight", async () => {
  const originalChrome = Object.getOwnPropertyDescriptor(globalThis, "chrome");
  let releaseRead!: () => void;
  const readGate = new Promise<void>((resolve) => { releaseRead = resolve; });
  let getCalls = 0;
  let setCalls = 0;
  let failFirstRead = true;
  const stored: Record<string, unknown> = {};

  Object.defineProperty(globalThis, "chrome", {
    configurable: true,
    value: {
      storage: {
        local: {
          get: async () => {
            getCalls += 1;
            if (failFirstRead) {
              await readGate;
              failFirstRead = false;
              throw new Error("temporary_storage_failure");
            }
            return { ...stored };
          },
          set: async (values: Record<string, unknown>) => {
            setCalls += 1;
            Object.assign(stored, values);
          },
        },
      },
    },
  });

  try {
    const failedConcurrent = Array.from({ length: 12 }, () => installationId());
    releaseRead();
    const failedResults = await Promise.allSettled(failedConcurrent);
    assert.equal(getCalls, 1);
    assert.equal(setCalls, 0);
    assert.ok(failedResults.every((result) => (
      result.status === "rejected" && result.reason instanceof Error &&
      result.reason.message === "temporary_storage_failure"
    )));

    const concurrent = Array.from({ length: 12 }, () => installationId());
    const ids = await Promise.all(concurrent);

    assert.equal(new Set(ids).size, 1);
    assert.match(ids[0]!, /^[0-9a-f-]{36}$/);
    assert.equal(getCalls, 2);
    assert.equal(setCalls, 1);
    assert.equal(await installationId(), ids[0]);
    assert.equal(getCalls, 2);
    assert.equal(setCalls, 1);
  } finally {
    if (originalChrome) Object.defineProperty(globalThis, "chrome", originalChrome);
    else Reflect.deleteProperty(globalThis, "chrome");
  }
});
