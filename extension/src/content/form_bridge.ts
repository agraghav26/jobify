import { applyApprovedPlan } from "../core/fill";
import { inventoryDocument } from "../core/inventory";
import type { ApplicationTarget, DocumentPayload, FillAction } from "../core/protocol";
import { parseApplicationTarget } from "../urls/application_target";
import type { UndoJournal } from "../core/undo";

type BridgeMessage =
  | { type: "JOBIFY_INVENTORY"; target: ApplicationTarget; sessionSalt: string }
  | {
      type: "JOBIFY_FILL";
      target: ApplicationTarget;
      sessionSalt: string;
      expectedFormFingerprint: string;
      actions: FillAction[];
      sensitiveActionIds: string[];
      documents: Partial<Record<"resume" | "cover_letter", DocumentPayload>>;
    }
  | { type: "JOBIFY_UNDO" }
  | { type: "JOBIFY_SUCCESS_SIGNAL"; target: ApplicationTarget };

declare global {
  // Marker prevents duplicate listeners when scripting.executeScript is called again.
  var __jobifyReviewedAutofillBridgeInstalled: boolean | undefined;
}

let lastUndo: UndoJournal | null = null;

if (!globalThis.__jobifyReviewedAutofillBridgeInstalled) {
  globalThis.__jobifyReviewedAutofillBridgeInstalled = true;
  chrome.runtime.onMessage.addListener((message: unknown, _sender, sendResponse) => {
    void handleMessage(message).then(
      (value) => sendResponse({ ok: true, value }),
      (error) => sendResponse({ ok: false, error: safeError(error) }),
    );
    return true;
  });
}

async function handleMessage(message: unknown): Promise<unknown> {
  if (!isBridgeMessage(message)) throw new Error("invalid_bridge_message");
  if (message.type === "JOBIFY_UNDO") {
    if (!lastUndo) throw new Error("nothing_to_undo");
    const outcome = lastUndo.undo();
    lastUndo = null;
    return outcome;
  }

  assertLiveTarget(message.target, message.type === "JOBIFY_SUCCESS_SIGNAL");
  if (message.type === "JOBIFY_SUCCESS_SIGNAL") return detectSuccess(message.target);

  const snapshot = await inventoryDocument({
    document,
    locationUrl: location.href,
    target: message.target,
    sessionSalt: message.sessionSalt,
  });
  if (message.type === "JOBIFY_INVENTORY") return snapshot.inventory;

  const outcome = await applyApprovedPlan({
    snapshot,
    expectedFormFingerprint: message.expectedFormFingerprint,
    actions: message.actions,
    sensitiveActionIds: new Set(message.sensitiveActionIds),
    documents: message.documents,
  });
  lastUndo = outcome.undo;
  return outcome.result;
}

function assertLiveTarget(expected: ApplicationTarget, successPage: boolean): void {
  const actual = parseApplicationTarget(location.href);
  if (actual) {
    if (
      actual.platform !== expected.platform || actual.sourceScope !== expected.sourceScope ||
      actual.sourceJobId !== expected.sourceJobId
    ) throw new Error("application_target_changed");
    return;
  }
  if (successPage) {
    const expectedUrl = new URL(expected.canonicalUrl);
    if (location.protocol === "https:" && location.hostname === expectedUrl.hostname && !location.port) return;
  }
  throw new Error("unsupported_application_target");
}

function detectSuccess(target: ApplicationTarget): { detected: boolean; signal: string | null } {
  const selectors = target.platform === "greenhouse"
    ? ["#application_confirmation", '[data-jobify-success="greenhouse"]']
    : [".application-confirmation", '[data-jobify-success="lever"]'];
  const matches = selectors.flatMap((selector) => [...document.querySelectorAll<HTMLElement>(selector)]);
  if (matches.length !== 1) return { detected: false, signal: null };
  const normalized = (matches[0]!.textContent ?? "").normalize("NFKC").toLowerCase().replace(/\s+/g, " ").trim();
  const allowed = ["application submitted", "application has been submitted", "thank you for applying"];
  return allowed.some((phrase) => normalized.includes(phrase))
    ? { detected: true, signal: `${target.platform}_v1` }
    : { detected: false, signal: null };
}

function isBridgeMessage(value: unknown): value is BridgeMessage {
  if (!value || typeof value !== "object") return false;
  const type = (value as { type?: unknown }).type;
  return type === "JOBIFY_INVENTORY" || type === "JOBIFY_FILL" ||
    type === "JOBIFY_UNDO" || type === "JOBIFY_SUCCESS_SIGNAL";
}

function safeError(error: unknown): string {
  if (!(error instanceof Error)) return "bridge_failed";
  return /^[a-z0-9_]{1,80}$/.test(error.message) ? error.message : "bridge_failed";
}
