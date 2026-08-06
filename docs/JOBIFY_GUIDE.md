# Jobify System Guide

Status: Phase 5.4 durable scheduling and notifications
Canonical for: product behavior, architecture, safety, operations, tests, and recovery
Last updated: 2026-08-02

## 1. Product contract

Jobify is a local, single-user job-search inbox. Add a company by name, let durable background discovery identify its public career source, then enqueue manual or scheduled work only for verified Greenhouse or Lever Board IDs. Discovery never scrapes, applies, sends messages, or mutates jobs.

The supported lifecycle is:

1. Enter a company name and select **Add and discover**.
2. SQLite atomically stores the company, initial state, queued run, and registry-outbox revision.
3. The request returns immediately. The page polls persisted state while a worker probes bounded candidates.
4. A unique strictly verified Greenhouse/Lever Board ID becomes `ready_to_scrape`; credible Workday, Ashby, custom, or other evidence becomes `unsupported`; ambiguous/absent evidence becomes `needs_input`; exhausted infrastructure retries become `failed`.
5. **Scrape jobs**, **Scrape All**, CLI, **Run now**, and due schedule ticks create durable logical requests and coalesced exact-scope work.
6. Complete reconciliation updates the inbox for newly confirmed jobs. Optional Telegram sends only post-activation consolidated digests.

Per-company schedules, cron expressions, active windows, OS service installers, email/browser/WhatsApp notifications, Workday/Ashby/custom ingestion, LinkedIn ingestion, cross-source merging, matching/scoring, application submission, and public hosting remain out of scope.

That sentence defines the implemented Phase 5.4 boundary, not a promise that every
item is permanently rejected. Dated market observations and unapproved future
proposals live separately in [MARKET_RESEARCH.md](MARKET_RESEARCH.md) and
[ROADMAP.md](ROADMAP.md); neither changes this current product contract.

## 2. State and evidence

Activation (`companies.is_watchlist`) and discovery state are independent.

| State | Meaning | Scrape eligible |
|---|---|---:|
| `discovering` | Initial company discovery is queued/running | No |
| `ready_to_scrape` | Exact supported Board ID has protected proof | Yes, if active and consistent |
| `unsupported` | Credible unsupported platform/page detected | No |
| `needs_input` | Evidence absent, ambiguous, conflicting, invalidated, or awaiting confirmation | No |
| `failed` | Bounded infrastructure attempts exhausted | No |

Runs separately use `queued`, `running`, `retry_wait`, `succeeded`, `failed`, `cancelled`, or `superseded`. An inconclusive/transient re-verification does not erase an accepted ready target. A permanent 404/410 from that exact endpoint or an unresolved verified scope conflict can demote it. Verification has no calendar-based expiry.

Evidence is ordered and explainable:

| Confidence | Examples | Can make supported target ready? |
|---|---|---:|
| `guessed` | Deterministic name Board ID, generated career URL | No |
| `detected` | Link, iframe, redirect, script, JSON-LD, unsupported signature | Unsupported only |
| `endpoint_verified` | Strict valid Greenhouse/Lever envelope | Yes |
| `manual_confirmed` | User-selected value plus exact endpoint verification | Yes |

```mermaid
flowchart LR
    G[Guessed] --> D[Detected]
    D --> V[Endpoint verified]
    V --> MV[Manual selection plus endpoint verification]
    Weak[Weaker or transient evidence] -. cannot overwrite .-> MV
    V --> C{Conflicting verified target?}
    C -- no --> Ready[Ready to scrape]
    C -- yes --> Input[Needs input]
```

Every immutable evidence row records origin, candidate platform/Board ID/safe URL, result, observation time, HTTP status, payload hash, and bounded JSON diagnostics. Raw HTML, full API bodies, query values, credentials, and secrets are not persisted or logged.

## 3. Onboarding and conflict resolution

```mermaid
stateDiagram-v2
    [*] --> discovering: Add and discover
    discovering --> ready_to_scrape: one supported endpoint verifies
    discovering --> unsupported: unsupported source detected
    discovering --> needs_input: absent or ambiguous evidence
    discovering --> failed: infrastructure attempts exhausted
    needs_input --> discovering: URL or Board ID hint / retry
    failed --> discovering: retry
    unsupported --> discovering: reverify
    ready_to_scrape --> ready_to_scrape: inconclusive reverify preserves proof
    ready_to_scrape --> needs_input: new scope proposal or permanent invalidation
    needs_input --> ready_to_scrape: keep current or verify accepted proposal
```

A manual career URL is retained even when ATS discovery fails, and discovery still probes broader supported candidates. Platform and Board ID entries are hints until the exact endpoint verifies.

Multiple supported targets, supported-versus-official-unsupported evidence, and source ownership conflicts produce `needs_input`. When a newly verified Board ID differs from the accepted target, Jobify preserves both values, disables scraping, and requires **Use new Board ID** or **Keep current Board ID**. Using the candidate queues final endpoint verification; only success changes accepted configuration. Keeping current records the rejection and restores prior readiness.

```mermaid
flowchart TD
    Old[Accepted verified Board ID] --> Probe[Reverification probes all candidates]
    Probe --> Same{Unique target equals accepted?}
    Same -- yes --> KeepReady[Keep ready]
    Same -- no --> Proposal[Store old and proposed targets]
    Proposal --> Block[Needs input and scrape blocked]
    Block --> Use{User decision}
    Use -- Keep current --> KeepReady
    Use -- Use candidate --> Final[Final exact endpoint verification]
    Final -- valid --> Switch[Switch accepted target]
    Final -- invalid --> Block
```

## 4. Persistence model and migration

SQLite schema v3 adds durable discovery runs, evidence, current state, append-only events, worker leases, registry outbox, and registry health. Schema v4 adds global schedule state/events, logical scrape requests, target links, physical work, execution events, inbox events, and credential-free delivery state. Compatibility columns `companies.ats_platform`, `ats_slug`, `career_page_url`, and `last_verified` remain projections of accepted configuration. Services update accepted state and compatibility columns in the same transaction.

```mermaid
erDiagram
    companies ||--|| company_discovery_state : has
    companies ||--o{ company_discovery_runs : queues
    company_discovery_runs ||--o{ company_discovery_evidence : records
    companies ||--o{ company_discovery_events : audits
    companies ||--o{ registry_sync_outbox : changes
    companies ||--o{ jobs : retains
    companies ||--o{ scrape_log : explicitly_scrapes
    companies ||--o{ scrape_work_items : executes
    scrape_requests ||--o{ scrape_request_targets : selects
    scrape_work_items ||--o{ scrape_request_targets : shared_by
    scrape_work_items ||--o{ scrape_log : finalizes
    jobs ||--o| job_notification_events : may_create
    job_notification_events ||--o| notification_inbox : releases
    scrape_requests ||--o{ notification_digests : groups
    scrape_log ||--o| source_scope_sync : advances
    scrape_log ||--o{ job_source_state_events : causes
```

Migration 003 backfills exactly one state row per existing company without fabricating runs, evidence, events, or discovery timestamps. A Greenhouse/Lever row is ready only when the same company/platform/normalized Board ID matches a latest complete Phase 5.2 `reconciled` scope. Existing unsupported platforms receive legacy-detected unsupported state. All other rows need input. Historical `last_verified` alone is not proof.

Migration 004 preserves every v3 history row, creates one disabled four-hour `Asia/Kolkata` schedule, leaves all legacy scrape work references null, preserves the compatibility `notifications` table byte-for-byte, and creates no v4 request/event/inbox/delivery history.

Automatic migration holds a database-specific lock, re-reads `user_version`, verifies integrity/FKs, hashes every retained table across its pre-migration columns, creates and verifies one online backup plus SHA-256 sidecar, and applies all pending SQL in one `BEGIN IMMEDIATE` chain. Post-commit failure retains a version-labelled diagnostic snapshot, atomically restores a verified backup copy, verifies it, and aborts. Fresh databases apply 001–004 without backup. Unversioned legacy schemas remain refused.

## 5. Discovery engine and worker

Candidate order is deterministic: manual hints; targets extracted from manual/stored URLs; ATS links found on pages; bounded name-derived Board IDs; bounded common career URLs. The engine probes all relevant candidates instead of stopping at the first match. It parses links, forms, iframes, script sources, canonical URLs, and JSON-LD without executing JavaScript.

Caps are five Board IDs per platform, four generated career URLs, 24 distinct network targets, and six concurrent requests inside one company run. Greenhouse requires a top-level object with a `jobs` list; Lever requires a top-level list. Empty valid lists are proof. Generic 200 pages and malformed/truncated JSON are not proof.

```mermaid
sequenceDiagram
    participant API as API or HTMX action
    participant DB as SQLite queue
    participant L as Leader dispatcher
    participant W as Company task
    participant Net as Safe HTTP client
    API->>DB: Commit company state run outbox
    API-->>API: Return 202 immediately
    L->>DB: Claim one available run
    L->>W: Run with independent connections
    W->>Net: Probe outside write transaction
    Net-->>W: Bounded result
    W->>DB: Commit evidence and progress
    W->>DB: Revision check and atomic finalization
    Note over L,W: Shutdown stops claims and leaves unfinished leases reclaimable
```

One leader lease coordinates multiple Uvicorn workers (5-second heartbeat, 30-second expiry). Global company concurrency is three. Claim and progress transactions are short; network I/O never holds a write transaction. Startup returns expired runs to retry. Graceful shutdown stops claiming, cooperatively checks cancellation between probes, waits up to ten seconds, then leaves unfinished work reclaimable.

Changed input supersedes a queued replacement and requests cancellation of an older running attempt. At most one run per company executes and at most one replacement waits. Finalization checks latest requested run and configuration revision; late evidence remains audit history but cannot change configuration.

The default whole-attempt timeout is 60 seconds; connect/DNS is 3 seconds; read is 10 seconds; redirect cap is five; decoded body cap is 2 MiB. One in-request retry handles DNS/timeouts/resets/429/5xx. Durable attempts are capped at three with 5- then 30-second delays; `Retry-After` is honored up to 30 seconds. Successful exhaustive probing with no match needs input; exhausted infrastructure attempts fail.

## 6. Network safety

```mermaid
flowchart TD
    U[User or generated URL] --> Syntax{HTTP or HTTPS valid host no credentials fragment or odd port?}
    Syntax -- no --> Reject[Reject or record safe blocked evidence]
    Syntax -- yes --> DNS[Resolve all A and AAAA addresses]
    DNS --> Public{Every address globally routable?}
    Public -- no --> Reject
    Public -- yes --> Request[TLS verified request proxy inheritance disabled]
    Request --> Peer{Connected peer matches approved public answer?}
    Peer -- no --> Reject
    Peer -- yes --> Redirect{Redirect?}
    Redirect -- yes --> Downgrade{HTTPS to HTTP?}
    Downgrade -- yes --> Reject
    Downgrade -- no --> Syntax
    Redirect -- no --> Stream[Stream decoded body to size cap]
    Stream --> Result[Hash and parse bounded response]
```

IP literals, localhost, single-label hosts, `.local`, credentials, CR/LF, malformed IDNA, nonstandard ports, and non-public DNS answers are rejected. Every redirect repeats the policy; HTTPS downgrade is forbidden. Supported ATS endpoints use fixed origins and URL-encoded validated Board IDs. Unsafe full URLs and raw bodies are never logged.

## 7. Registry mirror

SQLite is operational authority. `company_registry.yaml` remains a version-1 mirror of accepted company configuration only; discovery runs/evidence/events stay database-only.

```mermaid
sequenceDiagram
    participant M as Company mutation
    participant DB as SQLite
    participant R as Registry worker
    participant Y as YAML file
    M->>DB: Config change plus revision plus outbox in one transaction
    R->>DB: Claim/coalesce pending revisions
    R->>Y: Verify prior hash and retain first-write backup
    R->>Y: Write same-directory temp, flush, fsync, atomic replace
    R->>Y: Reload and validate version 1
    R->>DB: Acknowledge revision and YAML hash
    Note over R,DB: Matching desired hash makes acknowledgement retry idempotent
```

Startup compares YAML contents/hash with the DB projection. A missing file may be exported. Externally changed/divergent YAML enters `conflict` and is never overwritten. The company-sync CLI offers dry-run `force-export` and `import-yaml` resolution, requiring explicit confirmation to mutate. Imported supported values are discovery candidates, not fabricated readiness. `rebuild-db` refuses when outbox/failure/conflict state is unsafe unless the operator explicitly chooses SQLite or YAML.

## 8. Scraping and Phase 5.2 independence

```mermaid
flowchart LR
    Discovery[Discovery probes and evidence] --> Config[Accepted company target]
    Config --> Eligible{Shared eligibility predicate}
    Eligible -- false --> Stop[No network scrape]
    Eligible -- true --> Queue[Durable scrape request and exact-scope work]
    Queue --> User[Lease-elected worker]
    User --> Fetch[Greenhouse or Lever snapshot]
    Fetch --> Scope[Exact source and Board ID scope]
    Scope --> Jobs[Phase 5.2 ingest and lifecycle reconciliation]
    Old[Previous Board ID jobs] -. independent and untouched .-> Jobs
```

Eligibility requires: active company; ready state; normalized Greenhouse/Lever accepted Board ID; protected proof; no proposal or invalidation; matching compatibility projection; and no other-company scope ownership. Every dashboard/API/CLI target selection uses this predicate. Registry sync health does not gate scraping because verified SQLite configuration is authoritative.

An explicit ineligible scrape returns 409 before network access. Scrape All reports exclusions. A scrape-time exact endpoint 404/410 records bounded discovery invalidation only when platform, Board ID, and configuration revision still match. Authentication failures, rate limits, 5xx, timeouts, DNS errors, and malformed bodies preserve last-known-good readiness. The scrape retains Phase 5.2 failure semantics and closes nothing on failure.

Discovery never inserts/updates/closes/reopens `jobs`, never creates `scrape_log`, never advances `source_scope_sync`, and never creates `job_source_state_events`. Accepted Board ID changes never reconcile jobs from the prior Board ID.

## 9. Durable automation and notifications

All scrape triggers materialize a logical `scrape_requests` row. Each captured company target links through `scrape_request_targets` to one physical `scrape_work_items` row. Requests with the same normalized company/platform/Board ID/configuration revision share that physical work, so overlapping manual and scheduled triggers perform one network call. Manual-company priority is highest, then manual-all/Run-now/retry, then scheduled work. One lease owner dispatches at most three scopes at once.

```mermaid
stateDiagram-v2
    [*] --> Queued
    Queued --> Running: fenced claim
    Running --> RetryWait: retryable failure
    RetryWait --> Running: backoff elapsed
    Running --> Succeeded: complete reconciliation
    Running --> Partial: positive-only partial apply
    Running --> Failed: permanent or exhausted
    Queued --> Cancelled: no request interest
    Queued --> Superseded: target changed
    Running --> Superseded: pre-apply fence
```

Every claim captures an owner, random lease token, monotonically increasing generation, platform, normalized Board ID, and discovery configuration revision. The worker checks eligibility at enqueue and claim. Immediately before applying a fetched snapshot, `BaseScraper` checks all captured values again inside the same `BEGIN IMMEDIATE` transaction as ingestion. That transaction owns positive ingest, lifecycle reconciliation, `scrape_log` finalization, notification release, and work finalization. A late worker can finish network I/O but cannot change those facts.

```mermaid
stateDiagram-v2
    [*] --> Disabled
    Disabled --> Waiting: enable / next=now+interval
    Waiting --> Waiting: due / one durable request
    Waiting --> Waiting: overdue / one catch-up
    Waiting --> Waiting: edit interval / reset from now
    Waiting --> Disabled: pause / clear next due
```

UTC and absolute elapsed-time arithmetic are authoritative. The IANA timezone controls display only. A forward jump advances over every elapsed boundary but materializes at most one catch-up. If a scheduled request is still active, the boundary count is recorded on it and no second scheduled request is created. Backward jumps cannot duplicate a boundary because scheduled boundaries are unique. Run now never changes the automatic cursor.

New inserts create hidden `pending_reconciliation` notification events only during durable v4 work. A complete authoritative snapshot promotes every seen pending event and creates one inbox row; it suppresses pending events proven absent. A partial snapshot never releases a notification. Updates, reopens, closures, discovery changes, operational failures, legacy jobs, and pre-v4 rows do not notify.

```mermaid
flowchart LR
    Insert[New exact source occurrence] --> Pending[Pending reconciliation]
    Pending -->|complete and seen| Ready[Ready event]
    Pending -->|later complete and absent| Suppressed[Suppressed]
    Ready --> Inbox[One dashboard inbox row]
    Ready -->|enabled after activation watermark| Digest[Deterministic Telegram digest]
    Digest -->|accepted| Sent[Succeeded]
    Digest -->|definitive transient| Retry[Retry wait]
    Digest -->|ambiguous| Unknown[Delivery unknown]
```

Telegram is outbound-only and requires `TELEGRAM_NOTIFICATIONS_ENABLED=true`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_CHAT_ID`. Enabling stores the current event watermark, not credentials, and does not send old inbox rows. Digests are canonical-request grouped, deterministically ordered and bounded. Definitive failures retry; successful deliveries never retry; ambiguous provider outcomes require an explicit operator retry with a possible-duplicate confirmation.

## 10. Interfaces

| Method/path | Contract |
|---|---|
| `POST /api/companies` | Name required; 202 added/reactivated+queued, 200 idempotent existing |
| `POST /api/companies/{id}/discovery` | Optional career URL, platform/Board ID hints, retry/reverify |
| `GET /api/companies/{id}/discovery` | State, targets, progress, evidence, history, actions, registry health |
| `POST /api/companies/{id}/discovery/cancel` | Idempotent cancellation request |
| `POST /api/companies/{id}/discovery/resolve` | `use_candidate` or `keep_current` |
| `POST /api/companies/discovery/bulk` | Queue unresolved/failed; optional unsupported inclusion |
| `GET /api/companies/discovery/summary` | State totals, queue/worker/registry health, eligible count |
| `POST /api/scrape` | Durable manual request; 202 new queue, 200 idempotent/no-op, 409 explicit ineligible |
| `GET /api/scrape/requests[/{id}]` | Persistent request history/detail and progress |
| `POST /api/scrape/requests/{id}/cancel` | Remove request interest; shared work survives when still needed |
| `POST /api/scrape/requests/{id}/retry` | New linked request for currently eligible failed/partial targets |
| `GET /api/automation/summary` | Schedule, eligibility, queue, lease, and last-success health |
| `GET/PATCH /api/automation/schedule` | Revision-fenced global interval and display-timezone state |
| `POST /api/automation/run-now` | Durable explicit global request; automatic cursor unchanged |
| `GET /api/notifications` | Persistent inbox list |
| `GET /api/notifications/summary` | Unread and Telegram delivery health |
| `POST /api/notifications/{id}/read` | Idempotently mark one inbox row read |
| `POST /api/notifications/read-all` | Mark all inbox rows read |
| `POST /api/notifications/deliveries/{id}/retry` | Operator retry; unknown outcomes require duplicate confirmation |

Deprecated classify endpoints enqueue discovery and return the new asynchronous contract. Legacy ATS update fields are hints. Invalid inputs use 422; unknown companies 404; unresolved/ineligible operations 409.

The dashboard uses persistent badges, Board ID terminology, optional input only after unresolved discovery, scope proposal controls, registry warnings, and enabled scrape actions only for eligible companies. HTMX returns out-of-band row/summary/panel swaps. It never returns `HX-Refresh`. One-second polling exists only while a run is active; terminal partials omit the polling trigger.

## 11. Operations, rollout, and recovery

```bash
make check
make test
make assets
make docs-check
make discovery-smoke-test ARGS='--company "Example" --platform greenhouse --board-id example'
make smoke-test
make scheduler ARGS="status"
```

All development and automated verification must use temporary database, registry, backup, log, clock, and transport paths. Do not run a Phase 5.4 entrypoint against the active database during development.

Controlled rollout:

1. Stop dashboard, discovery, scraper, synchronization, foreground workers, and unmanaged SQLite/YAML writers.
2. Require no active discovery/scrape claims, no live leases, a drained registry outbox, healthy registry agreement, schema v3, and clean integrity/FKs.
3. Record every v3 table count/hash plus the registry hash, and retain a checksum-verified registry copy.
4. Start exactly one v4 entrypoint with the configured backup directory; let it create one verified v3 backup and checksum.
5. Before enabling workers, verify schema 4, every retained v3 hash, legitimate discovery history, one disabled four-hour schedule, no v4 execution/notification history, null legacy scrape references, and unchanged registry content.
6. Start the dashboard and confirm automation/discovery leases. Startup must not create a scrape request or perform an ATS request.
7. Queue controlled Greenhouse and Lever manual canaries, then test Run now, cancellation, retry, and restart recovery while scheduling remains disabled.
8. Set `Asia/Kolkata`, explicitly enable the four-hour schedule, and observe the first due boundary. Keep Telegram disabled until inbox evidence is stable.

Recovery:

1. Stop every Jobify process.
2. Preserve the v4 DB, registry, and logs as checksum-verified diagnostics.
3. Verify retained v3 DB and pre-v4 registry checksums.
4. Copy them to temporary restore paths and verify integrity, FKs, schema, counts/hashes, and YAML validity.
5. Atomically replace active files, restore Phase 5.3-compatible code, verify again, and ensure no automation/Telegram process remains before restart.
6. Retain every original backup and diagnostic permanently.

## 12. Verification contract

Tests cover fresh/v1/v2/v3 migration, one concurrent backup, full retained hashes including nonempty discovery history, pending-chain rollback, restore after post-check failure, constraints/indexes/append-only triggers, strict empty envelopes, ambiguity, unsupported/custom fixtures, SSRF/DNS/redirect/body limits, request/key/scope idempotency, schedule arithmetic, leases/retries/restart/cancellation, stale results, notification promotion/suppression, Telegram definitive/ambiguous outcomes, registry export/retry/conflict, 200/202/404/409/422 APIs, persistent HTMX without refresh, real-Uvicorn responsiveness, Chromium focus/mobile/console behavior, and all Phase 5.2/5.3 regressions.

Live smoke checks are intentional, read-only, and separate from deterministic tests. Runtime counts are rollout observations, never documentation truth.
