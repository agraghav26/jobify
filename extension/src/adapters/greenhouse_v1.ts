import type { PortalAdapter } from "./types";
import { exactSafeStructuralControls, indexedGroup } from "./types";

const STRUCTURAL_LABELS = {
  "add another position": "add_employment_section",
  "add another employment": "add_employment_section",
  "add employment": "add_employment_section",
  "add another school": "add_education_section",
  "add another education": "add_education_section",
  "add education": "add_education_section",
} as const;

export const greenhouseV1: PortalAdapter = {
  id: "greenhouse_v1",
  locateForm({ document, target }) {
    if (target.platform !== "greenhouse") return null;
    const candidates = document.querySelectorAll<HTMLFormElement>(
      'form#application-form, form#application_form, form[data-jobify-adapter="greenhouse_v1"], form[data-controller~="application"]',
    );
    return candidates.length === 1 ? candidates[0]! : null;
  },
  groupFor(element) {
    const form = element.closest("form");
    return form ? indexedGroup(element, form) : { kind: null, index: null };
  },
  structuralControls(form) {
    return exactSafeStructuralControls(form, STRUCTURAL_LABELS);
  },
};
