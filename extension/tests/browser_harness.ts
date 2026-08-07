import { applyApprovedPlan } from "../src/core/fill";
import { inventoryDocument, type InventorySnapshot } from "../src/core/inventory";
import type { DocumentPayload, FillAction, FillResult, FormInventory } from "../src/core/protocol";
import { parseApplicationTarget } from "../src/urls/application_target";
import type { UndoJournal } from "../src/core/undo";
import { toWireInventory, toWireTarget } from "../src/core/wire";

/** Test-only bridge injected by Playwright into local fixtures; never copied to extension/dist. */
class BrowserHarness {
  #snapshot: InventorySnapshot | null = null;
  #undo: UndoJournal | null = null;
  #salt = "";

  async inventory(sessionSalt: string): Promise<FormInventory> {
    const target = parseApplicationTarget(location.href);
    if (!target) throw new Error("unsupported_application_url");
    this.#salt = sessionSalt;
    this.#snapshot = await inventoryDocument({
      document,
      locationUrl: location.href,
      target,
      sessionSalt,
    });
    this.#undo = null;
    return this.#snapshot.inventory;
  }

  async apply(input: {
    expectedFormFingerprint: string;
    actions: FillAction[];
    sensitiveActionIds?: string[];
    documents?: Partial<Record<"resume" | "cover_letter", DocumentPayload>>;
  }): Promise<FillResult> {
    if (!this.#snapshot || !this.#salt) throw new Error("inventory_required");
    // Re-inventory immediately before apply, mirroring the production content bridge.
    const target = parseApplicationTarget(location.href);
    if (!target) throw new Error("unsupported_application_url");
    const fresh = await inventoryDocument({
      document,
      locationUrl: location.href,
      target,
      sessionSalt: this.#salt,
    });
    const outcome = await applyApprovedPlan({
      snapshot: fresh,
      expectedFormFingerprint: input.expectedFormFingerprint,
      actions: input.actions,
      sensitiveActionIds: new Set(input.sensitiveActionIds ?? []),
      documents: input.documents ?? {},
    });
    this.#snapshot = fresh;
    this.#undo = outcome.undo;
    return outcome.result;
  }

  wirePreviewRequest(): {
    target: Record<string, string>;
    adapter: FormInventory["adapter"];
    form_fingerprint: string;
    inventory: ReturnType<typeof toWireInventory>;
  } {
    if (!this.#snapshot) throw new Error("inventory_required");
    return {
      target: toWireTarget(this.#snapshot.inventory.target),
      adapter: this.#snapshot.inventory.adapter,
      form_fingerprint: this.#snapshot.inventory.formFingerprint,
      inventory: toWireInventory(this.#snapshot.inventory),
    };
  }

  undo(): { restored: number; failed: number } {
    if (!this.#undo) throw new Error("nothing_to_undo");
    const result = this.#undo.undo();
    this.#undo = null;
    return result;
  }
}

declare global {
  var __jobifyTestHarness: BrowserHarness | undefined;
}

globalThis.__jobifyTestHarness = new BrowserHarness();
