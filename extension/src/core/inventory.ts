import { greenhouseV1 } from "../adapters/greenhouse_v1";
import { leverV1 } from "../adapters/lever_v1";
import type { PortalAdapter } from "../adapters/types";
import { classifyField, groupSemanticKey, normalizeFieldText } from "./field_policy";
import {
  fieldIdentityDigest,
  formFingerprint,
  optionDigest,
  sha256Hex,
  valueDigest,
} from "./fingerprint";
import type {
  ApplicationTarget,
  FormInventory,
  InventoryField,
  StructuralControl,
} from "./protocol";

export type SupportedControl = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

export interface InventorySnapshot {
  inventory: FormInventory;
  fields: Map<string, SupportedControl>;
  structuralControls: Map<string, HTMLButtonElement>;
  /** Ephemeral per-preview salt; it stays in the content-script heap. */
  sessionSalt: string;
}

export interface LiveControlState {
  controlType: InventoryField["controlType"];
  required: boolean;
  disabled: boolean;
  readonly: boolean;
  valueDigest: string;
  optionDigest: string | null;
}

const MAX_FIELDS = 300;
const MAX_OPTIONS = 200;
const MAX_LABEL_LENGTH = 500;

export async function inventoryDocument(input: {
  document: Document;
  locationUrl: string;
  target: ApplicationTarget;
  sessionSalt: string;
  capturedAt?: string;
}): Promise<InventorySnapshot> {
  if (input.locationUrl !== input.target.canonicalUrl) throw new Error("target_url_changed");
  const adapter = adapterFor(input.target);
  const form = adapter.locateForm({ document: input.document, target: input.target });
  if (!form) throw new Error("supported_application_form_not_found");

  const controls = [...form.querySelectorAll<SupportedControl>("input, select, textarea")]
    .filter(isInventoryControl);
  if (controls.length > MAX_FIELDS) throw new Error("form_field_limit_exceeded");

  const fields = new Map<string, SupportedControl>();
  const identities = new Map<string, number>();
  const descriptors: InventoryField[] = [];

  for (const element of controls) {
    const label = fieldLabel(element).slice(0, MAX_LABEL_LENGTH);
    let policy = classifyField({
      label,
      name: element.getAttribute("name") ?? "",
      id: element.id,
      autocomplete: element.getAttribute("autocomplete") ?? "",
      type: element instanceof HTMLInputElement ? element.type : element.tagName.toLowerCase(),
      tagName: element.tagName,
    });
    if (!(element instanceof HTMLSelectElement) && ["combobox", "listbox"].includes(
      (element.getAttribute("role") ?? "").toLowerCase(),
    )) {
      policy = { semanticKey: null, classification: "unsupported", screeningQuestion: false };
    }
    const group = adapter.groupFor(element);
    const groupMapping = group.kind
      ? groupSemanticKey(label, element.getAttribute("name") ?? element.id, group.kind)
      : null;
    if (groupMapping) {
      policy = { semanticKey: groupMapping.key, classification: groupMapping.classification, screeningQuestion: false };
    }
    let semanticKey = policy.semanticKey;
    if (policy.screeningQuestion) semanticKey = `screening:${await sha256Hex(normalizeFieldText(label))}`;
    const controlType = getControlType(element);
    const identityBase = {
      adapter: adapter.id,
      semanticKey,
      controlType,
      normalizedLabel: normalizeFieldText(label),
      normalizedName: normalizeFieldText(element.getAttribute("name") ?? element.id),
      groupKind: group.kind,
      groupIndex: group.index,
    };
    const identityKey = JSON.stringify(identityBase);
    const occurrence = identities.get(identityKey) ?? 0;
    identities.set(identityKey, occurrence + 1);
    const fieldId = await fieldIdentityDigest({ ...identityBase, occurrence });
    const rawOptions = element instanceof HTMLSelectElement
      ? [...element.options].slice(0, MAX_OPTIONS)
      : [];
    if (element instanceof HTMLSelectElement && element.options.length > MAX_OPTIONS) {
      throw new Error("form_option_limit_exceeded");
    }
    const options = await Promise.all(rawOptions.map(async (option) => ({
      valueHash: await sha256Hex(option.value),
      label: normalizeFieldText(option.label || option.textContent || "").slice(0, MAX_LABEL_LENGTH),
    })));
    const currentValue = safeFingerprintValue(element, policy.classification);
    const descriptor: InventoryField = {
      fieldId,
      semanticKey,
      classificationHint: policy.classification,
      controlType,
      label,
      required: element.required,
      disabled: element.disabled,
      readonly: element instanceof HTMLSelectElement ? false : element.readOnly,
      nonblank: isNonblank(element),
      valueDigest: await valueDigest(currentValue, input.sessionSalt),
      optionDigest: options.length ? await optionDigest(options) : null,
      options,
      groupKind: group.kind,
      groupIndex: group.index,
    };
    descriptors.push(descriptor);
    fields.set(fieldId, element);
  }

  const structuralPairs = adapter.structuralControls(form);
  const structuralControls = new Map(
    structuralPairs.map(({ descriptor, element }) => [descriptor.controlId, element]),
  );
  const structuralDescriptors: StructuralControl[] = structuralPairs.map(({ descriptor }) => descriptor);
  const fingerprint = await formFingerprint({
    adapter: adapter.id,
    target: input.target,
    fields: descriptors,
    structuralControls: structuralDescriptors,
  });
  return {
    inventory: {
      adapter: adapter.id,
      target: input.target,
      fields: descriptors,
      structuralControls: structuralDescriptors,
      formFingerprint: fingerprint,
      capturedAt: input.capturedAt ?? new Date().toISOString(),
    },
    fields,
    structuralControls,
    sessionSalt: input.sessionSalt,
  };
}

/** Re-read one control without exposing its raw value outside the page context. */
export async function readLiveControlState(
  element: SupportedControl,
  classification: InventoryField["classificationHint"],
  sessionSalt: string,
): Promise<LiveControlState> {
  if (element instanceof HTMLSelectElement && element.options.length > MAX_OPTIONS) {
    throw new Error("form_option_limit_exceeded");
  }
  const rawOptions = element instanceof HTMLSelectElement ? [...element.options] : [];
  const options = await Promise.all(rawOptions.map(async (option) => ({
    valueHash: await sha256Hex(option.value),
    label: normalizeFieldText(option.label || option.textContent || "").slice(0, MAX_LABEL_LENGTH),
  })));
  return {
    controlType: getControlType(element),
    required: element.required,
    disabled: element.disabled,
    readonly: element instanceof HTMLSelectElement ? false : element.readOnly,
    valueDigest: await valueDigest(safeFingerprintValue(element, classification), sessionSalt),
    optionDigest: options.length ? await optionDigest(options) : null,
  };
}

function adapterFor(target: ApplicationTarget): PortalAdapter {
  return target.platform === "greenhouse" ? greenhouseV1 : leverV1;
}

function isInventoryControl(element: SupportedControl): boolean {
  if (element.closest('[hidden], [aria-hidden="true"]')) return false;
  if (element instanceof HTMLInputElement) {
    if (["hidden", "submit", "reset", "button", "image"].includes(element.type)) return false;
  }
  const style = element.ownerDocument.defaultView?.getComputedStyle(element);
  const recognizedNativeUpload = element instanceof HTMLInputElement && element.type === "file" &&
    ["resume", "cover_letter", "resume-upload-input"].includes(element.id);
  return recognizedNativeUpload || !style || (style.display !== "none" && style.visibility !== "hidden");
}

function fieldLabel(element: SupportedControl): string {
  const pieces: string[] = [];
  if (element.labels) {
    for (const label of element.labels) pieces.push(label.textContent ?? "");
  }
  pieces.push(
    element.getAttribute("aria-label") ?? "",
    element.getAttribute("placeholder") ?? "",
  );
  const labelledBy = element.getAttribute("aria-labelledby");
  if (labelledBy) {
    for (const id of labelledBy.split(/\s+/).slice(0, 10)) {
      pieces.push(element.ownerDocument.getElementById(id)?.textContent ?? "");
    }
  }
  return pieces
    .map((piece) => piece.normalize("NFKC").replace(/\s+/g, " ").trim())
    .filter(Boolean)
    .join(" ")
    .slice(0, MAX_LABEL_LENGTH);
}

function getControlType(element: SupportedControl): InventoryField["controlType"] {
  if (element instanceof HTMLSelectElement) {
    return element.multiple ? "select-multiple" : "select-one";
  }
  if (element instanceof HTMLTextAreaElement) return "textarea";
  const type = element.type.toLowerCase();
  if (["email", "tel", "url", "number", "date", "month", "checkbox", "radio", "file"].includes(type)) {
    return type as InventoryField["controlType"];
  }
  return "text";
}

function safeFingerprintValue(
  element: SupportedControl,
  classification: InventoryField["classificationHint"],
): string {
  if (element instanceof HTMLInputElement && element.type === "file") {
    return element.files?.length ? "file:nonblank" : "file:empty";
  }
  if (element instanceof HTMLInputElement && ["checkbox", "radio"].includes(element.type)) {
    return element.checked ? "checked" : "unchecked";
  }
  if (classification === "unsupported") return element.value ? "unsupported:nonblank" : "unsupported:empty";
  return element.value;
}

function isNonblank(element: SupportedControl): boolean {
  if (element instanceof HTMLInputElement && element.type === "file") return Boolean(element.files?.length);
  if (element instanceof HTMLInputElement && ["checkbox", "radio"].includes(element.type)) return element.checked;
  return element.value.trim().length > 0;
}
