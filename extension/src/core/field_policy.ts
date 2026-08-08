import type { FieldClassification } from "./protocol";

export interface FieldPolicyInput {
  label: string;
  name: string;
  id: string;
  autocomplete: string;
  type: string;
  tagName: string;
}

export interface FieldPolicyResult {
  semanticKey: string | null;
  classification: FieldClassification;
  screeningQuestion: boolean;
}

const EXACT_KEYS: ReadonlyArray<[string, ReadonlySet<string>]> = [
  ["first_name", new Set(["first name", "given name"])],
  ["middle_name", new Set(["middle name"])],
  ["last_name", new Set(["last name", "family name", "surname"])],
  ["preferred_name", new Set(["preferred name", "preferred first name"])],
  ["full_name", new Set(["full name", "name"])],
  ["email", new Set(["email", "email address"])],
  ["phone", new Set(["phone", "phone number", "mobile phone", "mobile number"])],
  ["phone_country", new Set([
    "phone country code",
    "telephone country code",
    "mobile country code",
    "country calling code",
    "international dialing code",
  ])],
  ["phone_national_number", new Set([
    "phone national number",
    "national phone number",
    "telephone national number",
    "mobile national number",
  ])],
  ["address_line_1", new Set(["address", "address line 1", "street address"])],
  ["address_line_2", new Set(["address line 2", "apartment suite unit"])],
  ["city", new Set(["city", "current location"])],
  ["region", new Set(["state", "province", "state province", "region"])],
  ["postal_code", new Set(["zip", "zip code", "postal code"])],
  ["country_name", new Set(["country", "country of residence"])],
  ["current_company", new Set(["current company", "current employer", "company"])],
  ["linkedin_url", new Set(["linkedin", "linkedin profile", "linkedin url"])],
  ["github_url", new Set(["github", "github profile", "github url"])],
  ["portfolio_url", new Set(["portfolio", "portfolio url"])],
  ["website_url", new Set(["website", "personal website", "website url"])],
  ["availability", new Set(["availability", "start date", "available start date"])],
  ["work_authorization", new Set([
    "are you legally authorized to work in this country",
    "work authorization",
    "authorized to work",
  ])],
  ["sponsorship", new Set([
    "will you now or in the future require sponsorship",
    "require sponsorship",
    "visa sponsorship",
  ])],
  ["compensation", new Set([
    "desired compensation", "salary expectations", "expected salary", "compensation expectations",
  ])],
];

const AUTOCOMPLETE_KEYS: Readonly<Record<string, string>> = {
  "given-name": "first_name",
  "additional-name": "middle_name",
  "family-name": "last_name",
  name: "full_name",
  email: "email",
  tel: "phone",
  "tel-country-code": "phone_country",
  "tel-national": "phone_national_number",
  "street-address": "address_line_1",
  "address-line1": "address_line_1",
  "address-line2": "address_line_2",
  "address-level2": "city",
  "address-level1": "region",
  "postal-code": "postal_code",
  country: "country",
  "country-name": "country_name",
  url: "website_url",
};

// This deliberately small catalog mirrors the extension fixture contract. A
// country name must consume the entire normalized country slot in one of the
// exact templates below before the extension emits an ISO-scoped semantic. The
// server validates the suffix again against its authoritative country catalog.
const COUNTRY_SCOPE_CODES: Readonly<Record<string, string>> = {
  india: "IN",
  "united states": "US",
  "u.s.": "US",
  "u.s.a.": "US",
  canada: "CA",
  "united kingdom": "GB",
  "u.k.": "GB",
  australia: "AU",
  germany: "DE",
};

const COUNTRY_DECLARATION_TEMPLATES: ReadonlyArray<{
  semanticKey: "work_authorization" | "sponsorship";
  expressions: readonly RegExp[];
}> = [
  {
    semanticKey: "work_authorization",
    expressions: [
      /^are you legally authorized to work in (?:the )?(.+)$/u,
      /^are you authorized to work in (?:the )?(.+)$/u,
      /^legally authorized to work in (?:the )?(.+)$/u,
      /^authorized to work in (?:the )?(.+)$/u,
      /^authorization to work in (?:the )?(.+)$/u,
      /^do you have (?:work )?authorization (?:for|in) (?:the )?(.+)$/u,
      /^do you have authorization to work in (?:the )?(.+)$/u,
      /^work authorization (?:for|in) (?:the )?(.+)$/u,
      /^(.+) work authorization$/u,
    ],
  },
  {
    semanticKey: "sponsorship",
    expressions: [
      /^will you now or in the future require (?:visa )?sponsorship to work in (?:the )?(.+)$/u,
      /^will you require (?:visa )?sponsorship to work in (?:the )?(.+)$/u,
      /^will you now or in the future require sponsorship for employment in (?:the )?(.+)$/u,
      /^will you require sponsorship for employment in (?:the )?(.+)$/u,
      /^do you require (?:visa )?sponsorship to work in (?:the )?(.+)$/u,
      /^require (?:visa )?sponsorship to work in (?:the )?(.+)$/u,
      /^visa sponsorship (?:for|in) (?:the )?(.+)$/u,
      /^(.+) visa sponsorship$/u,
    ],
  },
];

// These expressions mirror autofill/field_safety.py. Safety text contains only
// letters/numbers separated by one space, and every expression is explicitly
// bounded. In particular, `age` must never match stage, agency, or language.
const PROHIBITED_PATTERNS: readonly RegExp[] = [
  bounded("(?:password|passcode|captcha|recaptcha|hcaptcha)"),
  bounded("(?:(?:electronic|digital|typed|handwritten) )?signature"),
  bounded("(?:social security(?: number)?|ssn)"),
  bounded("(?:passport|government|national|voter) (?:id|identification)(?: number)?"),
  bounded("(?:aadhaar|aadhar|uidai|आधार)(?: (?:id|number|card))?"),
  bounded("pan(?: (?:id|number|card))?"),
  bounded("permanent account number"),
  bounded("(?:tax|taxpayer) (?:id|identification|number)"),
  bounded("(?:tin|ein)(?: number)?"),
  bounded("(?:bank account|routing number|credit card|debit card)"),
  bounded("(?:i|we) (?:hereby )?(?:agree|certify|attest|acknowledge|declare|consent|authorize)"),
  bounded("(?:legal|applicant) (?:attestation|declaration|consent)"),
  bounded("(?:attestation|consent form)"),
  bounded("(?:agree|consent) to"),
  bounded("(?:accept|agree to) (?:the )?(?:terms|conditions|policy|policies)"),
  bounded("terms and conditions"),
  bounded("privacy policy"),
  bounded("background check (?:authorization|consent)"),
  bounded("consent (?:for|to) (?:a )?background check"),
  bounded("by (?:checking|selecting|clicking|submitting)"),
  bounded("(?:information|details|answers?)(?: (?:above|provided|submitted))? (?:is|are) (?:true|accurate|complete)"),
  bounded("(?:confirm|certify|declare) (?:that )?(?:the )?(?:information|details|answers?)"),
  bounded("under penalty of perjury"),
];

const SENSITIVE_PATTERNS: readonly RegExp[] = [
  bounded("(?:gender|gender identity|sex|sexual orientation)"),
  bounded("(?:race|ethnicity|ethnic identity|national origin)"),
  bounded("(?:disability|disabled|veteran|military status)"),
  bounded("(?:pronouns?|marital status|religion|religious affiliation)"),
  bounded("(?:date|day|month|year) of birth"),
  bounded("birth (?:date|year)"),
  bounded("age"),
  bounded("(?:citizenship|nationality)"),
  bounded("(?:citizen|national) of"),
  bounded("(?:criminal history|criminal record|conviction|convicted|arrest history)"),
  bounded("(?:salary history|previous salary|prior salary|current salary)"),
  bounded("(?:previous|prior|current) compensation"),
  bounded("self identification"),
];

export function normalizeFieldText(value: string): string {
  return value
    .normalize("NFKC")
    .toLocaleLowerCase("en-US")
    .replace(/[\u200b-\u200d\ufeff]/g, "")
    .replace(/\s*[\*†‡]+\s*$/u, "")
    .replace(/[?:]+$/u, "")
    .replace(/[^\p{L}\p{N}@+._/-]+/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function normalizeSafetyText(value: string): string {
  return value
    .normalize("NFKC")
    .toLocaleLowerCase("en-US")
    .replace(/[\u200b-\u200d\ufeff]/g, "")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function bounded(pattern: string): RegExp {
  return new RegExp(`(?:^| )(?:${pattern})(?=$| )`, "u");
}

export function classifyField(input: FieldPolicyInput): FieldPolicyResult {
  const label = normalizeFieldText(input.label);
  const combined = normalizeFieldText(`${input.label} ${input.name} ${input.id}`);
  const safetyText = normalizeSafetyText(`${input.label} ${input.name} ${input.id}`);
  const type = input.type.toLowerCase();

  if (type === "hidden" || type === "password" || type === "submit" || type === "button") {
    return { semanticKey: null, classification: "unsupported", screeningQuestion: false };
  }
  if (PROHIBITED_PATTERNS.some((pattern) => pattern.test(safetyText))) {
    return { semanticKey: null, classification: "unsupported", screeningQuestion: false };
  }

  if (type === "file") {
    if (/\b(resume|cv|curriculum vitae)\b/u.test(combined)) {
      return { semanticKey: "resume", classification: "ready", screeningQuestion: false };
    }
    if (/\bcover letter\b/u.test(combined)) {
      return { semanticKey: "cover_letter", classification: "ready", screeningQuestion: false };
    }
    return { semanticKey: null, classification: "unsupported", screeningQuestion: false };
  }

  if (SENSITIVE_PATTERNS.some((pattern) => pattern.test(safetyText))) {
    return {
      semanticKey: label ? `sensitive:${label}` : null,
      classification: "sensitive",
      screeningQuestion: false,
    };
  }

  const autocomplete = input.autocomplete.toLowerCase().trim().split(/\s+/).at(-1) ?? "";
  if (autocomplete && AUTOCOMPLETE_KEYS[autocomplete]) {
    return {
      semanticKey: AUTOCOMPLETE_KEYS[autocomplete]!,
      classification: "ready",
      screeningQuestion: false,
    };
  }

  const countryDeclaration = classifyCountryDeclaration(label);
  if (countryDeclaration) return countryDeclaration;

  const declarationProse = classifyDeclarationProse(safetyText);
  if (declarationProse) return declarationProse;

  for (const [key, labels] of EXACT_KEYS) {
    if (labels.has(label)) {
      return {
        semanticKey: key,
        classification: key === "work_authorization" || key === "sponsorship" || key === "compensation"
          ? "review"
          : "ready",
        screeningQuestion: false,
      };
    }
  }

  // Unknown prose may only match a user-saved answer by its exact normalized question hash.
  if (label && input.tagName.toLowerCase() !== "button") {
    return { semanticKey: null, classification: "review", screeningQuestion: true };
  }
  return { semanticKey: null, classification: "unsupported", screeningQuestion: false };
}

export function isAllowedSemanticKey(key: string, classification: FieldClassification): boolean {
  if (classification === "missing" || classification === "unsupported") return false;
  if (key.startsWith("screening:") || key.startsWith("sensitive:") ||
    key.startsWith("employment.") || key.startsWith("education.")) return true;
  if (/^(?:work_authorization|sponsorship):[A-Z]{2}$/u.test(key)) return true;
  return EXACT_KEYS.some(([candidate]) => candidate === key) || key === "resume" || key === "cover_letter";
}

function classifyCountryDeclaration(label: string): FieldPolicyResult | null {
  for (const declaration of COUNTRY_DECLARATION_TEMPLATES) {
    for (const expression of declaration.expressions) {
      const match = expression.exec(label);
      if (!match) continue;
      const countryCode = COUNTRY_SCOPE_CODES[match[1]!] ?? null;
      return {
        // A strict declaration shape that names an unrecognized country stays
        // a generic review field. It must never become a reusable screening
        // answer merely because the extension catalog is intentionally small.
        semanticKey: countryCode
          ? `${declaration.semanticKey}:${countryCode}`
          : declaration.semanticKey,
        classification: "review",
        screeningQuestion: false,
      };
    }
  }
  return null;
}

function classifyDeclarationProse(safetyText: string): FieldPolicyResult | null {
  // Keep recognizable authorization/sponsorship prose in the dedicated review
  // channel even when its exact wording or country is outside the small scoped
  // catalog. The server's application-country fence decides whether a saved
  // generic declaration is usable; this text must not become an ordinary
  // reusable screening-question hash.
  if (
    bounded("(?:legally )?authorized to work").test(safetyText) ||
    bounded("work authorization").test(safetyText) ||
    bounded("authorization to work").test(safetyText) ||
    bounded("employment authorization").test(safetyText) ||
    bounded("(?:permission|right|eligible|eligibility) to work").test(safetyText)
  ) {
    return {
      semanticKey: "work_authorization",
      classification: "review",
      screeningQuestion: false,
    };
  }
  if (
    bounded("(?:require|required|requires|requiring|need|needed|needs) sponsorship").test(safetyText) ||
    bounded("sponsorship (?:is |be )?(?:required|needed)").test(safetyText) ||
    bounded("(?:visa|employment|work) sponsorship").test(safetyText) ||
    bounded("sponsorship (?:for|to) (?:work|employment|visa)").test(safetyText)
  ) {
    return {
      semanticKey: "sponsorship",
      classification: "review",
      screeningQuestion: false,
    };
  }
  return null;
}

export function groupSemanticKey(
  labelValue: string,
  nameValue: string,
  groupKind: "employment" | "education",
): { key: string; classification: "ready" | "review" } | null {
  const label = normalizeFieldText(labelValue);
  const name = normalizeFieldText(nameValue).replace(/[\[\]._-]+/g, " ");
  const candidates = new Set([label, name, normalizeFieldText(`${label} ${name}`)]);
  const has = (...values: string[]): boolean => values.some((value) => candidates.has(value) || label === value);
  if (groupKind === "employment") {
    if (has("company", "employer", "current employer", "organization")) return { key: "employment.employer", classification: "ready" };
    if (has("title", "job title", "position", "role")) return { key: "employment.title", classification: "ready" };
    if (has("location", "work location")) return { key: "employment.location", classification: "ready" };
    if (has("start", "start date", "from")) return { key: "employment.start_date", classification: "ready" };
    if (has("end", "end date", "to")) return { key: "employment.end_date", classification: "ready" };
    if (has("current", "currently work here", "i currently work here")) return { key: "employment.current", classification: "ready" };
    if (has("description", "responsibilities", "role description")) return { key: "employment.description", classification: "review" };
  } else {
    if (has("school", "institution", "university", "college")) return { key: "education.institution", classification: "ready" };
    if (has("degree", "degree type")) return { key: "education.degree", classification: "ready" };
    if (has("field of study", "major", "discipline")) return { key: "education.field_of_study", classification: "ready" };
    if (has("start", "start date", "from")) return { key: "education.start_date", classification: "ready" };
    if (has("end", "end date", "graduation date", "to")) return { key: "education.end_date", classification: "ready" };
    if (has("gpa", "grade point average")) return { key: "education.gpa", classification: "review" };
  }
  return null;
}
