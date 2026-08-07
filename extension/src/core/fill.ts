import { isAllowedSemanticKey, normalizeFieldText } from "./field_policy";
import { sha256Hex } from "./fingerprint";
import { readLiveControlState, type InventorySnapshot, type SupportedControl } from "./inventory";
import { normalizeStructuralLabel } from "../adapters/types";
import type { DocumentPayload, FillAction, FillResult } from "./protocol";
import { assertFillAction } from "./protocol";
import {
  dispatchNormalEvents,
  setNativeChecked,
  setNativeFiles,
  setNativeValue,
  UndoJournal,
} from "./undo";

type StructuralAction = Extract<FillAction, { kind: "add_employment_section" | "add_education_section" }>;
type FieldAction = Exclude<FillAction, StructuralAction>;
type PreparedFieldAction = { apply: () => void; verify: () => boolean };

export interface ApplyPlanInput {
  snapshot: InventorySnapshot;
  expectedFormFingerprint: string;
  actions: FillAction[];
  sensitiveActionIds: ReadonlySet<string>;
  documents: Partial<Record<"resume" | "cover_letter", DocumentPayload>>;
}

export async function applyApprovedPlan(input: ApplyPlanInput): Promise<{
  result: FillResult;
  undo: UndoJournal | null;
}> {
  if (input.snapshot.inventory.formFingerprint !== input.expectedFormFingerprint) {
    return { result: stale("form_fingerprint_changed"), undo: null };
  }
  const actionIds = new Set<string>();
  for (const action of input.actions) {
    assertFillAction(action);
    if (actionIds.has(action.actionId)) return { result: stale("duplicate_action_id"), undo: null };
    actionIds.add(action.actionId);
  }

  const structural = input.actions.filter(isStructuralAction);
  if (structural.length) {
    if (structural.length !== input.actions.length) {
      return { result: stale("structural_actions_require_separate_preview"), undo: null };
    }
    return applyStructuralActions(input.snapshot, structural);
  }

  const fieldActions = input.actions.filter(isFieldAction);
  if (fieldActions.length !== input.actions.length) return { result: stale("invalid_action_partition"), undo: null };
  const fieldIds = new Set<string>();
  for (const action of fieldActions) {
    if (fieldIds.has(action.fieldId)) return { result: stale("duplicate_field_action"), undo: null };
    fieldIds.add(action.fieldId);
    const descriptor = input.snapshot.inventory.fields.find((field) => field.fieldId === action.fieldId);
    const element = input.snapshot.fields.get(action.fieldId);
    if (!descriptor || !element) return { result: stale("field_missing"), undo: null };
    if (descriptor.valueDigest !== action.expectedValueDigest) {
      return { result: stale("field_value_changed"), undo: null };
    }
    if (descriptor.semanticKey !== action.semanticKey) {
      return { result: stale("semantic_mapping_changed"), undo: null };
    }
    if (action.classification === "sensitive" && !input.sensitiveActionIds.has(action.actionId)) {
      return { result: stale("sensitive_action_not_reconfirmed"), undo: null };
    }
    if (!isAllowedSemanticKey(action.semanticKey, action.classification)) {
      return { result: stale("semantic_action_not_allowed"), undo: null };
    }
    if (descriptor.nonblank && action.classification !== "review" && action.classification !== "sensitive") {
      return { result: stale("unapproved_overwrite"), undo: null };
    }
    if (action.kind === "set_select" && descriptor.optionDigest !== action.expectedOptionDigest) {
      return { result: stale("select_options_changed"), undo: null };
    }
  }

  const undo = new UndoJournal();
  const appliedActionIds: string[] = [];
  const applied: Array<{ action: FieldAction; prepared: PreparedFieldAction }> = [];
  for (const action of fieldActions) {
    const descriptor = input.snapshot.inventory.fields.find((field) => field.fieldId === action.fieldId)!;
    const element = input.snapshot.fields.get(action.fieldId)!;
    const beforePrepare = await liveStaleReason(input.snapshot, descriptor, action, element);
    if (beforePrepare) {
      return rollbackJournal(input.snapshot, undo, appliedActionIds, action.actionId, beforePrepare);
    }
    let prepared: PreparedFieldAction;
    try {
      // Expensive option/document validation happens before the final live-state fence.
      prepared = await prepareFieldAction(action, element, input.documents);
    } catch (error) {
      return {
        result: {
          status: appliedActionIds.length ? "partial" : "manual_fallback",
          appliedActionIds,
          failedActionId: action.actionId,
          reasonCode: safeReason(error),
          requiresRepreview: true,
          validation: validationResults(input.snapshot),
        },
        undo: undo.size ? undo : null,
      };
    }
    const beforeMutation = await liveStaleReason(input.snapshot, descriptor, action, element);
    if (beforeMutation) {
      return rollbackJournal(input.snapshot, undo, appliedActionIds, action.actionId, beforeMutation);
    }
    try {
      undo.recordControl(element, action.actionId);
    } catch (error) {
      return {
        result: {
          status: appliedActionIds.length ? "partial" : "manual_fallback",
          appliedActionIds,
          failedActionId: action.actionId,
          reasonCode: safeReason(error),
          requiresRepreview: true,
          validation: validationResults(input.snapshot),
        },
        undo: undo.size ? undo : null,
      };
    }
    try {
      // No await is permitted between this final digest check and the mutation.
      prepared.apply();
      if (!prepared.verify()) {
        return rollbackJournal(
          input.snapshot, undo, appliedActionIds, action.actionId, "field_result_changed_during_fill",
        );
      }
      undo.markControlApplied(element, action.actionId);
      appliedActionIds.push(action.actionId);
      applied.push({ action, prepared });
    } catch (error) {
      // A setter may have succeeded before a post-set check or event failed.
      // The current action is already journaled, so roll it back with all
      // earlier writes and retain exact provenance if restoration is incomplete.
      return rollbackJournal(
        input.snapshot, undo, appliedActionIds, action.actionId, safeReason(error),
      );
    }
  }
  // A later field's normal event handlers can rewrite an earlier field. This
  // final synchronous pass prevents such a transformed form from being
  // reported as filled.
  for (const item of applied) {
    let matches = false;
    try {
      matches = item.prepared.verify();
    } catch {
      matches = false;
    }
    if (!matches) {
      return rollbackJournal(
        input.snapshot,
        undo,
        appliedActionIds,
        item.action.actionId,
        "field_result_changed_before_finalize",
      );
    }
  }
  return {
    result: {
      status: "filled",
      appliedActionIds,
      failedActionId: null,
      reasonCode: null,
      requiresRepreview: false,
      validation: validationResults(input.snapshot),
    },
    undo: undo.size ? undo : null,
  };
}

async function prepareFieldAction(
  action: FieldAction,
  element: SupportedControl,
  documents: ApplyPlanInput["documents"],
): Promise<PreparedFieldAction> {
  if (action.kind === "set_text") {
    if (element instanceof HTMLSelectElement || (
      element instanceof HTMLInputElement && ["checkbox", "radio", "file"].includes(element.type)
    )) throw new Error("control_type_mismatch");
    return {
      apply: () => {
        assertEditable(element);
        setNativeValue(element, action.value);
        dispatchNormalEvents(element);
      },
      verify: () => element.isConnected && element.value === action.value,
    };
  } else if (action.kind === "set_select") {
    if (!(element instanceof HTMLSelectElement)) throw new Error("control_type_mismatch");
    const matches: HTMLOptionElement[] = [];
    for (const option of element.options) {
      if (await sha256Hex(option.value) === action.optionValueHash) matches.push(option);
    }
    if (matches.length !== 1) throw new Error("approved_option_missing_or_ambiguous");
    const approvedOption = matches[0]!;
    const visibleMatches = [...element.options].filter((option) =>
      normalizeFieldText(option.label || option.textContent || "") === action.optionDisplayLabel
    );
    if (visibleMatches.length !== 1 || visibleMatches[0] !== approvedOption) {
      throw new Error("approved_option_label_missing_or_ambiguous");
    }
    const optionSnapshot = [...element.options].map((option) => ({
      option,
      value: option.value,
      label: normalizeFieldText(option.label || option.textContent || ""),
    }));
    return {
      apply: () => {
        assertEditable(element);
        if (![...element.options].includes(approvedOption)) throw new Error("approved_option_changed");
        if (element.multiple) {
          for (const option of element.options) option.selected = option === approvedOption;
        } else {
          setNativeValue(element, approvedOption.value);
        }
        dispatchNormalEvents(element);
      },
      verify: () => {
        if (!element.isConnected || element.options.length !== optionSnapshot.length) return false;
        if (!optionSnapshot.every((item, index) =>
          element.options[index] === item.option && item.option.value === item.value &&
          normalizeFieldText(item.option.label || item.option.textContent || "") === item.label
        )) return false;
        const selected = [...element.selectedOptions];
        return selected.length === 1 && selected[0] === approvedOption;
      },
    };
  } else if (action.kind === "set_checked") {
    // Radio groups need an option-level inventory/undo contract; Phase 5.5 leaves them manual.
    if (!(element instanceof HTMLInputElement) || element.type !== "checkbox") {
      throw new Error("control_type_mismatch");
    }
    return {
      apply: () => {
        assertEditable(element);
        setNativeChecked(element, action.checked);
        dispatchNormalEvents(element);
      },
      verify: () => element.isConnected && element.checked === action.checked,
    };
  } else {
    if (!(element instanceof HTMLInputElement) || element.type !== "file") {
      throw new Error("control_type_mismatch");
    }
    const document = documents[action.documentKind];
    if (!document) throw new Error("approved_document_missing");
    const files = await prepareDocument(element, action, document);
    const approvedFile = files[0]!;
    return {
      apply: () => {
        assertEditable(element);
        if (element.files?.length) throw new Error("existing_file_cannot_be_overwritten");
        setNativeFiles(element, files);
        if (element.files?.length !== 1 || element.files[0] !== approvedFile) {
          throw new Error("document_assignment_failed");
        }
        dispatchNormalEvents(element);
      },
      verify: () => element.isConnected && element.files?.length === 1 &&
        element.files[0] === approvedFile && approvedFile.name === action.filename &&
        approvedFile.type === action.mimeType && approvedFile.size === action.size,
    };
  }
}

async function prepareDocument(
  element: HTMLInputElement,
  action: Extract<FillAction, { kind: "upload_document" }>,
  payload: DocumentPayload,
): Promise<FileList> {
  if (
    payload.kind !== action.documentKind || payload.filename !== action.filename ||
    payload.mimeType !== action.mimeType || payload.sha256 !== action.sha256 ||
    payload.size !== action.size
  ) throw new Error("document_metadata_changed");
  if (payload.size <= 0 || payload.size > 10 * 1024 * 1024) throw new Error("document_size_invalid");
  if (!safeFilename(payload.filename)) throw new Error("document_filename_invalid");
  const expectedExtension = payload.mimeType === "application/pdf" ? ".pdf" : ".docx";
  if (!payload.filename.toLowerCase().endsWith(expectedExtension)) throw new Error("document_filename_mismatch");
  if (!acceptsDocument(element.accept, payload.filename, payload.mimeType)) {
    throw new Error("document_type_not_accepted");
  }
  const bytes = decodeBase64(payload.base64, payload.size);
  if (await sha256Hex(bytes) !== payload.sha256) throw new Error("document_hash_mismatch");
  const transfer = new DataTransfer();
  const fileBytes = new Uint8Array(bytes.byteLength);
  fileBytes.set(bytes);
  transfer.items.add(new File([fileBytes.buffer], payload.filename, { type: payload.mimeType }));
  return transfer.files;
}

async function liveStaleReason(
  snapshot: InventorySnapshot,
  descriptor: InventorySnapshot["inventory"]["fields"][number],
  action: FieldAction,
  element: SupportedControl,
): Promise<string | null> {
  if (!element.isConnected) return "field_detached_during_fill";
  try {
    const live = await readLiveControlState(element, descriptor.classificationHint, snapshot.sessionSalt);
    if (
      live.controlType !== descriptor.controlType || live.required !== descriptor.required ||
      live.disabled !== descriptor.disabled || live.readonly !== descriptor.readonly
    ) return "field_shape_changed_during_fill";
    if (live.valueDigest !== action.expectedValueDigest) return "field_value_changed_during_fill";
    if (action.kind === "set_select" && live.optionDigest !== action.expectedOptionDigest) {
      return "select_options_changed_during_fill";
    }
    return null;
  } catch {
    return "live_state_check_failed";
  }
}

function rollbackJournal(
  snapshot: InventorySnapshot,
  undo: UndoJournal,
  appliedActionIds: string[],
  failedActionId: string,
  reasonCode: string,
): { result: FillResult; undo: null } {
  if (!undo.size) {
    return {
      result: { ...stale(reasonCode), failedActionId },
      undo: null,
    };
  }
  const rollback = undo.rollback();
  if (rollback.failed === 0) {
    return {
      result: { ...stale(reasonCode), failedActionId },
      undo: null,
    };
  }
  return {
    result: {
      status: "manual_fallback",
      appliedActionIds: rollback.failedActionIds.length
        ? rollback.failedActionIds
        : [...new Set([...appliedActionIds, failedActionId])],
      failedActionId,
      reasonCode: "stale_rollback_incomplete",
      requiresRepreview: true,
      validation: validationResults(snapshot),
    },
    undo: null,
  };
}

function assertEditable(element: SupportedControl): void {
  if (element.disabled || (!(element instanceof HTMLSelectElement) && element.readOnly)) {
    throw new Error("field_not_editable");
  }
}

async function applyStructuralActions(
  snapshot: InventorySnapshot,
  actions: StructuralAction[],
): Promise<{ result: FillResult; undo: UndoJournal | null }> {
  const undo = new UndoJournal();
  const appliedActionIds: string[] = [];
  for (const action of actions) {
    const button = snapshot.structuralControls.get(action.controlId);
    const descriptor = snapshot.inventory.structuralControls.find((item) => item.controlId === action.controlId);
    if (
      !button || !descriptor || descriptor.action !== action.kind ||
      !safeStructuralButton(button, descriptor.label)
    ) {
      return rollbackJournal(
        snapshot, undo, appliedActionIds, action.actionId, "structural_control_changed",
      );
    }
    const form = button.form;
    if (!form) {
      return rollbackJournal(snapshot, undo, appliedActionIds, action.actionId, "structural_form_missing");
    }
    const selector = action.kind === "add_employment_section"
      ? '[data-jobify-section="employment"], .employment-entry'
      : '[data-jobify-section="education"], .education-entry';
    const before = new Set(form.querySelectorAll<HTMLElement>(selector));
    // This is the sole click in production code. It is local, semantic, and guarded against submit behavior.
    let clickFailed = false;
    try {
      button.click();
    } catch {
      clickFailed = true;
    }
    const added = [...form.querySelectorAll<HTMLElement>(selector)].filter((element) => !before.has(element));
    for (const element of added) undo.recordAddedSection(element, action.actionId);
    if (clickFailed || added.length !== 1) {
      return rollbackJournal(
        snapshot,
        undo,
        appliedActionIds,
        action.actionId,
        clickFailed ? "structural_click_failed" : "structural_result_not_exact",
      );
    }
    appliedActionIds.push(action.actionId);
  }
  return {
    result: {
      status: "partial",
      appliedActionIds,
      failedActionId: null,
      reasonCode: "structure_changed_repreview_required",
      requiresRepreview: true,
      validation: [],
    },
    undo,
  };
}

function safeStructuralButton(button: HTMLButtonElement, expectedLabel: string): boolean {
  return button.isConnected && !button.disabled && button.type === "button" && !button.hasAttribute("formaction") &&
    !button.closest('[hidden], [aria-hidden="true"]') &&
    normalizeStructuralLabel(button.textContent ?? "") === expectedLabel;
}

function validationResults(snapshot: InventorySnapshot): FillResult["validation"] {
  return snapshot.inventory.fields.map((field) => {
    const element = snapshot.fields.get(field.fieldId)!;
    return {
      fieldId: field.fieldId,
      valid: element.validity.valid,
      message: element.validity.valid ? "" : "browser_validation_failed",
    };
  });
}

function stale(reasonCode: string): FillResult {
  return {
    status: "stale",
    appliedActionIds: [],
    failedActionId: null,
    reasonCode,
    requiresRepreview: true,
    validation: [],
  };
}

function safeReason(error: unknown): string {
  if (!(error instanceof Error)) return "fill_failed";
  return /^[a-z0-9_]{1,80}$/.test(error.message) ? error.message : "fill_failed";
}

function safeFilename(filename: string): boolean {
  return filename.length >= 1 && filename.length <= 180 &&
    !filename.includes("/") && !filename.includes("\\") && filename !== "." && filename !== "..";
}

function acceptsDocument(accept: string, filename: string, mimeType: string): boolean {
  if (!accept.trim()) return true;
  const extension = filename.toLowerCase().endsWith(".pdf") ? ".pdf" : ".docx";
  const allowed = accept.toLowerCase().split(",").map((item) => item.trim());
  return allowed.some((item) => item === extension || item === mimeType || item === "application/*");
}

function decodeBase64(value: string, expectedSize: number): Uint8Array<ArrayBuffer> {
  if (value.length > Math.ceil(expectedSize / 3) * 4 + 8) throw new Error("document_encoding_invalid");
  let binary: string;
  try {
    binary = atob(value);
  } catch {
    throw new Error("document_encoding_invalid");
  }
  if (binary.length !== expectedSize) throw new Error("document_size_changed");
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

function isStructuralAction(action: FillAction): action is StructuralAction {
  return action.kind === "add_employment_section" || action.kind === "add_education_section";
}

function isFieldAction(action: FillAction): action is FieldAction {
  return !isStructuralAction(action);
}
