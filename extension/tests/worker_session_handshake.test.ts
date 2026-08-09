import assert from "node:assert/strict";
import test from "node:test";

type RuntimeListener = (
  message: unknown,
  sender: chrome.runtime.MessageSender,
  sendResponse: (response: unknown) => void,
) => boolean;

test("the production runtime session handler sends authenticated POST", async () => {
  const originalChrome = Object.getOwnPropertyDescriptor(globalThis, "chrome");
  const originalFetch = globalThis.fetch;
  const extensionId = "a".repeat(32);
  const extensionRoot = `chrome-extension://${extensionId}/`;
  const installationId = "11111111-1111-4111-8111-111111111111";
  const accessToken = "runtime-session-token";
  const stored: Record<string, unknown> = {
    jobify_installation_id_v1: installationId,
    jobify_pairing_v1: {
      origin: "http://127.0.0.1:17656",
      installationId,
      pairingId: "runtime-session-pairing",
      accessToken,
    },
  };
  let runtimeListener: RuntimeListener | undefined;
  let capturedUrl = "";
  let capturedInit: RequestInit | undefined;
  const passiveEvent = { addListener: (_listener: unknown) => undefined };

  Object.defineProperty(globalThis, "chrome", {
    configurable: true,
    value: {
      action: { onClicked: passiveEvent },
      commands: { onCommand: passiveEvent },
      runtime: {
        id: extensionId,
        getURL: (path: string) => `${extensionRoot}${path}`,
        onInstalled: passiveEvent,
        onStartup: passiveEvent,
        onMessage: {
          addListener: (listener: RuntimeListener) => { runtimeListener = listener; },
        },
      },
      sidePanel: {
        setPanelBehavior: async () => undefined,
        open: async () => undefined,
      },
      storage: {
        local: {
          get: async (key: string | string[]) => {
            const keys = Array.isArray(key) ? key : [key];
            return Object.fromEntries(keys.map((item) => [item, stored[item]]));
          },
          set: async (values: Record<string, unknown>) => { Object.assign(stored, values); },
          remove: async (key: string) => { delete stored[key]; },
          setAccessLevel: async () => undefined,
        },
      },
    },
  });
  globalThis.fetch = async (input, init) => {
    capturedUrl = String(input);
    capturedInit = init;
    const body = JSON.stringify({ bridge_enabled: true, profile_ready: true });
    return new Response(body, {
      status: 200,
      headers: {
        "Content-Length": String(new TextEncoder().encode(body).byteLength),
        "Content-Type": "application/json",
      },
    });
  };

  try {
    await import("../src/background/service_worker");
    assert.ok(runtimeListener);
    const response = await new Promise<unknown>((resolve) => {
      const keepAlive = runtimeListener!(
        { type: "GET_SESSION" },
        {
          id: extensionId,
          url: `${extensionRoot}sidepanel/sidepanel.html`,
        },
        resolve,
      );
      assert.equal(keepAlive, true);
    });

    assert.deepEqual(response, {
      ok: true,
      value: { bridge_enabled: true, profile_ready: true },
    });
    assert.equal(
      capturedUrl,
      "http://127.0.0.1:17656/api/extension/v2/session",
    );
    assert.equal(capturedInit?.method, "POST");
    assert.equal(capturedInit?.credentials, "omit");
    assert.equal(capturedInit?.redirect, "error");
    assert.equal(capturedInit?.referrerPolicy, "no-referrer");
    const headers = new Headers(capturedInit?.headers);
    assert.equal(headers.get("Authorization"), `Bearer ${accessToken}`);
    assert.equal(headers.get("X-Jobify-Installation"), installationId);
    assert.equal(headers.get("X-Jobify-Protocol"), "2");
  } finally {
    globalThis.fetch = originalFetch;
    if (originalChrome) Object.defineProperty(globalThis, "chrome", originalChrome);
    else Reflect.deleteProperty(globalThis, "chrome");
  }
});
