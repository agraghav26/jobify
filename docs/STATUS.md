# Jobify status

This is the concise handoff for maintainers and coding agents. Runtime counts are not product truth because normal user activity and scrapes change them.

Last reviewed: 2026-08-02.

## Working now — Phase 5.4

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
- Automatic schema-v1/v2/v3 to v4 startup migration with a database lock, verified online backup/checksum, retained-table hashes, post-verification, diagnostic capture, and automatic restore on verification failure.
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

## Recommended next batch

1. Observe at least one due four-hour scheduled cycle and its request, reconciliation, inbox, and worker-health evidence while Telegram remains disabled.
2. Implement planned Phase 5.5 **Unified Application Profile and Reviewed Autofill**: versioned local application facts, explicit extension pairing, fail-closed Greenhouse/Lever form previews, reviewed filling/document selection, and a user-controlled final Submit click.
3. Keep autonomous submission, AI-generated screening answers, matching/scoring, resume-workspace redesign, and new ATS adapters outside that batch. Each future adapter must separately prove complete pagination before absence can close.

The exact proposed scope, acceptance gates, implementation batches, and choices still
awaiting approval are in [ROADMAP.md](ROADMAP.md). The dated competitor evidence is in
[MARKET_RESEARCH.md](MARKET_RESEARCH.md).

## Verification contract

- Code: `make check` and `make test`.
- UI: real Uvicorn plus Chromium, including focus, canonical URL, mobile width, loading state, and console checks.
- Adapter changes: deterministic response/envelope tests plus an intentional read-only `make smoke-test`.
- Schema: fresh init, automatic upgrade, backup/checksum/readability, invariant hashes, failure rollback/restore, constraints, and concurrent initialization.
- Mermaid: validate every diagram in `docs/JOBIFY_GUIDE.md` after diagram changes.

## Last verification

On 2026-08-02, `make check` passed and all 300 tests passed against isolated temporary databases and mocked transports. All 11 Mermaid diagrams validated. Two consecutive asset builds were byte-identical (`tailwind.css` SHA-256 `dfb8bbdc2534a4851ef338de79d12f4df022d76e6cbd2e02143c411b831d94de`; `htmx.min.js` SHA-256 `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447`). The intentional read-only Greenhouse/Lever scraper and discovery smoke checks also passed. Runtime counts are deliberately not frozen in documentation. The active database and private registry are never development fixtures.
