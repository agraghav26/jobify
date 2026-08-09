# Jobify product roadmap

Status: Phase 5.5.1 implemented; later phases remain proposals

Proposed: 2026-08-02
Phase 5.5 implemented: 2026-08-06
Phase 5.5.1 country hardening implemented: 2026-08-08

Current implemented phase: 5.5.1

## Document boundary

This file answers what Jobify should build next as a personal tool. Items here are
not implemented or approved merely because they are documented. Current behavior is
defined by [JOBIFY_GUIDE.md](JOBIFY_GUIDE.md), current verification by
[STATUS.md](STATUS.md), and locked rationale by [DECISIONS.md](DECISIONS.md).
The market evidence behind these proposals is in
[MARKET_RESEARCH.md](MARKET_RESEARCH.md).

## Product direction

Jobify should be a private, trustworthy career-intelligence workspace, not a smaller
copy of a global job marketplace. It should help one user answer five questions:

1. What genuinely new and still-open jobs did the authoritative sources publish?
2. Which opportunities fit my explicit requirements and career profile, and why?
3. Which jobs deserve action now?
4. What truthful, job-specific material should I prepare and approve?
5. What did I apply to, what happens next, and what outcomes should inform my future
   choices?

The implementation order follows those questions. Phase 5.4 provides the reliable
answer to the first. Phase 5.5/5.5.1 implements the selected reviewed browser-autofill flow;
its structured profile can also become an input to the second and third questions in
the following matching phase.

## Current foundation — Phase 5.4

Already implemented:

- verified Greenhouse/Lever company admission and exact source identity;
- authoritative complete/partial reconciliation with reversible source lifecycle;
- durable manual and scheduled scrape requests, scope coalescing, retries, leases,
  cancellation, and stale-result fencing;
- a four-hour-capable global schedule and exact-once in-dashboard new-job inbox;
- optional Telegram delivery, disabled unless explicitly configured;
- a local five-state application workflow and transient resume-tailoring preview.

The remaining important gaps are matching/ranking, a structured preference profile,
job-specific generated material, deeper follow-up workflow, and broader source
coverage.

## Implemented Phase 5.5/5.5.1 — Your application details and reviewed autofill

Product boundary approved: 2026-08-02. Implemented: 2026-08-06. Profile-editor UX
refined: 2026-08-08. The user gets application forms filled from saved details, with
mandatory employer-form preview/review and a user-controlled final Submit click.

### Outcome

Let the user keep reusable application facts locally, open a supported Greenhouse or
Lever application, preview what Jobify can fill, fill the form deterministically, and
review every answer and attachment before personally submitting it.

This is application assistance, not autonomous application. The extension never
searches for jobs, chooses a job, clicks Submit, bypasses a site control, or invents
an answer.

### User flow

1. The user edits **Your application details** and clicks **Save profile**; that one
   click validates and explicitly approves a new immutable revision.
2. On a retained job, the user pins the profile/documents and explicitly selects its
   application country.
3. The user installs and explicitly pairs the local Jobify browser extension.
4. From the supported application page, the user must select **Preview autofill**;
   saving the profile never bypasses this employer-form preview.
5. Jobify maps visible fields to exact saved values and shows `ready`, `review`,
   `missing`, `sensitive`, and `unsupported` results without changing the page.
6. The user approves **Fill reviewed fields**.
7. The extension fills only approved mappings and highlights everything still needing
   attention.
8. The user reviews the real employer form and personally clicks its Submit button.
9. After a visible success result, the user confirms **Mark applied**; Jobify records
   application metadata without storing a copy of the submitted page.

### In scope

#### 1. Versioned local application profile

Store reusable, user-entered facts separately from scraped source data:

- legal/preferred name and contact details;
- residence country/location, separately saved phone region, and public profile links;
- country-scoped work authorization/sponsorship, availability, relocation/travel,
  and compensation preferences;
- employment and education history;
- skills and certifications;
- exact factual **Saved answers for employer questions (optional)**;
- resume/document variants plus an explicit per-job application-country selection.

Voluntary demographic, disability, veteran, criminal-history, salary-history, and
other sensitive/legal answers are never inferred. They remain blank by default and
may be stored only through a separate explicit opt-in with clear review at use time.
The editor labels them **Sensitive answers (optional)** under collapsed **Advanced**;
the friendlier wording does not change per-form reconfirmation.
Profile revisions are retained so the exact version used for a fill can be audited;
the normal UI keeps them under collapsed **Previous versions** and offers deliberate
**Restore this version** without displaying hashes or contract identifiers.

#### 2. Narrow local extension bridge

Start with a Chromium Manifest V3 extension and the localhost Jobify application.
Pairing is explicit and revocable. The extension receives only the selected job,
profile revision, explicit application country, mapping-contract version, document
choice, and mapped fields needed for the current form.
Restrict allowed origins, messages, and operations; do not expose a general database
or filesystem API to page scripts.

No profile value, resume body, form body, or authentication material enters normal
logs. The extension has no third-party analytics and makes no cloud request of its
own. Existing optional AI providers are not required for deterministic autofill.

#### 3. Portal-specific deterministic adapters

Support current public Greenhouse and Lever application forms first. Each adapter:

- recognizes an allowlisted application origin and the associated Jobify occurrence;
- inventories visible inputs, selects, text areas, required flags, and attachments;
- maps against versioned field definitions rather than label substring guessing;
- detects portal/DOM versions and fails closed when the contract is unknown;
- reports missing and ambiguous mappings before any mutation;
- rechecks the page immediately before filling so stale previews cannot write to a
  changed form.

Site changes create an unsupported/review state, not a best-effort guess. Unsupported
portals continue to work through normal manual application.

#### 4. Field-safety policy

| Field class | Phase 5.5/5.5.1 behavior |
|---|---|
| Exact contact/profile value | Preview, then fill after user approval |
| Residence country | Preserve code/name representation; selects require one exact country identity |
| Combined phone | Fill the approved E.164 number |
| Split phone country/number | Fill only one blank editable pair with an exact named calling-code option; otherwise unresolved |
| Country-scoped authorization/sponsorship | Exact application-country match; review-only and unselected by default |
| Exact employment/education history | Preview, then fill after user approval |
| Selected resume or document | Show filename/version and require approval before upload |
| Saved factual screening answer | Show exact question/answer mapping and require review |
| Sensitive or legal declaration | Never infer; fill only from explicit opt-in value and re-confirm |
| Free-text motivation or employer-specific answer | Leave for the user in Phase 5.5/5.5.1 |
| Ambiguous/unrecognized field | Do not fill; highlight as unresolved |
| CAPTCHA, signature, attestation, or final Submit | Never automate |

Programmatic value assignment must dispatch the browser events expected by the form
without concealing validation failures. The extension never disables validation or
changes employer-authored choices.

#### 5. Reviewed application handoff

Show an application summary containing the job/source identity, application URL,
profile revision, selected document, mapped/unmapped counts, and warnings. The user
can return to edit the profile or manually change any filled field.

Jobify records `applied` only after explicit confirmation. Detecting a success page
may offer that confirmation but never silently changes workflow state. Do not retain
raw submitted values, page HTML, session cookies, CSRF tokens, CAPTCHA material, or
employer response bodies.

### Explicitly out of Phase 5.5/5.5.1

- clicking the final Submit button;
- background, bulk, scheduled, or unattended applications;
- choosing jobs on the user's behalf;
- AI-generated screening answers, cover letters, or fabricated qualifications;
- CAPTCHA solving, login automation, anti-bot evasion, or bypassing portal controls;
- Workday, Ashby, LinkedIn, generic arbitrary-form support, or unsupported browser
  families;
- hosted profile synchronization or sending profile data through Jobify servers.

### Acceptance gates

Phase 5.5/5.5.1 was implemented against these gates:

1. A paired extension can preview and fill representative Greenhouse and Lever test
   fixtures from a versioned temporary profile without accessing the active database.
2. The final Submit element is never clicked or programmatically activated in unit,
   integration, browser, or production code.
3. Unknown, ambiguous, sensitive, signature, CAPTCHA, and attestation fields fail
   closed and remain visibly unresolved.
4. Preview identifies every planned mutation and attachment before the form changes;
   a changed form invalidates that preview.
5. Resume upload always identifies the chosen filename/version and requires explicit
   approval.
6. Pairing is explicit, revocable, origin-restricted, and resistant to arbitrary web
   pages reading profile data or commanding a fill.
7. Logs and SQLite contain no raw form body, credentials, session material, resume
   body, or sensitive answer value from an autofill operation.
8. The user can edit or undo filled values before submission, and manual application
   remains fully usable when an adapter rejects a form.
9. Jobify changes a workflow state to `applied` only after an explicit user action;
   retries cannot create duplicate application history.
10. Fixtures cover form variants, required/optional fields, validation events,
    dynamic questions, file upload, stale preview, extension restart, dashboard
    restart, and hostile page-message attempts.
11. Real-browser accessibility and interaction tests pass without submitting a live
    application or contacting a live ATS application endpoint.
12. Migration, backup, source lifecycle, scheduler, inbox, and Telegram regression
    contracts remain unchanged.
13. Schema v6 preserves v5 rows with null country/mapping provenance; old previews
    cannot be approved, and changing application country stales a new preview.
14. Legacy global eligibility never fills, country mismatches remain unresolved, and
    split-phone fixtures reject bare/shared/overlapping or nonblank controls.

### Delivered implementation batches

1. **Profile contract:** versioned schema, validation, sensitive-field boundary,
   document metadata, settings UI, migration, and privacy tests.
2. **Extension pairing:** Manifest V3 shell, narrow localhost protocol, origin and
   session controls, revocation, health UI, and hostile-message tests.
3. **Preview engine:** normalized form inventory, field policy, deterministic mapping,
   warnings, stale-preview fingerprint, and fixture corpus.
4. **Greenhouse and Lever fill:** portal adapters, browser events, document upload,
   unresolved-field highlighting, and manual fallback.
5. **Application handoff:** explicit post-submit confirmation, idempotent workflow
   history, dashboard status, packaging documentation, and real-browser acceptance.
6. **Country-aware hardening:** schema-v6 provenance, protocol-v2 fingerprinting,
   explicit country-scoped profile/job selection, exact eligibility fences, safe
   combined/split-phone mapping, and Greenhouse/Lever regression fixtures.
7. **Profile-editor simplification:** one server-validated **Save profile** approval,
   a collapsed previous-version restore path, plain-language optional/advanced
   sections, and collapsed browser-autofill setup without changing extension preview
   or sensitive-answer gates.

These are engineering batches inside one phase. They do not require the user to
manually edit the database or operate a queue.

## Proposed Phase 5.6 — Explainable Fit and Priority Inbox

### Outcome

Turn the chronological new-job inbox into an explainable personal priority queue.
Every confirmed job remains visible, but Jobify identifies explicit dealbreakers,
shows a structured fit assessment, and helps the user focus on the best opportunities
without inventing qualifications or allowing model output to become source truth.

### In scope

#### 1. Versioned private career preferences

Add a structured, locally stored profile covering:

- target and excluded roles/titles;
- seniority and experience ranges;
- required and preferred skills;
- acceptable locations and remote/hybrid/onsite modes;
- compensation expectations when the source provides comparable data;
- country-scoped work authorization, visa/sponsorship needs, and travel/relocation
  preferences;
- preferred/excluded industries or companies;
- explicit hard dealbreakers and softer preferences.

The existing resume/profile may supply evidence, but user-entered structured values
remain distinguishable from model-inferred values. Profile revisions are retained so
an old score can always be explained against the version that produced it.

#### 2. Deterministic eligibility gates

Apply explicit hard rules before any model call. For example, an onsite-only role in
an unacceptable location or a clearly incompatible authorization requirement is
`hard_filtered`. Missing source data is `unknown`, not a rejection. Each gate stores
its rule and the source/profile facts used.

Authorization gates must reuse the exact country-scoped facts from D026. Missing or
ambiguous application country is `unknown`; residence country and job location never
stand in for authorization.

#### 3. Explainable structured assessment

For jobs that pass the hard gates, produce a versioned assessment with:

- overall score from 0–100;
- display band: `high_match`, `review`, `low_match`, `hard_filtered`, or `unscored`;
- factor breakdown for role, skills, experience, location/work mode,
  authorization, compensation, and preferences;
- supporting evidence from the retained job and profile;
- missing requirements, uncertainties, and dealbreakers;
- confidence and a short human-readable explanation;
- profile, rubric, prompt, provider/model, and job-data versions plus timestamps.

The score is a prioritization aid, never a factual claim or automatic application
decision. Strict schema validation rejects malformed model output. The model may not
add skills, experience, education, authorization, or compensation not present in the
inputs.

#### 4. Durable incremental scoring

Use a persistent queue with the same operational principles as scraping. Score:

- a newly released authoritative job;
- a meaningful job-source update;
- jobs explicitly selected for rescore;
- relevant retained jobs after a profile or rubric revision, through an explicit
  bulk-rescore action.

Provider failures leave a visible `unscored` job and retryable work; they do not hide
the job, alter source lifecycle, or block scraping/notifications. Deterministic gates
continue to work without AI. Support Ollama and whichever cloud provider the user
explicitly configures.

#### 5. Priority user experience

Add score bands, breakdowns, missing/unknown signals, and profile/rubric versions to
the dashboard. Support filtering and sorting by band, score, hard-rule outcome, and
major reason. Let the user record simple feedback such as:

- good recommendation;
- wrong role/seniority;
- location/work-mode mismatch;
- compensation mismatch;
- missing skill or experience;
- not interested in this company/industry.

Feedback is retained and reviewable. Phase 5.6 does not silently retrain a model or
change weights automatically.

#### 6. Notification prioritization

The dashboard continues to retain every reconciliation-confirmed new-job event.
Recommended default behavior:

- show all released events in the inbox with their current scoring state;
- highlight `high_match` jobs at a proposed threshold of 80 or above;
- reserve instant optional Telegram delivery for high matches;
- group review-band jobs into a later digest rather than sending every scrape event;
- never notify a partial/unconfirmed candidate or suppress access to an unscored job.

The score threshold and digest cadence are product decisions to confirm before
implementation. Telegram remains disabled by default and existing activation
watermark/privacy rules continue to apply.

### Explicitly out of Phase 5.6

- autonomous application submission;
- resume/cover-letter generation redesign;
- Ashby, Workday, LinkedIn, or generic web scraping;
- referral discovery, contact enrichment, outreach, interview copilot, or employer
  features;
- public hosting, accounts, teams, or synchronization to a hosted service;
- automatic black-box learning from clicks or workflow status.

### Acceptance gates

Phase 5.6 is complete only when all of the following are true:

1. Profile revisions and every assessment input/version are retained and explainable.
2. Explicit hard dealbreakers always override model scores; unknown data never
   silently becomes a rejection.
3. Every displayed reason references actual retained job/profile evidence, and no
   generated qualification is written back as user or source data.
4. Structured model output is schema-validated; invalid output is safely retryable
   and never appears as a valid score.
5. New complete-authoritative jobs receive at most one current assessment per
   assessment version; partial candidates remain hidden.
6. Profile/rubric changes create new history rather than overwriting prior scores.
7. AI/provider failure leaves jobs usable and explicitly unscored; scraping,
   lifecycle reconciliation, workflow, and deterministic gates remain operational.
8. Ollama/local inference works, and cloud-provider use is explicit and does not log
   resumes, job descriptions, prompts, or raw responses.
9. Ranking, filtering, explanation, retry, and feedback flows pass API, Uvicorn, and
   real-browser/mobile tests.
10. Migration/backup/hash guarantees remain intact, and tests use only temporary
    files and mocked models—never the active database or live model/ATS services.
11. Adding scoring creates no migration-time notification and does not resend old
    inbox events.

### Suggested implementation batches

1. **Profile and rubric contract:** schema, revisions, validation, privacy boundary,
   settings UI, and deterministic hard-rule evaluator.
2. **Assessment engine:** strict structured result, evidence references, local/cloud
   provider adapter, versioning, and failure classification.
3. **Durable scoring queue:** enqueue/dedupe/claim/retry/recovery/fencing and
   incremental/bulk-rescore triggers.
4. **Priority UI:** ranked jobs, bands, breakdown, unknowns, filters, feedback, and
   accessibility/browser coverage.
5. **Notification integration:** score-aware release rules, digest grouping, explicit
   thresholds, Telegram safety, and regression proof for partial candidates.

These are development batches inside one proposed phase, not five separate user
operations. Once the product decisions below are confirmed, implementation can begin
with batch 1; the user does not need to manually perform queue or database work.

## Proposed Phase 5.7 — Application Workspace

After ranking is trustworthy, deepen the user's work on selected jobs:

- shortlist and `next_action` independent of source/workflow status;
- follow-up dates, reminders, notes, contacts, interview rounds, and outcome reasons;
- funnel and response-rate analytics based on retained events;
- persistent job-linked resume versions;
- requirement-to-resume gap analysis with evidence references;
- approve/reject diff before saving a generated revision;
- DOCX/PDF export, then job-specific cover letters and reusable question answers.

Generation must remain truthful and user-approved. It may rephrase real evidence but
must never fabricate experience, skills, results, education, or authorization.

## Proposed Phase 5.8 — Coverage Expansion

Expand reach only after the personal decision/workflow loop is coherent:

1. Add Ashby through the same strict discovery, identity, pagination-completeness,
   lifecycle, and smoke-test contract as Greenhouse/Lever.
2. Add a safe "save this job link" import and, if valuable, ingest user-forwarded job
   alert email rather than attempting a global crawler.
3. Extend the reviewed-autofill contract only after a new portal has deterministic
   fixtures, fail-closed field mapping, and the same user-controlled Submit boundary.
4. Preserve manual fallback and exact occurrence identity across imported sources.

Workday should be evaluated separately because tenant variation and application
flows make it a larger adapter/product boundary than Ashby.

## Later candidates

- trustworthy sponsorship/authorization datasets with visible source and freshness;
- interview preparation grounded in the job, resume, and retained evidence;
- more ATS adapters, each independently proving complete pagination before closure;
- opt-in networking/contact workflow with clear provenance and compliance;
- optional encrypted backup/export for the private local database;
- packaging for reliable always-on local operation.

## Deliberately deferred

- autonomous mass auto-apply;
- scraping LinkedIn or bypassing platform controls;
- unreviewed outreach or referral messaging;
- employer marketplace, talent network, or candidate-fraud products;
- public multi-user hosting, authentication, billing, and team administration;
- cross-source fuzzy merging that can erase exact source occurrence identity.

Any of these would require a separate threat, privacy, legal/terms, reliability, and
product review rather than an incremental implementation decision.

## Decisions to confirm before Phase 5.6 implementation

The recommended defaults are intentionally concrete so discussion can result in a
small approval rather than a new open-ended design exercise.

| Decision | Recommended default | Alternative worth considering |
|---|---|---|
| Profile input | Existing resume/profile plus new structured preferences | Structured preferences only |
| Score model | Deterministic hard gates, then evidence-backed 0–100 assessment | Bands only, without a number |
| Missing data | Show `unknown`; do not reject | Conservative manual-review gate for selected fields |
| High-match threshold | 80 initially, user-adjustable later | User-configurable in the first release |
| Dashboard inbox | Retain/show every confirmed job with scoring state | Separate chronological and ranked inboxes |
| Telegram | High matches only; still opt-in and disabled by default | No score-aware Telegram in Phase 5.6 |
| AI mode | Rules always work; Ollama or configured cloud model is optional | Local Ollama only |
| Feedback | Explicit reasons; no automatic weight changes | Manually editable weights in the first release |
| Source breadth | Matching before Ashby in Phase 5.8 | Ashby before matching |
| Deployment | Continue local, single-user | Design public/multi-user hosting as a separate future product |

Unless the user chooses differently, these matching recommendations should be treated
as the starting proposal—not as locked decisions. The reviewed-autofill boundary is
already approved and recorded in D019 and D026 of [DECISIONS.md](DECISIONS.md); accepting it does not
automatically approve the Phase 5.6 scoring choices.
