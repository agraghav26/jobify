import type { FillAction } from "./protocol";

export function isStructuralAction(
  action: FillAction,
): action is Extract<FillAction, { kind: "add_employment_section" | "add_education_section" }> {
  return action.kind === "add_employment_section" || action.kind === "add_education_section";
}

/** A structural pass can contain only add-section actions; values require a new preview. */
export function normalizeApprovedActionIds(actions: FillAction[], selectedIds: string[]): string[] {
  const selected = new Set(selectedIds);
  const structuralSelected = actions.some((action) => selected.has(action.actionId) && isStructuralAction(action));
  return actions
    .filter((action) => selected.has(action.actionId) && (!structuralSelected || isStructuralAction(action)))
    .map((action) => action.actionId);
}

/** Resolve only reviewed display metadata; action values are intentionally excluded. */
export function affectedActionLabels(actions: FillAction[], actionIds: string[]): string[] {
  const byId = new Map(actions.map((action) => [action.actionId, action.displayLabel]));
  const seen = new Set<string>();
  const labels: string[] = [];
  for (const actionId of actionIds) {
    const label = byId.get(actionId);
    if (label && !seen.has(label)) {
      seen.add(label);
      labels.push(label);
    }
  }
  return labels;
}

export function actionPreviewValue(action: FillAction): string {
  if (action.kind === "set_text") return action.value;
  if (action.kind === "set_select") return action.optionDisplayLabel;
  if (action.kind === "set_checked") return action.checked ? "Checked" : "Unchecked";
  if (action.kind === "upload_document") return `${action.filename} (${formatBytes(action.size)})`;
  return "Add one blank section, then preview again";
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}
