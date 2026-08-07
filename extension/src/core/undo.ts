import type { SupportedControl } from "./inventory";

type ValueUndo = {
  kind: "value";
  actionId: string;
  element: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;
  value: string;
  selectedValues: string[];
  appliedValue: string | null;
  appliedSelectedValues: string[] | null;
  appliedOptions: Array<{ option: HTMLOptionElement; value: string; label: string }> | null;
};
type CheckedUndo = {
  kind: "checked";
  actionId: string;
  element: HTMLInputElement;
  checked: boolean;
  appliedChecked: boolean | null;
};
type FileUndo = {
  kind: "file";
  actionId: string;
  element: HTMLInputElement;
  appliedFile: File | null;
};
type SectionUndo = { kind: "section"; actionId: string; element: HTMLElement };
type UndoEntry = ValueUndo | CheckedUndo | FileUndo | SectionUndo;
type RollbackResult = { restored: number; failed: number; failedActionIds: string[] };

/** Raw prior values live only in this content-script object and never cross the protocol. */
export class UndoJournal {
  readonly #entries: UndoEntry[] = [];
  #consumed = false;

  recordControl(element: SupportedControl, actionId: string): void {
    if (element instanceof HTMLInputElement && ["checkbox", "radio"].includes(element.type)) {
      this.#entries.push({
        kind: "checked", actionId, element, checked: element.checked, appliedChecked: null,
      });
      return;
    }
    if (element instanceof HTMLInputElement && element.type === "file") {
      if (element.files?.length) throw new Error("existing_file_cannot_be_overwritten");
      this.#entries.push({ kind: "file", actionId, element, appliedFile: null });
      return;
    }
    this.#entries.push({
      kind: "value",
      actionId,
      element,
      value: element.value,
      selectedValues: element instanceof HTMLSelectElement
        ? [...element.selectedOptions].map((option) => option.value)
        : [],
      appliedValue: null,
      appliedSelectedValues: null,
      appliedOptions: null,
    });
  }

  markControlApplied(element: SupportedControl, actionId: string): void {
    const entry = [...this.#entries].reverse().find((candidate) =>
      candidate.kind !== "section" && candidate.element === element && candidate.actionId === actionId
    );
    if (!entry || entry.kind === "section") throw new Error("undo_entry_missing");
    if (entry.kind === "checked") {
      entry.appliedChecked = entry.element.checked;
    } else if (entry.kind === "file") {
      entry.appliedFile = entry.element.files?.length === 1 ? entry.element.files[0]! : null;
    } else {
      entry.appliedValue = entry.element.value;
      entry.appliedSelectedValues = entry.element instanceof HTMLSelectElement
        ? [...entry.element.selectedOptions].map((option) => option.value)
        : [];
      entry.appliedOptions = entry.element instanceof HTMLSelectElement
        ? [...entry.element.options].map((option) => ({
          option, value: option.value, label: option.label || option.textContent || "",
        }))
        : [];
    }
  }

  recordAddedSection(element: HTMLElement, actionId: string): void {
    this.#entries.push({ kind: "section", actionId, element });
  }

  get size(): number {
    return this.#entries.length;
  }

  undo(): { restored: number; failed: number } {
    const { restored, failed } = this.#restore(true);
    return { restored, failed };
  }

  /** Internal stale-fill rollback provenance; never returned by the undo wire protocol. */
  rollback(): RollbackResult {
    return this.#restore(false);
  }

  #restore(userInitiated: boolean): RollbackResult {
    if (this.#consumed) throw new Error("undo_already_consumed");
    this.#consumed = true;
    const failedEntries = new Set<UndoEntry>();
    for (const entry of [...this.#entries].reverse()) {
      try {
        // User-facing Undo always requires an exact Jobify-applied state. An
        // automatic rollback also guards entries already confirmed/marked;
        // only the current unmarked action may be force-restored because no
        // event-loop turn occurs between its setter and failure handling.
        const requiresAppliedMatch = userInitiated || entryHasAppliedState(entry);
        if (requiresAppliedMatch && !entryMatchesApplied(entry)) {
          failedEntries.add(entry);
          continue;
        }
        if (entry.kind === "section") {
          if (!entry.element.isConnected || !sectionIsEmpty(entry.element)) throw new Error("section_changed");
          entry.element.remove();
        } else if (entry.kind === "checked") {
          setNativeChecked(entry.element, entry.checked);
          dispatchNormalEvents(entry.element);
        } else if (entry.kind === "file") {
          const transfer = new DataTransfer();
          setNativeFiles(entry.element, transfer.files);
          dispatchNormalEvents(entry.element);
        } else if (entry.element instanceof HTMLSelectElement) {
          for (const option of entry.element.options) {
            option.selected = entry.selectedValues.includes(option.value);
          }
          dispatchNormalEvents(entry.element);
        } else {
          setNativeValue(entry.element, entry.value);
          dispatchNormalEvents(entry.element);
        }
      } catch {
        failedEntries.add(entry);
      }
    }
    // Event handlers can mutate an entry that was restored earlier in the
    // reverse pass, so verify the complete journal only after every restore.
    for (const entry of this.#entries) {
      if (!entryMatchesOriginal(entry)) failedEntries.add(entry);
    }
    const failed = failedEntries.size;
    const restored = this.#entries.length - failed;
    const failedActionIds = [...new Set(
      [...failedEntries]
        .map((entry) => entry.actionId),
    )];
    this.#entries.length = 0;
    return { restored, failed, failedActionIds };
  }
}

function entryHasAppliedState(entry: UndoEntry): boolean {
  if (entry.kind === "section") return false;
  if (entry.kind === "checked") return entry.appliedChecked !== null;
  if (entry.kind === "file") return entry.appliedFile !== null;
  return entry.appliedValue !== null;
}

function entryMatchesApplied(entry: UndoEntry): boolean {
  if (entry.kind === "section") return entry.element.isConnected && sectionIsEmpty(entry.element);
  if (!entry.element.isConnected) return false;
  if (entry.kind === "checked") {
    return entry.appliedChecked !== null && entry.element.checked === entry.appliedChecked;
  }
  if (entry.kind === "file") {
    return entry.appliedFile !== null && entry.element.files?.length === 1 &&
      entry.element.files[0] === entry.appliedFile;
  }
  if (entry.appliedValue === null || entry.element.value !== entry.appliedValue) return false;
  if (!(entry.element instanceof HTMLSelectElement)) return true;
  const select = entry.element;
  if (!entry.appliedSelectedValues || !entry.appliedOptions) return false;
  const selected = [...select.selectedOptions].map((option) => option.value);
  if (
    selected.length !== entry.appliedSelectedValues.length ||
    !selected.every((value, index) => value === entry.appliedSelectedValues![index]) ||
    select.options.length !== entry.appliedOptions.length
  ) return false;
  return entry.appliedOptions.every((item, index) =>
    select.options[index] === item.option && item.option.value === item.value &&
    (item.option.label || item.option.textContent || "") === item.label
  );
}

function entryMatchesOriginal(entry: UndoEntry): boolean {
  if (entry.kind === "section") return !entry.element.isConnected;
  if (!entry.element.isConnected) return false;
  if (entry.kind === "checked") return entry.element.checked === entry.checked;
  if (entry.kind === "file") return !entry.element.files?.length;
  if (entry.element instanceof HTMLSelectElement) {
    const selected = [...entry.element.selectedOptions].map((option) => option.value);
    return selected.length === entry.selectedValues.length &&
      selected.every((value, index) => value === entry.selectedValues[index]);
  }
  return entry.element.value === entry.value;
}

export function setNativeValue(
  element: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement,
  value: string,
): void {
  const prototype = element instanceof HTMLTextAreaElement
    ? HTMLTextAreaElement.prototype
    : element instanceof HTMLSelectElement
      ? HTMLSelectElement.prototype
      : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(prototype, "value")?.set;
  if (!setter) throw new Error("native_value_setter_missing");
  setter.call(element, value);
}

export function setNativeChecked(element: HTMLInputElement, checked: boolean): void {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "checked")?.set;
  if (!setter) throw new Error("native_checked_setter_missing");
  setter.call(element, checked);
}

export function setNativeFiles(element: HTMLInputElement, files: FileList): void {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "files")?.set;
  if (!setter) throw new Error("native_files_setter_missing");
  setter.call(element, files);
}

export function dispatchNormalEvents(element: HTMLElement): void {
  element.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
  element.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
  element.dispatchEvent(new Event("blur", { bubbles: false, composed: true }));
}

function sectionIsEmpty(section: HTMLElement): boolean {
  for (const element of section.querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>(
    "input, textarea, select",
  )) {
    if (element instanceof HTMLInputElement && ["checkbox", "radio"].includes(element.type)) {
      if (element.checked) return false;
    } else if (element instanceof HTMLInputElement && element.type === "file") {
      if (element.files?.length) return false;
    } else if (element.value) return false;
  }
  return true;
}
