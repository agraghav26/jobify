# Jobify

Jobify is a local, single-user job-search inbox for Greenhouse and Lever career boards. It preserves every source occurrence by `(source, source_scope, source_job_id)`, provides a localhost dashboard for review and application tracking, and can optionally tailor a resume through Anthropic, OpenAI, or a keyless local Ollama model.

Phase 5.5 adds a private, immutable application-profile timeline and reviewed browser autofill. A locally paired Chromium Manifest V3 extension can preview deterministic mappings for retained Greenhouse and Lever application pages, then fill only actions the user approves. Unknown or ambiguous fields stay unresolved, sensitive declarations require per-form confirmation, and the extension has no submit operation. The user reviews the employer form, personally clicks Submit, and then explicitly confirms **Mark applied** in Jobify.

The country-aware Phase 5.5.1 follow-up keeps residence country, phone country,
and work eligibility as separate approved facts. Authorization and sponsorship are
saved per country, while each job has an explicit application country that Jobify
never guesses from its free-text location. Split phone controls are filled only when
the saved E.164 number, saved phone country, and the form's exact visible calling-code
option agree; shared or conflicting calling codes stay unresolved.

The editor on **Your application details** locally extracts safe draft facts from imported DOCX
and text-based PDF résumés. Both parsers run in a resource-constrained local
subprocess; extracted text is transient and never sent to a cloud service. Import
adds only unambiguous, non-conflicting values to the unsaved browser draft, highlights
their résumé provenance with a visible **From résumé** marker, and provides targeted undo for the latest import/refill while
preserving anything edited afterward. Cover-letter imports never trigger extraction.
Existing values always win and nothing becomes approved automatically. The bounded extractor recognizes cautious
header identity/contact/profile links, skills, and clearly structured employment,
education, and certification records. Scanned PDFs, ambiguous or unsupported history
layouts, postal addresses, eligibility, availability, compensation, screening,
sensitive/legal answers, and missing phone country codes remain unresolved for manual
review.

The editor uses one clear save boundary: clicking **Save profile** submits the draft
for server validation and is the user's explicit approval to append and activate one
local immutable revision. Validation errors are announced in a focused status message;
optimistic conflict protection, dirty-state navigation warnings, and save-time
locking remain in force. Older revisions stay available under collapsed **Previous
versions**, where **Restore this version** can reactivate one deliberately. Saving a
profile never contacts or changes an employer form and does not replace the
extension's mandatory preview and approval before any fill.

The page keeps core identity, eligibility, work, education, links, and skills in the
main flow. Secondary fields are under **Optional details**. Collapsed **Advanced**
contains **Saved answers for employer questions (optional)**, which match only the
same normalized question and saved ATS/Board scope, and **Sensitive answers
(optional)**, which are never inferred or preselected and must be reconfirmed for
each employer form.

Phase 5.4 provides the durable scraping foundation. Every manual, CLI, Run-now, and scheduled trigger enters one SQLite queue; a lease elects one worker owner and the existing exact-source reconciliation pipeline remains the only ingestion primitive. The global schedule defaults to four hours and is controlled independently from scraping already in progress. Optional Telegram digests remain disabled unless the enable flag, token, and chat ID are all present.

Phase 5.3 company discovery remains the sole admission authority. Enter only a company name: Jobify queues background probes, retains explainable evidence, and marks the company scrape-ready only after an exact Greenhouse or Lever Board ID passes strict endpoint verification. Workday, Ashby, custom, and other sources stay visible as unsupported. Discovery never starts a scrape and never changes jobs.

Source lifecycle remains independent from the user's workflow. Jobs remain `new`, `applied`, `interview`, `offer`, or `rejected`, while their portal occurrence is separately `open` or `closed_at_source`. Durable scheduling and reconciliation-gated notifications are implemented in Phase 5.4; reviewed Greenhouse/Lever autofill and its country-aware hardening are implemented in Phase 5.5/5.5.1. Matching/ranking, additional ATS adapters, autonomous submission, and deeper follow-up workflow remain future proposals.

## Product phases

The complete, sourced phase history and acceptance gates are in
[docs/ROADMAP.md](docs/ROADMAP.md). In short:

| Phase | Status | Outcome |
|---|---|---|
| 1 | Implemented | Skeleton, configuration, SQLite, logging, and test foundation |
| 2 | Implemented historically | ATS classification; verified Phase 5.3 discovery now owns admission |
| 3 | Implemented | Greenhouse and Lever career-board scraping |
| 4 | Implemented | Optional provider-dispatched résumé tailoring |
| 5 | Implemented | Local dashboard for companies, jobs, pipeline, and scraping |
| 5.1–5.4.1 | Implemented | Exact ingestion, authoritative lifecycle, verified discovery, durable scheduling, and notifications |
| 5.5/5.5.1 | Implemented | Local application profile and country-aware reviewed autofill |
| 5.5.2 | Proposed | Private trusted-tester Chrome Web Store distribution |
| 5.6 | Proposed | Explainable fit, dealbreakers, scoring, and priority inbox |
| 5.7 | Proposed | Application workspace, follow-ups, analytics, and reviewed job-specific documents |
| 5.8 | Proposed | Ashby and other carefully gated source/autofill expansion |

An older April prototype listed unrelated integer Phases 6–14. That unimplemented
list is historical and superseded; it must not be confused with current decimal
Phases 5.6–5.8.

## Quick start

Requirements: Python 3.10 or 3.13, Node.js 20+, npm, and SQLite 3.

```bash
make setup
cp .env.example .env
cp user_profile.example.yaml user_profile.yaml
cp company_registry.example.yaml company_registry.yaml
make rebuild-db                         # safe dry-run
make rebuild-db ARGS=--confirm-rebuild # only when replacing an existing DB
make dashboard
```

Open <http://127.0.0.1:8000>. AI is optional. Anthropic/OpenAI require an API key and model; Ollama requires only a model and reachable local server.

On the first startup with the current code, an existing versioned database is migrated automatically to schema v6. Jobify locks the database, re-reads its version, creates one verified online backup, applies the entire pending migration chain in one transaction, verifies every retained table/column hash, and restores the backup if post-commit verification fails. Migration 005 creates one inactive profile state and no profile revision, document, pairing, autofill, workflow, or submission history. Migration 006 adds nullable application-country provenance to per-job selections and autofill sessions plus a nullable mapping-contract version that fences retained v5 previews from approval and old capability use/fill; it preserves existing rows and never infers or backfills a country. Neither migration changes the current schedule or Telegram state. Do not use `rebuild-db` as an upgrade path.

The dashboard is the normal day-to-day interface: manage companies, run a scrape,
browse/filter jobs, update application status, inspect history, and tailor a resume.
The terminal is not a second Jobify product. Its commands start the local server or
provide setup, recovery, testing, diagnostics, and optional headless scraping for
automation. A normal user can start with `make dashboard` and perform routine work in
the browser.

The Jobs page defaults to source-open opportunities. Choose **Closed** to inspect retained portal closures or **All retained** to see both. Closed applied/interview/offer/rejected jobs remain usable in Pipeline, and direct job detail always shows preserved workflow controls, source timestamps, and close/reopen history.

Company discovery states are `discovering`, `ready_to_scrape`, `unsupported`, `needs_input`, and `failed`. Only active `ready_to_scrape` companies with protected exact-scope proof can be scraped. If discovery cannot resolve a company, add an optional career URL or advanced platform/Board ID hint; hints still require endpoint verification. A newly verified Board ID that conflicts with the accepted one requires an explicit **Use new Board ID** or **Keep current Board ID** decision.

SQLite is operational authority. `company_registry.yaml` remains a version-1 configuration mirror through a transactional outbox. A changed external YAML file enters conflict instead of being overwritten; use the company-sync CLI's explicit dry-run resolution modes to choose SQLite or YAML.

Common commands:

```bash
make check
make test
make smoke-test       # read-only live Greenhouse + Lever requests
make discovery-smoke-test ARGS='--company "Example" --platform greenhouse --board-id example'
make docs-check       # validate every Mermaid diagram
make scrape           # durable manual scrape; waits by default
make scrape ARGS="--company 'Example' --no-wait"
make scheduler ARGS="status"
make scheduler ARGS="enable --interval-minutes 240 --timezone Asia/Kolkata"
make scheduler ARGS="worker"   # optional foreground worker
make private-data-backup       # verified SQLite + managed-document backup
make extension-check          # strict typecheck, fixture/security tests, build
make extension-package        # deterministic local Chromium ZIP
make dashboard        # production-style localhost server
make dashboard-dev    # localhost server with reload
```

## Reviewed autofill setup

Application facts and managed PDF/DOCX copies are private local data. From **Your application details**, use **Upload résumé** in **Résumé and files**, review/remove/undo its unsaved draft additions, then enter residence country, phone country, and each known country-specific authorization/sponsorship fact independently before clicking **Save profile**. Résumé extraction may suggest an E.164 number, but never supplies any country context or eligibility answer. Upload any other document versions you want to use and back up SQLite and the managed document directory together with `make private-data-backup`.

The browser bridge is deliberately off by default. To opt in, set these exact local values in `.env`, restart the dashboard, and keep Telegram disabled unless separately desired:

```dotenv
AUTOFILL_BRIDGE_ENABLED=true
AUTOFILL_DASHBOARD_ORIGIN=http://127.0.0.1:8000
TELEGRAM_NOTIFICATIONS_ENABLED=false
```

Build with `make extension-build`, open Chromium 116 or newer's Extensions page, enable Developer mode, and choose **Load unpacked** for `extension/dist`. Open the collapsed **Browser autofill** section on **Your application details**, create a five-minute pairing code, focus the intended application tab, and open Jobify from its toolbar icon. Enter the code in the extension side panel. Pairing grants only optional localhost access and can be revoked from either side. If Chromium temporarily hides the active tab after its localhost permission prompt, return to the tab and reopen Jobify from the toolbar; the saved pairing remains valid. This unpacked flow is for controlled development. The reviewed path to a normal **Add to Chrome** installation is documented in [docs/EXTENSION_DISTRIBUTION.md](docs/EXTENSION_DISTRIBUTION.md); no Chrome Web Store item has been published yet.

On the retained job page, first save the profile/documents and explicitly choose that job's application country. A migrated or compatible API selection may remain null; unrelated contact fields can still preview, but every eligibility question remains unresolved. Then, on its exact Greenhouse or Lever application URL, open extension 0.5.6/protocol v2, choose **Preview autofill**, review every proposed action and attachment, explicitly reconfirm any sensitive action, and choose **Fill reviewed fields**. A changed form or job selection invalidates the preview. Undo is available for the current fill; unsupported fields always fall back to manual completion. Jobify never clicks Submit. After you submit and see the employer's success result, confirm **Mark applied** yourself.

`company_registry.yaml`, `user_profile.yaml`, `.env`, databases, logs, and backups are private/ignored. `companies.txt` remains supported only as a deprecated name-import format.

The maintained documentation set is:

- [docs/JOBIFY_GUIDE.md](docs/JOBIFY_GUIDE.md): canonical product behavior and architecture.
- [docs/STATUS.md](docs/STATUS.md): current implementation state, verification, and next batch.
- [docs/DECISIONS.md](docs/DECISIONS.md): important decisions and their rationale.
- [docs/MARKET_RESEARCH.md](docs/MARKET_RESEARCH.md): dated public-product comparison and lessons.
- [docs/ROADMAP.md](docs/ROADMAP.md): proposed personal-tool phases and decisions awaiting approval.
- [docs/EXTENSION_DISTRIBUTION.md](docs/EXTENSION_DISTRIBUTION.md): Private Chrome Web Store readiness, release, installation, update, and rollback runbook.
- [PROJECT.md](PROJECT.md): original vision, not a current implementation contract.
