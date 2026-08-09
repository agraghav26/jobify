# Jobify status

This is the concise handoff for maintainers and coding agents. Runtime counts are not product truth because normal user activity and scrapes change them.

Last reviewed: 2026-08-09.

## Working now — Phase 5.5.1

- SQLite schema v6 provides one authoritative immutable application-profile timeline, separately serialized sensitive facts, document defaults, and per-job pinned selections with nullable explicit application-country provenance. Migration 006 preserves all v5 rows, does not infer historical countries, and leaves old sessions with a null mapping version so they remain history but cannot approve or fill.
- Managed resume and cover-letter versions are private immutable PDF/DOCX copies with opaque storage names, content/type/size/hash validation, archival without deletion, and a verified database-plus-document backup command.
- **Your application details** provides structured editing and document/version management without exposing storage terminology in the normal workflow. Personal details, work eligibility, employment, education, links, and skills remain prominent. Compensation, availability, certifications, and other secondary fields are grouped under **Optional details**. **Saved answers for employer questions (optional)** and **Sensitive answers (optional)** are explained in plain language under collapsed **Advanced**; their exact-match and per-form reconfirmation semantics are unchanged.
- **Résumé and files** appears before the long profile form. Uploads preserve existing unsaved values; résumé versions automatically add only unambiguous, non-conflicting local suggestions to the unsaved draft, with visible and accessible **From résumé** provenance, while cover letters never trigger extraction. A compact résumé status supports latest-successful-operation undo while preserving later edits and survives a failed/no-op later read. **Fill missing details from résumé** can repeat extraction for an existing version.
- One **Save profile** click submits the draft for server validation and is explicit approval to append and activate an immutable revision. Optimistic conflict protection, focused validation errors, dirty-state navigation warnings, full-workspace locking during the write, and recoverable retry remain intact. **Previous versions** is collapsed by default and offers **Restore this version** without showing revision hashes or the profile contract version in the normal UI.
- The local résumé helper uses single-slot, resource-isolated, bounded DOCX and text-based PDF extraction with external PDF decoders disabled. It never overwrites non-empty fields or uses reference contacts. It never infers postal-address components, eligibility, sponsorship, availability, compensation, screening, sensitive/legal answers, or missing country codes, and it cannot bypass the server-validated **Save profile** approval; raw extracted text is neither stored nor logged.
- Residence country, phone country, and work eligibility are separate approved facts. Authorization and sponsorship are stored by ISO country; older country-less booleans remain visible for explicit cleanup but are ignored by autofill. The dashboard requires an application country when saving a new job selection; compatible API/history rows may remain null, which leaves eligibility unresolved without blocking unrelated mappings. Changing a saved application country stales any prepared preview.
- The reviewed-autofill bridge is disabled by default and its normal setup controls sit under collapsed **Browser autofill**; environment-variable instructions are kept out of the everyday profile view. When explicitly enabled, protocol v2 requires exact loopback Host/origin controls, CSRF protection for dashboard writes, protocol and installation headers, an exact paired Chromium origin, hashed credentials, and short-lived fill capabilities.
- Chromium extension 0.5.6 uses active-tab access and optional localhost permission, supports known Greenhouse and Lever forms, and has no persistent ATS host permission or third-party network dependency.
- Phase 5.5.1 rollout hardening uses authenticated `POST` for session and approved-document reads so Chromium supplies the exact extension Origin; missing, null, malformed, or differently paired origins remain rejected. A toolbar action explicitly grants temporary active-tab access before opening the side panel, transient post-permission tab loss has bounded retry/reopen recovery without re-pairing, and fresh installation-ID creation is single-flight.
- Every fill begins with a non-mutating preview. Server and extension independently fail closed for unknown, ambiguous, sensitive, prohibited, stale, or unsupported fields; sensitive actions require per-form reconfirmation.
- Preview and plan fingerprints bind the target, form state, profile revision, explicit application country, mapping-contract version, selected documents, and actions. A stale form is rolled back before Jobify reports it safe; any incomplete rollback is instead shown as a prominent manual-fallback warning naming the possibly changed fields. Dynamic sections use a separate guarded add-and-repreview pass.
- Combined phone inputs use the saved E.164 value. Split controls require a saved phone country plus one exact compatible visible calling-code option; ambiguity, a differently named shared-code country, or a missing region leaves both split values unresolved.
- Approved document bytes are capability-scoped to the exact selected upload action. Native form events and browser validation remain intact; one-shot undo keeps prior values only in page memory and persists sanitized counts.
- Jobify never clicks final Submit. A job gains one immutable application-submission record only after the user explicitly confirms they personally submitted; retries are idempotent.

- All scrape entrypoints use durable SQLite requests and physical exact-scope work items.
- Manual company requests, Scrape All, Run now, CLI, and scheduled runs coalesce identical active work.
- One global schedule is disabled after migration, defaults to four hours, and supports 60–10,080 minute intervals with IANA display timezones.
- A lease-elected dashboard thread or foreground CLI runs at most three company scopes concurrently and fences late results by owner, token, generation, Board ID, and discovery revision.
- Complete authoritative reconciliations release exactly-once inbox events for newly inserted jobs. Partial snapshots keep candidates hidden until later confirmation or suppression.
- Telegram digests are optional, activation-watermarked, deterministic, credential-free in SQLite, and stop on ambiguous outcomes until an operator confirms a possible duplicate.

- Local-only dashboard on `127.0.0.1` for companies, explicit Greenhouse/Lever scraping, Jobs, Pipeline, status/application tracking, scrape history, and optional resume tailoring.
- Exact occurrence identity `(source, source_scope, source_job_id)`, conservative URL fallback, exact-payload deduplication, and quarantine for missing/conflicting identity.
- Independent user workflow and source lifecycle. Complete authoritative exact-scope snapshots close missing open rows immediately; sightings update/reopen; all records and user/application data remain retained.
- Persistent per-scope snapshot ordering, scope ownership guards, one short compare-and-apply transaction, and append-only per-job close/reopen events.
- Open/Closed/All listing filters. Open is the Jobs/API default; closed tracked applications stay in Pipeline and direct detail remains accessible.
- Additive retained/open/closed company and location counts, workflow/source statistics, lifecycle scrape counters, badges, warnings, timestamps, and event history.
- Automatic schema-v1/v2/v3/v4/v5 to v6 startup migration with a database lock, verified online backup/checksum, retained-table hashes, post-verification, diagnostic capture, and automatic restore on verification failure.
- Searchable multi-company/location facets with OR within a facet, AND across facets, focus-preserving HTMX swaps, canonical URLs, deterministic local assets, and real Uvicorn/Chromium concurrency coverage.
- Name-only company onboarding with persistent `discovering`, `ready_to_scrape`, `unsupported`, `needs_input`, and `failed` states.
- Bounded asynchronous discovery with immutable evidence, run progress/history, retries, cancellation, stale-result rejection, leader/run leases, and restart recovery.
- Strict exact-endpoint proof for Greenhouse/Lever Board IDs, unsupported-source detection, protected evidence precedence, and explicit scope-change confirmation.
- One fail-closed HTTP policy for user/generated URLs, DNS answers, redirects, TLS requests, connected-peer checks, and streamed body caps.
- A SQLite-authoritative registry outbox with atomic YAML replacement, backup, retry, idempotent acknowledgement, external-change conflict detection, and explicit resolution.
- A shared scrape-eligibility predicate across dashboard, JSON API, and CLI; permanent 404/410 invalidation is separate from transient scrape failures.

## Important current limits

- Migration initializes scheduling disabled. Its current runtime state is operator-controlled and must be read from the Automation page or scheduler status; enabling never performs an immediate scrape.
- A Board ID change is a new scope. Scraping the new Board ID never infers closure for jobs retained under the old Board ID.
- Source closure reflects one authoritative public-board snapshot, not an employer guarantee. Original links may remain reachable or disappear.
- There is no email/browser-push notification, LinkedIn ingestion, cross-source grouping, Workday/Ashby ingestion adapter, scoring, public hosting, or authentication.
- Discovery and live board availability remain network-dependent; retained evidence and retries survive restarts.
- Reviewed autofill currently supports only recognized public Greenhouse and Lever application DOM contracts in Chromium. Unknown variants and every other portal require manual application.
- Missing/mismatched application country, an absent country-specific eligibility row/key, or unfamiliar declaration wording leaves only that eligibility field unresolved. Legacy global authorization/sponsorship never fills.
- Split phone controls require one blank editable country/number pair and a single visible option naming exactly the saved phone country with a matching E.164 prefix. Bare/shared/overlapping codes and nonblank or partial pairs remain manual; combined phone inputs still use the saved E.164 value.
- Résumé extraction does not OCR scanned PDFs. Contract v2 recognizes cautious header identity/contact/profile links, explicit skills, pipe-delimited history and bounded common employer-first or institution-first multiline records. Ambiguous title-first, three-line, year-only, graduation-only and other unsupported history layouts remain manual.
- Sensitive profile values are plaintext in the private local SQLite database by explicit design. They are isolated from normal projections/logs; Jobify enforces single-user file modes for SQLite, sidecars, managed documents, and backup trees, while device access controls and private-data backups remain required.
- The extension bridge and profile are local single-user features, not authentication or safe public-hosting boundaries.
- Extension 0.5.6 is verified for controlled unpacked installation but is not published in the Chrome Web Store. A normal **Add to Chrome** release still requires reviewed icons/listing media, a public privacy policy, reviewer-safe localhost fixture instructions, release-version consolidation, and Private/trusted-tester review. The runbook is [EXTENSION_DISTRIBUTION.md](EXTENSION_DISTRIBUTION.md).

## Recommended next batch

The controlled local rollout sequence is to publish the verified hardening, create a
current private-data backup, restart with Telegram disabled and only the exact
loopback bridge enabled, then load/reload and pair extension 0.5.6 without opening an
employer form. The disposable production-MV3 Greenhouse/Lever fixture canary is
already complete.

After that rollout:

1. Decide separately when to use reviewed fill on a live employer form. Preview remains mandatory, the user must inspect every action and personally submit, and automated tests never contact or submit to a live ATS.
2. If normal store installation is desired, complete the explicitly gated Private Chrome Web Store readiness work in [EXTENSION_DISTRIBUTION.md](EXTENSION_DISTRIBUTION.md); do not upload the current ZIP as-is.
3. Plan Phase 5.6 **Explainable Fit and Priority Inbox** against the same versioned private facts, while keeping autonomous submission, AI-generated screening answers, broad résumé-workspace redesign, and new ATS adapters outside that batch. Each future ingestion adapter must separately prove complete pagination before absence can close.

The next proposed scope and acceptance gates are in [ROADMAP.md](ROADMAP.md). The dated competitor evidence is in
[MARKET_RESEARCH.md](MARKET_RESEARCH.md).

## Verification contract

- Code: `make check` and `make test`.
- UI: real Uvicorn plus Chromium, including focus, canonical URL, mobile width, loading state, and console checks.
- Adapter changes: deterministic response/envelope tests plus an intentional read-only `make smoke-test`.
- Schema: fresh init, automatic upgrade, backup/checksum/readability, invariant hashes, failure rollback/restore, constraints, and concurrent initialization.
- Mermaid: validate every diagram in `docs/JOBIFY_GUIDE.md` after diagram changes.

## Last verification

On 2026-08-09, `make check` passed and all 496 Python/API/Uvicorn/Chromium tests passed against isolated temporary databases, backup directories, document stores, resource-constrained résumé-parser subprocesses, generated DOCX/PDF bytes, local HTML fixtures, and mocked transports. All 14 Mermaid diagrams validated, and two consecutive asset builds were byte-identical (CSS SHA-256 `44a45a9a2f75fb8a0be1f0cdb3bf37f82b8a68881d374312c83009f14d3c3044`; HTMX SHA-256 `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447`). `npm run extension:check` passed all 52 TypeScript/security tests, typechecked protocol v2, and built extension 0.5.6. Two deterministic packages were byte-identical (ZIP SHA-256 `1148aa1b5e71fd620ee1176a99f17cab18aa107da29488e21e58de217ec08f68`).

The production MV3 canary used a disposable Chromium profile, temporary schema-v6 database/document store, and locally intercepted Greenhouse and Lever fixtures. It verified authenticated session POST with exact extension Origin, close/reopen without re-pairing, preview/approval/fill/Undo, country-aware and unresolved fields, zero Submit/final-button clicks, zero application confirmations, and zero unexpected network requests. Every temporary pairing, credential, browser profile, database, process, and diagnostic file was removed. The active database, saved profile/documents, scheduler, normal browser profile, bridge configuration, and Telegram configuration were not development fixtures or mutated by the canary. Runtime counts are deliberately not frozen in documentation.
