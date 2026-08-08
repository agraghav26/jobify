import type { ApplicationTarget, FormInventory, InventoryField, StructuralControl } from "./protocol";

const encoder = new TextEncoder();

export async function sha256Hex(value: string | Uint8Array): Promise<string> {
  const bytes = typeof value === "string" ? encoder.encode(value) : value;
  const safeBytes = new Uint8Array(bytes.byteLength);
  safeBytes.set(bytes);
  const digest = await crypto.subtle.digest("SHA-256", safeBytes.buffer);
  return [...new Uint8Array(digest)]
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

export function canonicalJson(value: unknown): string {
  return JSON.stringify(canonicalize(value));
}

function canonicalize(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalize);
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return Object.fromEntries(
      Object.keys(record).sort().map((key) => [key, canonicalize(record[key])]),
    );
  }
  if (typeof value === "number" && !Number.isFinite(value)) {
    throw new Error("non_finite_canonical_number");
  }
  return value;
}

export async function valueDigest(value: string, sessionSalt: string): Promise<string> {
  if (!/^[a-f0-9]{32,128}$/.test(sessionSalt)) throw new Error("invalid_fingerprint_salt");
  return sha256Hex(`${sessionSalt}\u0000${value}`);
}

export async function optionDigest(
  options: ReadonlyArray<{ valueHash: string; label: string }>,
): Promise<string> {
  return sha256Hex(canonicalJson(options));
}

export async function fieldIdentityDigest(value: {
  adapter: string;
  semanticKey: string | null;
  controlType: string;
  normalizedLabel: string;
  normalizedName: string;
  groupKind: string | null;
  groupIndex: number | null;
  occurrence: number;
}): Promise<string> {
  return sha256Hex(canonicalJson(value));
}

export async function formFingerprint(input: {
  adapter: FormInventory["adapter"];
  target: ApplicationTarget;
  fields: InventoryField[];
  structuralControls: StructuralControl[];
}): Promise<string> {
  return sha256Hex(canonicalJson({
    adapter: input.adapter,
    target: input.target,
    fields: input.fields.map((field) => ({
      fieldId: field.fieldId,
      semanticKey: field.semanticKey,
      controlType: field.controlType,
      required: field.required,
      disabled: field.disabled,
      readonly: field.readonly,
      nonblank: field.nonblank,
      valueDigest: field.valueDigest,
      optionDigest: field.optionDigest,
      groupKind: field.groupKind,
      groupIndex: field.groupIndex,
    })),
    structuralControls: input.structuralControls,
  }));
}

export async function planFingerprint(input: {
  formFingerprint: string;
  profileRevisionId: string;
  applicationCountry: string | null;
  mappingContractVersion: number;
  documentHashes: string[];
  actionIds: string[];
}): Promise<string> {
  return sha256Hex(canonicalJson({
    formFingerprint: input.formFingerprint,
    profileRevisionId: input.profileRevisionId,
    applicationCountry: input.applicationCountry,
    mappingContractVersion: input.mappingContractVersion,
    documentHashes: [...input.documentHashes].sort(),
    actionIds: input.actionIds,
  }));
}
