import assert from "node:assert/strict";
import test from "node:test";
import { fetchWithTimeout, readBoundedResponse } from "../src/background/service_worker";

test("a chunked response without Content-Length is capped incrementally", async () => {
  let aborted = false;
  const response = new Response(new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new Uint8Array([1, 2, 3]));
      controller.enqueue(new Uint8Array([4, 5, 6]));
      controller.close();
    },
  }));
  await assert.rejects(
    readBoundedResponse(response, 5, "bridge_response_too_large", () => { aborted = true; }),
    /bridge_response_too_large/,
  );
  assert.equal(aborted, true);
});

test("the fetch timeout remains active while a response body is streaming", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (_input, init) => {
    const signal = init?.signal;
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new Uint8Array([1]));
        signal?.addEventListener("abort", () => {
          controller.error(new DOMException("aborted", "AbortError"));
        }, { once: true });
      },
    });
    return new Response(stream);
  };
  try {
    await assert.rejects(
      fetchWithTimeout(
        "http://127.0.0.1:8000/test",
        { method: "GET" },
        (response, abort) => readBoundedResponse(
          response, 1024, "bridge_response_too_large", abort,
        ),
        20,
      ),
      /bridge_unreachable/,
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});
