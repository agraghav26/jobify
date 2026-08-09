import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { JSDOM } from "jsdom";

test("a transient missing active tab is bounded and recoverable without re-pairing", async () => {
  const html = await readFile(
    path.join(process.cwd(), "extension/src/sidepanel/sidepanel.html"),
    "utf8",
  );
  const dom = new JSDOM(html, { url: "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/sidepanel.html" });
  const previous = new Map<string, PropertyDescriptor | undefined>();
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    Event: dom.window.Event,
    HTMLElement: dom.window.HTMLElement,
    HTMLInputElement: dom.window.HTMLInputElement,
    HTMLButtonElement: dom.window.HTMLButtonElement,
  })) {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, value });
  }

  let pairingStateCalls = 0;
  let activeTargetCalls = 0;
  const target = {
    platform: "greenhouse",
    sourceScope: "fixture-board",
    sourceJobId: "12345",
    canonicalUrl: "https://job-boards.greenhouse.io/fixture-board/jobs/12345",
  };
  previous.set("chrome", Object.getOwnPropertyDescriptor(globalThis, "chrome"));
  Object.defineProperty(globalThis, "chrome", {
    configurable: true,
    value: {
      runtime: {
        sendMessage: async (message: { type: string }) => {
          if (message.type === "GET_PAIRING_STATE") {
            pairingStateCalls += 1;
            return {
              ok: true,
              value: {
                paired: true,
                origin: "http://127.0.0.1:8000",
                installationId: "installation-1",
                pairingId: "pairing-1",
                extensionVersion: "0.5.6",
              },
            };
          }
          if (message.type === "GET_SESSION") {
            return { ok: true, value: { bridge_enabled: true, profile_ready: true } };
          }
          if (message.type === "GET_ACTIVE_TARGET") {
            activeTargetCalls += 1;
            if (activeTargetCalls <= 4) return { ok: false, error: "active_tab_unavailable" };
            return { ok: true, value: { tabId: 42, target } };
          }
          return { ok: false, error: "unexpected_test_message" };
        },
      },
    },
  });

  try {
    await import("../src/sidepanel/sidepanel");
    await waitUntil(() => activeTargetCalls === 4);

    const retry = dom.window.document.getElementById("refresh-target-button") as HTMLButtonElement;
    const preview = dom.window.document.getElementById("preview-button") as HTMLButtonElement;
    const status = dom.window.document.getElementById("target-status") as HTMLElement;
    assert.equal(retry.hidden, false);
    assert.equal(preview.disabled, true);
    assert.match(status.textContent ?? "", /pairing is still saved/i);

    retry.click();
    await waitUntil(() => activeTargetCalls === 5 && preview.disabled === false);

    assert.equal(pairingStateCalls, 1);
    assert.equal(retry.hidden, true);
    assert.match(status.textContent ?? "", /Greenhouse · fixture-board · job 12345/);
  } finally {
    dom.window.close();
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else Reflect.deleteProperty(globalThis, name);
    }
  }
});

async function waitUntil(predicate: () => boolean): Promise<void> {
  const deadline = Date.now() + 2_500;
  while (!predicate()) {
    if (Date.now() >= deadline) throw new Error("sidepanel_test_timeout");
    await new Promise((resolve) => { setTimeout(resolve, 10); });
  }
}
