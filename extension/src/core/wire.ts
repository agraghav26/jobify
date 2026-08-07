import type { ApplicationTarget, FormInventory } from "./protocol";

export function toWireTarget(target: ApplicationTarget): Record<string, string> {
  return {
    platform: target.platform,
    source_scope: target.sourceScope,
    source_job_id: target.sourceJobId,
    canonical_url: target.canonicalUrl,
  };
}

export function toWireInventory(inventory: FormInventory): {
  fields: Array<Record<string, unknown>>;
  structural_controls: Array<Record<string, string>>;
} {
  return {
    fields: inventory.fields.map((field) => ({
      field_id: field.fieldId,
      semantic_key: field.semanticKey,
      classification_hint: field.classificationHint,
      control_type: field.controlType,
      label: field.label,
      required: field.required,
      disabled: field.disabled,
      readonly: field.readonly,
      nonblank: field.nonblank,
      value_digest: field.valueDigest,
      option_digest: field.optionDigest,
      options: field.options.map((option) => ({
        value_hash: option.valueHash,
        label: option.label,
      })),
      group_kind: field.groupKind,
      group_index: field.groupIndex,
    })),
    structural_controls: inventory.structuralControls.map((control) => ({
      action: control.action,
      control_id: control.controlId,
      label: control.label,
    })),
  };
}
