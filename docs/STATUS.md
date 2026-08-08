# Jobify status

This is the concise handoff for maintainers and coding agents. Runtime counts are not product truth because normal user activity and scrapes change them.

Last reviewed: 2026-08-08.

## Working now — Phase 5.5

- SQLite schema v5 provides one authoritative immutable application-profile timeline, separately serialized sensitive facts, document defaults, and per-job pinned selections.
- Managed resume and cover-letter versions are private immutable PDF/DOCX copies with opaque storage names, content/type/size/hash validation, archival without deletion, and a verified database-plus-document backup command.
- The Application Profile dashboard provides structured editing, normalization review before approval, revision history/reactivation, document/version management, exact screening answers, and explicit sensitive declarations.
- Application documents and résumé import appear before the long profile form. Imports preserve existing unsaved values; résumé versions automatically add only unambiguous, non-conflicting local suggestions to the unsaved draft, with visible and accessible **From résumé** provenance, while cover letters never trigger extraction. A compact résumé status supports latest-successful-operation undo while preserving later edits and survives a failed/no-op later read. A changed draft invalidates a stale prepared preview. The editor shows friendly review labels and uses **Approve & save profile** as the single final confirmation without a redundant checkbox; the workspace locks during that final write and reopens the same review after a recoverable error. Current employment disables its end month, the review action remains visible, and navigation warns about unapproved changes.
- The local résumé helper uses single-slot, resource-isolated, bounded DOCX and text-based PDF extraction with external PDF decoders disabled. It never overwrites non-empty fields or uses reference contacts. It never infers postal-address components, eligibility, sponsorship, availability, compensation, screening, sensitive/legal answers, or missing country codes, and it cannot bypass the normal profile review and approval; raw extracted text is neither stored nor logged.
- The reviewed-autofill bridge is disabled by default. When explicitly enabled, it requires exact loopback Host/origin controls, CSRF protection for dashboard writes, protocol and installation headers, an exact paired Chromium origin, hashed credentials, and short-lived fill capabilities.
- The Chromium Manifest V3 extension uses active-tab access and optional localhost permission, supports known Greenhouse and Lever forms, and has no persistent ATS host permission or third-party network dependency.
- Every fill begins with a non-mutating preview. Server and extension independently fail closed for unknown, ambiguous, sensitive, prohibited, stale, or unsupported fields; sensitive actions require per-form reconfirmation.
- Preview and plan fingerprints bind the target, form state, profile revision, selected documents, and actions. A stale form is rolled back before Jobify reports it safe; any incomplete rollback is instead shown as a prominent manual-fallback warning naming the possibly changed fields. Dynamic sections use a separate guarded add-and-repreview pass.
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
- Automatic schema-v1/v2/v3/v4 to v5 startup migration with a database lock, verified online backup/checksum, retained-table hashes, post-verification, diagnostic capture, and automatic restore on verification failure.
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
- Résumé extraction does not OCR scanned PDFs. Contract v2 recognizes cautious header identity/contact/profile links, explicit skills, pipe-delimited history and bounded common employer-first or institution-first multiline records. Ambiguous title-first, three-line, year-only, graduation-only and other unsupported history layouts remain manual.
- Sensitive profile values are plaintext in the private local SQLite database by explicit design. They are isolated from normal projections/logs; Jobify enforces single-user file modes for SQLite, sidecars, managed documents, and backup trees, while device access controls and private-data backups remain required.
- The extension bridge and profile are local single-user features, not authentication or safe public-hosting boundaries.

## Recommended next batch

1. Create a verified private-data backup after any newly approved profile revision so SQLite and managed document bytes share one recovery point.
2. Design the country-aware eligibility and international phone-control follow-up before enabling reviewed autofill; authorization/sponsorship facts must be scoped to an application country and phone splitting must never infer a country code.
3. After the profile contract is settled, manually load/pair the extension and run one user-observed Greenhouse and Lever fixture/canary while Telegram stays disabled.
4. Plan Phase 5.6 **Explainable Fit and Priority Inbox** against the same versioned private facts, while keeping autonomous submission, AI-generated screening answers, broad résumé-workspace redesign, and new ATS adapters outside that batch. Each future ingestion adapter must separately prove complete pagination before absence can close.

The next proposed scope and acceptance gates are in [ROADMAP.md](ROADMAP.md). The dated competitor evidence is in
[MARKET_RESEARCH.md](MARKET_RESEARCH.md).

## Verification contract

- Code: `make check` and `make test`.
- UI: real Uvicorn plus Chromium, including focus, canonical URL, mobile width, loading state, and console checks.
- Adapter changes: deterministic response/envelope tests plus an intentional read-only `make smoke-test`.
- Schema: fresh init, automatic upgrade, backup/checksum/readability, invariant hashes, failure rollback/restore, constraints, and concurrent initialization.
- Mermaid: validate every diagram in `docs/JOBIFY_GUIDE.md` after diagram changes.

## Last verification

On 2026-08-08, `make check` passed and all 458 Python/API/Uvicorn/Chromium tests passed against isolated temporary databases, backup directories, document stores, transient-sidecar shutdown races, resource-constrained résumé-parser subprocesses, generated DOCX/PDF bytes, local HTML fixtures, and mocked transports. Dependency validation reported no broken requirements, all 14 Mermaid diagrams validated, and two consecutive Tailwind builds were byte-identical (CSS SHA-256 `69a8429e27a51acb39ebc75c1320fc125bce1addd898069ddb4495cbfe506cd7`). Automated tests did not use the active database; a separate read-only, value-redacted diagnostic confirmed extractor-v2 coverage against the already managed résumé without changing the database or document. The schedule configuration, browser installation, extension bridge, Telegram configuration, and live ATS endpoints were not changed or contacted by automated tests. `npm run extension:check` passed all 39 TypeScript/security tests and built the unchanged extension. Its two deterministic packages were byte-identical (ZIP SHA-256 `450f481883749355146013728777fe3202db1b1b7efa59e23f784792f1979ba2`). Runtime counts are deliberately not frozen in documentation.
