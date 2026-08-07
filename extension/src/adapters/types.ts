import type { ApplicationTarget, FormInventory, StructuralControl } from "../core/protocol";

export interface AdapterContext {
  document: Document;
  target: ApplicationTarget;
}

export interface PortalAdapter {
  id: FormInventory["adapter"];
  locateForm(context: AdapterContext): HTMLFormElement | null;
  groupFor(element: HTMLElement): {
    kind: "employment" | "education" | null;
    index: number | null;
  };
  structuralControls(form: HTMLFormElement): Array<{
    descriptor: StructuralControl;
    element: HTMLButtonElement;
  }>;
}

export function exactSafeStructuralControls(
  form: HTMLFormElement,
  labels: Readonly<Record<string, StructuralControl["action"]>>,
): Array<{ descriptor: StructuralControl; element: HTMLButtonElement }> {
  const counts = new Map<string, number>();
  const controls: Array<{ descriptor: StructuralControl; element: HTMLButtonElement }> = [];
  for (const button of form.querySelectorAll<HTMLButtonElement>("button")) {
    const label = normalizeStructuralLabel(button.textContent ?? "");
    const action = labels[label];
    if (!action || button.disabled || button.type !== "button" || button.hasAttribute("formaction")) continue;
    if (button.closest('[hidden], [aria-hidden="true"]')) continue;
    const occurrence = counts.get(action) ?? 0;
    counts.set(action, occurrence + 1);
    controls.push({
      descriptor: { action, controlId: `${action}:${occurrence}`, label },
      element: button,
    });
  }
  return controls;
}

export function normalizeStructuralLabel(value: string): string {
  return value.normalize("NFKC").toLocaleLowerCase("en-US").replace(/\s+/g, " ").trim();
}

export function indexedGroup(
  element: HTMLElement,
  form: HTMLFormElement,
): { kind: "employment" | "education" | null; index: number | null } {
  const group = element.closest<HTMLElement>(
    '[data-jobify-section="employment"], [data-jobify-section="education"], .employment-entry, .education-entry',
  );
  if (!group) return { kind: null, index: null };
  const kind = group.matches('[data-jobify-section="education"], .education-entry')
    ? "education"
    : "employment";
  const selector = kind === "education"
    ? '[data-jobify-section="education"], .education-entry'
    : '[data-jobify-section="employment"], .employment-entry';
  const groups = [...form.querySelectorAll<HTMLElement>(selector)];
  const index = groups.indexOf(group);
  return { kind, index: index < 0 ? null : index };
}
