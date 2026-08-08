import { normalizeFieldText } from "./field_policy";

export const PROTOCOL_VERSION = 2 as const;
export const MAPPING_CONTRACT_VERSION = 2 as const;
export const EXTENSION_VERSION = "0.5.6";
export const DEFAULT_JOBIFY_ORIGIN = "http://127.0.0.1:8000";

export type AtsPlatform = "greenhouse" | "lever";
export type DocumentKind = "resume" | "cover_letter";
export type FieldClassification =
  | "ready"
  | "review"
  | "missing"
  | "sensitive"
  | "unsupported";

export interface ApplicationTarget {
  platform: AtsPlatform;
  sourceScope: string;
  sourceJobId: string;
  canonicalUrl: string;
}

export interface InventoryOption {
  valueHash: string;
  label: string;
}

export interface InventoryField {
  fieldId: string;
  semanticKey: string | null;
  classificationHint: FieldClassification;
  controlType:
    | "text"
    | "email"
    | "tel"
    | "url"
    | "number"
    | "date"
    | "month"
    | "textarea"
    | "select-one"
    | "select-multiple"
    | "checkbox"
    | "radio"
    | "file";
  label: string;
  required: boolean;
  disabled: boolean;
  readonly: boolean;
  nonblank: boolean;
  valueDigest: string;
  optionDigest: string | null;
  options: InventoryOption[];
  groupKind: "employment" | "education" | null;
  groupIndex: number | null;
}

export interface StructuralControl {
  action: "add_employment_section" | "add_education_section";
  controlId: string;
  label: string;
}

export interface FormInventory {
  adapter: "greenhouse_v1" | "lever_v1";
  target: ApplicationTarget;
  fields: InventoryField[];
  structuralControls: StructuralControl[];
  formFingerprint: string;
  capturedAt: string;
}

export type FillAction =
  | {
      actionId: string;
      kind: "set_text";
      fieldId: string;
      semanticKey: string;
      classification: Exclude<FieldClassification, "missing" | "unsupported">;
      displayLabel: string;
      value: string;
      expectedValueDigest: string;
    }
  | {
      actionId: string;
      kind: "set_select";
      fieldId: string;
      semanticKey: string;
      classification: Exclude<FieldClassification, "missing" | "unsupported">;
      displayLabel: string;
      optionValueHash: string;
      optionDisplayLabel: string;
      expectedValueDigest: string;
      expectedOptionDigest: string;
    }
  | {
      actionId: string;
      kind: "set_checked";
      fieldId: string;
      semanticKey: string;
      classification: Exclude<FieldClassification, "missing" | "unsupported">;
      displayLabel: string;
      checked: boolean;
      expectedValueDigest: string;
    }
  | {
      actionId: string;
      kind: "upload_document";
      fieldId: string;
      semanticKey: "resume" | "cover_letter";
      classification: "ready" | "review";
      displayLabel: string;
      documentKind: DocumentKind;
      filename: string;
      mimeType:
        | "application/pdf"
        | "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
      sha256: string;
      size: number;
      expectedValueDigest: string;
    }
  | {
      actionId: string;
      kind: "add_employment_section" | "add_education_section";
      controlId: string;
      classification: "ready" | "review";
      displayLabel: string;
    };

export interface PreviewResponse {
  previewId: string;
  expiresAt: string;
  formFingerprint: string;
  planFingerprint: string;
  profileRevisionId: string;
  applicationCountry: string | null;
  mappingContractVersion: number;
  job: {
    id: number;
    title: string;
    company: string;
    sourceState: "open" | "closed_at_source";
  };
  actions: FillAction[];
  unresolved: Array<{
    fieldId: string;
    label: string;
    classification: "missing" | "sensitive" | "unsupported";
    reasonCode: string;
  }>;
}

export interface ApprovedPreviewResponse {
  previewId: string;
  approvalId: string;
  capability: string;
  expiresAt: string;
  formFingerprint: string;
  planFingerprint: string;
  actions: FillAction[];
}

export interface DocumentPayload {
  kind: DocumentKind;
  filename: string;
  mimeType:
    | "application/pdf"
    | "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
  sha256: string;
  size: number;
  base64: string;
}

export interface FillResult {
  status: "filled" | "partial" | "stale" | "manual_fallback";
  appliedActionIds: string[];
  failedActionId: string | null;
  reasonCode: string | null;
  requiresRepreview: boolean;
  validation: Array<{ fieldId: string; valid: boolean; message: string }>;
}

export interface PairingState {
  paired: boolean;
  origin: string;
  installationId: string;
  pairingId: string | null;
  extensionVersion: string;
}

const ALLOWED_RESPONSE_KEYS = new Set([
  "previewId", "expiresAt", "formFingerprint", "planFingerprint",
  "profileRevisionId", "applicationCountry", "mappingContractVersion",
  "job", "actions", "unresolved",
]);

export function assertPreviewResponse(value: unknown): asserts value is PreviewResponse {
  if (!isRecord(value)) throw new Error("invalid_preview_response");
  for (const key of Object.keys(value)) {
    if (!ALLOWED_RESPONSE_KEYS.has(key)) throw new Error("unexpected_preview_response_key");
  }
  assertString(value.previewId, "preview_id");
  assertString(value.expiresAt, "expires_at");
  assertSha256(value.formFingerprint, "form_fingerprint");
  assertSha256(value.planFingerprint, "plan_fingerprint");
  assertString(value.profileRevisionId, "profile_revision_id");
  if (value.applicationCountry !== null && (
    typeof value.applicationCountry !== "string" ||
    !/^[A-Z]{2}$/.test(value.applicationCountry)
  )) {
    throw new Error("invalid_application_country");
  }
  if (value.mappingContractVersion !== MAPPING_CONTRACT_VERSION) {
    throw new Error("invalid_mapping_contract_version");
  }
  if (!isRecord(value.job) || !Array.isArray(value.actions) || !Array.isArray(value.unresolved) ||
    value.actions.length > 300 || value.unresolved.length > 300) {
    throw new Error("invalid_preview_response_shape");
  }
  value.actions.forEach(assertFillAction);
}

export function assertApprovedPreviewResponse(
  value: unknown,
): asserts value is ApprovedPreviewResponse {
  if (!isRecord(value)) throw new Error("invalid_approval_response");
  assertString(value.previewId, "preview_id");
  assertString(value.approvalId, "approval_id");
  assertString(value.capability, "capability");
  assertString(value.expiresAt, "expires_at");
  assertSha256(value.formFingerprint, "form_fingerprint");
  assertSha256(value.planFingerprint, "plan_fingerprint");
  if (!Array.isArray(value.actions)) throw new Error("invalid_approval_actions");
  value.actions.forEach(assertFillAction);
}

export function assertFillAction(value: unknown): asserts value is FillAction {
  if (!isRecord(value)) throw new Error("invalid_fill_action");
  assertSha256(value.actionId, "action_id");
  assertString(value.kind, "action_kind");
  if (![
    "set_text", "set_select", "set_checked", "upload_document",
    "add_employment_section", "add_education_section",
  ].includes(value.kind)) {
    throw new Error("unsupported_fill_action");
  }
  if (!["ready", "review", "sensitive"].includes(String(value.classification))) {
    throw new Error("invalid_action_classification");
  }
  assertString(value.displayLabel, "display_label");
  if (["set_text", "set_select", "set_checked", "upload_document"].includes(value.kind)) {
    assertSha256(value.fieldId, "field_id");
    if (typeof value.semanticKey !== "string" || !(
      /^[a-z][a-z0-9_.:-]{0,255}$/.test(value.semanticKey) ||
      /^(?:work_authorization|sponsorship):[A-Z]{2}$/.test(value.semanticKey)
    )) {
      throw new Error("invalid_semantic_key");
    }
    assertSha256(value.expectedValueDigest, "expected_value_digest");
    if (value.kind === "set_select") {
      assertSha256(value.optionValueHash, "option_value_hash");
      assertSha256(value.expectedOptionDigest, "expected_option_digest");
      assertString(value.optionDisplayLabel, "option_display_label");
      if (
        value.optionDisplayLabel.length > 500 ||
        value.optionDisplayLabel !== normalizeFieldText(value.optionDisplayLabel)
      ) throw new Error("invalid_option_display_label");
    }
    if (value.kind === "set_text" && (typeof value.value !== "string" || value.value.length > 20_000)) {
      throw new Error("invalid_text_action_value");
    }
    if (value.kind === "set_checked" && typeof value.checked !== "boolean") {
      throw new Error("invalid_checked_action_value");
    }
    if (value.kind === "upload_document") {
      if (!["resume", "cover_letter"].includes(String(value.documentKind))) {
        throw new Error("invalid_document_kind");
      }
      if (![
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      ].includes(String(value.mimeType))) throw new Error("invalid_document_mime_type");
      assertString(value.filename, "document_filename");
      if (typeof value.sha256 !== "string" || !/^[a-f0-9]{64}$/.test(value.sha256)) {
        throw new Error("invalid_document_hash");
      }
      if (!Number.isSafeInteger(value.size) || Number(value.size) <= 0 || Number(value.size) > 10 * 1024 * 1024) {
        throw new Error("invalid_document_size");
      }
    }
  } else {
    if (typeof value.controlId !== "string" || !/^[A-Za-z0-9_.:-]{1,128}$/.test(value.controlId)) {
      throw new Error("invalid_control_id");
    }
    if (value.classification === "sensitive") throw new Error("invalid_structural_classification");
  }
  // Deliberately no generic selector, click, script, navigation, or submit keys.
  for (const forbidden of ["selector", "script", "url", "click", "submit", "html"]) {
    if (forbidden in value) throw new Error("forbidden_fill_action_key");
  }
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function assertString(value: unknown, label: string): asserts value is string {
  if (typeof value !== "string" || value.length === 0 || value.length > 4096) {
    throw new Error(`invalid_${label}`);
  }
}

export function assertSha256(value: unknown, label: string): asserts value is string {
  if (typeof value !== "string" || !/^[a-f0-9]{64}$/.test(value)) {
    throw new Error(`invalid_${label}`);
  }
}
