# Jobify System Guide

Status: Phase 5.5.1 country-aware application profile and reviewed autofill
Canonical for: product behavior, architecture, safety, operations, tests, and recovery
Last updated: 2026-08-09

## 1. Product contract

Jobify is a local, single-user job-search inbox. Add a company by name, let durable background discovery identify its public career source, then enqueue manual or scheduled work only for verified Greenhouse or Lever Board IDs. Discovery never scrapes, applies, sends messages, or mutates jobs.

The supported lifecycle is:

1. Enter a company name and select **Add and discover**.
2. SQLite atomically stores the company, initial state, queued run, and registry-outbox revision.
3. The request returns immediately. The page polls persisted state while a worker probes bounded candidates.
4. A unique strictly verified Greenhouse/Lever Board ID becomes `ready_to_scrape`; credible Workday, Ashby, custom, or other evidence becomes `unsupported`; ambiguous/absent evidence becomes `needs_input`; exhausted infrastructure retries become `failed`.
5. **Scrape jobs**, **Scrape All**, CLI, **Run now**, and due schedule ticks create durable logical requests and coalesced exact-scope work.
6. Complete reconciliation updates the inbox for newly confirmed jobs. Optional Telegram sends only post-activation consolidated digests.
7. In **Your application details**, the user uploads a résumé, reviews/removes its unapproved draft additions, and clicks **Save profile** to validate, append, and activate one immutable local application-profile revision with selected PDF/DOCX versions.
8. For that retained job, the user pins the profile/documents and explicitly chooses the application country; Jobify never derives it from the source location.
9. An explicitly paired Chromium extension inventories the exact retained Greenhouse or Lever application page and asks Jobify for a deterministic preview.
10. The user reviews each proposed action and attachment, separately reconfirms any sensitive declaration, and explicitly authorizes the selected fill actions.
11. The extension rechecks the page fingerprint, fills only approved actions, and leaves unknown, ambiguous, prohibited, or unsupported fields visible for manual completion.
12. The user reviews the employer form, personally clicks Submit, and explicitly confirms **Mark applied** only after observing acceptance.

Per-company schedules, cron expressions, active windows, OS service installers, email/browser/WhatsApp notifications, Workday/Ashby/custom ingestion, LinkedIn ingestion, cross-source merging, matching/scoring, autonomous or background application submission, CAPTCHA/login automation, and public hosting remain out of scope.

That sentence defines the implemented Phase 5.5.1 boundary, not a promise that every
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

SQLite schema v3 adds durable discovery runs, evidence, current state, append-only events, worker leases, registry outbox, and registry health. Schema v4 adds global schedule state/events, logical scrape requests, target links, physical work, execution events, inbox events, and credential-free delivery state. Schema v5 adds immutable application-profile and document versions, per-job selections, extension pairing state, reviewed-autofill sessions/events, explicit workflow events, and confirmed submissions. Schema v6 adds nullable application-country provenance to job selections and preview sessions plus a nullable mapping-contract version for legacy-session fencing. Compatibility columns `companies.ats_platform`, `ats_slug`, `career_page_url`, and `last_verified` remain projections of accepted configuration. Services update accepted state and compatibility columns in the same transaction.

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
    application_profile_state ||--o| application_profile_revisions : activates
    application_profile_revisions ||--o{ application_profile_document_defaults : selects
    application_documents ||--o{ application_document_versions : versions
    jobs ||--o| job_application_selections : chooses
    extension_pairings ||--o{ autofill_sessions : owns
    jobs ||--o{ autofill_sessions : previews
    autofill_sessions ||--o{ autofill_events : audits
    jobs ||--o| application_submissions : confirms
    application_submissions ||--|| job_workflow_events : records
```

Migration 003 backfills exactly one state row per existing company without fabricating runs, evidence, events, or discovery timestamps. A Greenhouse/Lever row is ready only when the same company/platform/normalized Board ID matches a latest complete Phase 5.2 `reconciled` scope. Existing unsupported platforms receive legacy-detected unsupported state. All other rows need input. Historical `last_verified` alone is not proof.

Migration 004 preserves every v3 history row, creates one disabled four-hour `Asia/Kolkata` schedule, leaves all legacy scrape work references null, preserves the compatibility `notifications` table byte-for-byte, and creates no v4 request/event/inbox/delivery history.

Migration 005 preserves every v4 row and schedule/delivery setting, creates exactly one inactive application-profile state, and creates no profile revision, document, job selection, pairing, autofill, workflow, or submission history. Existing jobs marked applied remain valid legacy workflow state; Jobify does not fabricate a Phase 5.5 confirmation for them. Profile revisions, document contents, autofill events, workflow events, and submissions are immutable or append-only by database constraint.

Migration 006 preserves every v5 row across all existing columns and does not rewrite immutable profile JSON. It adds nullable `application_country` to per-job selections and autofill sessions and nullable `mapping_contract_version` to sessions. All three values remain null for pre-v6 history: no country is inferred or backfilled, and no event is fabricated. A retained v5 preview remains readable history but cannot be approved or use an old capability because only sessions carrying the current mapping contract may mutate a form.

Automatic migration holds a database-specific lock, re-reads `user_version`, verifies integrity/FKs, hashes every retained table across its pre-migration columns, creates and verifies one online backup plus SHA-256 sidecar, and applies all pending SQL in one `BEGIN IMMEDIATE` chain. Post-commit failure retains a version-labelled diagnostic snapshot, atomically restores a verified backup copy, verifies it, and aborts. Fresh databases apply 001–006 without backup. Unversioned legacy schemas remain refused.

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

UTC and absolute elapsed-time arithmetic are authoritative. The IANA timezone controls display only. A normal worker wake-up at or shortly after one due boundary remains labelled `scheduled`; `scheduled_catch_up` is used only when two or more interval boundaries are due. A forward jump advances over every elapsed boundary but materializes at most one catch-up. If a scheduled request is still active, the boundary count is recorded on it and no second scheduled request is created. Backward jumps cannot duplicate a boundary because scheduled boundaries are unique. Run now never changes the automatic cursor. This Phase 5.4.1 label correction applies only to future materialization and never rewrites existing request history.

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

## 10. Your application details and reviewed autofill

### Profile and managed documents

SQLite is the sole application-fact authority. `user_profile.yaml` remains the legacy AI-provider/preferences input and is never imported into autofill. One **Save profile** click is explicit approval to submit the draft for server normalization and validation; if the optimistic active-revision check still passes, one transaction appends an immutable `application_profile_revisions` row and advances the singleton active pointer. Invalid input returns focused errors without saving, and a conflict cannot overwrite a newer revision. Old revisions remain addressable under collapsed **Previous versions**, where **Restore this version** deliberately reactivates one without exposing hashes or the profile contract version in the normal UI. Per-job selections pin one profile revision, an explicit application country, and optional resume/cover-letter versions; later profile or document changes do not silently alter an already reviewed selection. The schema/API keeps application country nullable for retained history and compatible callers, but the dashboard requires it before saving a new selection. A null country does not block unrelated contact mappings; it leaves eligibility unresolved.

The additive v1 fact contract covers identity, contact/address, public HTTPS links, eligibility, availability, compensation preferences, ordered employment/education/certification entries, skills, and exact reusable screening answers. Residence country, phone country/region, and per-job application country are independent recognized ISO alpha-2 values. The phone itself is saved in E.164 form; an optional phone region requires that E.164 phone, constrains a separate phone-country control, and is never derived from the prefix. Authorization and sponsorship live in country-scoped rows: countries must be unique, every row includes at least one explicit boolean, and either unknown boolean may be omitted. Older global booleans remain round-trippable for compatibility and visible for explicit removal, but they are never autofill authority. The UI calls screening entries **Saved answers for employer questions (optional)**: they match exact normalized question text, may be narrowed to one ATS and Board ID, and are not generated or applied to merely similar questions. **Sensitive answers (optional)** live in a separately serialized projection and cover demographic, disability, veteran, legal, criminal-history, salary-history, and explicitly labelled other-sensitive declarations. They are plaintext inside the user's private local SQLite file by explicit product choice, but are never inferred, default-selected, or included in normal API projections or logs; every use still requires per-form reconfirmation.

Resume and cover-letter files are immutable managed copies, not references to mutable user paths. Import accepts a content-verified PDF or DOCX up to 10 MiB, stages metadata, writes an opaque UUID filename under the mode-0700 private directory, fsyncs, then marks the version available. Individual files use mode 0600. The active SQLite file and present WAL sidecars are also tightened to 0600; configured backup trees and private-data bundles are 0700 with contained files at 0600, including retained older backup material. Stored size and SHA-256 are checked on every read. Archive hides a document from future selection without deleting its history. SQLite and the managed document directory form one recovery unit; `make private-data-backup` copies and verifies both with a manifest.

DOCX admission reads and bounds the raw ZIP end-of-central-directory metadata before
Python materializes any entry list. ZIP64/multi-disk containers, more than 2,000
entries, and more than 50 MiB expanded content fail closed.

**Résumé and files** appears before the long profile form, and **Upload résumé** is
the normal import action. A document mutation refreshes the managed-document list
and default-document choices without replacing the profile form, so existing unsaved
values are not discarded. A résumé upload additionally runs bounded local extraction
and adds only unambiguous, non-conflicting values to the browser draft. Those values
carry a visible **From résumé** marker plus an accessible source description; color is
only a secondary cue. Targeted undo applies only to the latest successful résumé
import/refill and preserves any value edited afterward; a failed or no-op later read
does not discard the earlier fill's markers or undo boundary. Editing a value turns it
into an ordinary user draft value. Cover-letter uploads never run résumé extraction.

The everyday page keeps personal details, work eligibility, employment, education,
links, and skills prominent. Compensation, availability, certifications, and other
secondary fields live under **Optional details**. Collapsed **Advanced** contains the
plain-language **Saved answers for employer questions (optional)** and **Sensitive
answers (optional)** controls. Collapsed **Browser autofill** contains pairing and
bridge status; normal users do not see environment-variable setup instructions in the
profile workflow.

The editor shows a dirty-state warning, keeps **Save profile** reachable, disables an
employment end month when **Current role** is selected, and warns before navigation
with unsaved changes. Clicking **Save profile** sends the current draft through server
validation and is itself explicit approval to append the immutable revision; there is
no intermediate whole-profile review screen or second approval control. While the
write is running, the complete profile workspace is temporarily locked and the
external status announces progress. Browser-detected invalid controls receive focus;
server validation failures are announced in the focused status message. A recoverable
write failure unlocks the editor for retry without discarding the draft.
Employment, education, and certification inputs ask for `YYYY-MM`; the server
continues accepting retained `YYYY-MM-DD` values for backward compatibility.

Each new résumé version is parsed automatically, and **Fill missing details from résumé**
can request the same operation again for an existing immutable version. DOCX and
text-based PDF parsing runs outside the dashboard process with hard
CPU, memory-growth, wall-time, input/output, page, expanded-container/stream, unit,
and character bounds. Only one extraction process runs at a time; a second request
fails fast for an explicit retry instead of multiplying memory use. The child
receives document bytes but not the parent process's credentials or environment, and
PDF extraction cannot invoke external decoders. Scanned/image-only, encrypted,
malformed, and oversized documents stop with a visible unsupported or failed result;
there is no OCR or cloud-AI fallback. Extractor contract v2 recognizes cautious header
identity/contact/profile links, explicit skills, pipe-delimited records, and bounded
common employer-first or institution-first multiline history. Ambiguous title-first,
three-line, year-only, graduation-only, and other unsupported layouts stay manual.
Suggestions contain only bounded
values and hashed provenance—not raw résumé text or evidence snippets—and remain
transient. Jobify never overwrites a non-empty scalar field, chooses among conflicting
scalar candidates, or exceeds the profile's collection limits. Unique structured and
list values may be added to the unsaved draft, but still require the ordinary
server-validated **Save profile** approval.
Contact suggestions come only from the bounded résumé header or an explicit Contact
section; reference contacts are ignored. Postal-address components, residence or
application country, phone region/calling code, country-scoped eligibility,
sponsorship, availability, compensation, screening answers, and sensitive/legal
answers are never inferred from a résumé.

```mermaid
flowchart LR
    Import[Upload résumé PDF or DOCX] --> Verify[Verify type size and hash]
    Verify --> Version[Immutable managed version]
    Version --> Extract[Bounded local extraction]
    Extract --> Draft[Highlighted unsaved draft additions]
    Draft --> Edit[Edit saved facts: review remove or undo additions]
    Edit --> Save[Save profile: validate and explicitly approve]
    Save --> Active[Append and activate immutable revision]
    Active --> Select[Pin profile documents and application country per job]
    Version --> Select
    Select --> Preview[Mandatory employer-form autofill preview]
```

### Pairing and trust boundary

Everyday pairing and status controls appear only when the user expands **Browser
autofill**. This placement does not merge profile saving with form approval: every
employer-form fill still begins with the extension's non-mutating preview and
requires approval of the selected actions.

The extension bridge is disabled unless `AUTOFILL_BRIDGE_ENABLED=true`. Its configured origin must be one exact `http://127.0.0.1:PORT` value. Dashboard middleware rejects other Host headers, cross-origin browser writes, cross-site Fetch Metadata, and mismatched double-submit CSRF tokens; responses use no-store, frame denial, a self-only CSP, no MIME sniffing, no referrer, and a restrictive Permissions Policy. Interactive API documentation is disabled unless explicitly enabled for development.

The dashboard creates a random, single-use pairing code valid for five minutes and at most five failed attempts. Exchange binds a random bearer credential to one Chromium extension origin, installation UUID, extension version, and protocol v2. SQLite stores only hashes of pairing codes and bearer tokens. Subsequent bridge calls require all of exact extension origin, bearer token, installation ID, and protocol header. Every protocol-v2 request rejects a missing, `null`, malformed, or unpaired extension Origin; Host, narrow CORS, and dashboard CSRF protections remain independent fences. Chromium can omit Origin on extension `GET` fetches, so the production session handshake and approved-document retrieval use authenticated `POST` rather than weakening the server. Retained compatibility `GET` routes pass through the same strict checks and never admit a missing Origin. Pairing can be revoked in the dashboard; the extension's **Forget pairing** also deletes its trusted-context credential and removes optional localhost permission.

The Chromium 116+ Manifest V3 package declares `activeTab`, `scripting`, `storage`, and `sidePanel`, plus optional `http://127.0.0.1/*` access requested only during pairing. It has no persistent ATS host permission, page-world listener, third-party code, analytics, proxy use, or cloud call. Clicking the Jobify toolbar action grants temporary active-tab access and then opens the side panel; persisted automatic panel behavior is disabled because opening a panel alone is not an active-tab grant. The keyboard command remains available. A temporary `active_tab_unavailable` result after the localhost permission prompt receives bounded retries and an explicit check-again/reopen path while retaining the pairing. Fresh-install installation-ID creation is single-flight within a worker epoch and resets only after a definitive storage failure. The service worker rejects messages not originating from its own extension UI and revalidates the tab's exact supported target before each operation.

```mermaid
flowchart TD
    Page[Greenhouse or Lever page] -->|salted inventory only| Content[Isolated content script]
    Panel[Extension side panel] --> Worker[MV3 service worker]
    Content --> Worker
    Worker -->|paired origin + token + installation + protocol| Bridge[Opt-in localhost bridge]
    Bridge --> Profile[SQLite profile metadata]
    Bridge -->|approved upload only + short capability| Docs[Managed private document]
    Worker -->|approved actions only| Content
    Content -. no submit primitive .-> Review[User reviews and clicks Submit]
```

### Inventory, preview, fill, and undo

Only canonical direct HTTPS targets are supported: official Greenhouse `/BOARD/jobs/JOB` and Lever `/BOARD/JOB[/apply]` URLs with no credentials, custom port, query, fragment, encoded path trick, or identity mismatch. The target must equal a retained `(source, source_scope, source_job_id)` occurrence. Each portal adapter identifies its known DOM contract, visible supported controls, repeatable employment/education groups, guarded `type=button` add-section controls, and a small allowlist of post-submit success markers. Unknown portal/DOM variants stop with manual fallback.

The browser inventory contains semantic descriptors, required/editable/nonblank state, salted current-value digests, hashed option values, normalized visible option labels, group positions, and structural-control IDs plus normalized labels. It never sends raw current form values or raw option values. Python validates the strict bounded contract and independently reclassifies prohibited and sensitive labels. Mapping contract v2 is deterministic: exact standard semantics use the active saved facts; repeatable fields use the same group kind and index; screening and sensitive answers require exact normalized question matching and optional ATS/scope matching; select values require one exact visible-label match. Country code and country-name text representations remain distinct, while residence selects require one exact country identity and reject overlapping names. Split-phone fields use dedicated `phone_country` and `phone_national_number` semantics and are actionable only as one blank, editable pair whose single visible calling-code option names the saved phone country and whose one-to-three-digit prefix matches the saved E.164 value. Bare codes, shared/overlapping country names, ambiguous **Country code** labels, nonblank controls, and partially recognized pairs remain unresolved.

Authorization/sponsorship mappings require a recognized boolean control, an exact declaration-shaped label, the explicit job application country, and one matching saved country row/key. Scoped semantic suffixes and country names are independently cross-checked; missing, invalid, mismatched, or unrecognized country wording remains unresolved. Legacy global eligibility is never consulted. These ordinary eligibility actions are always review-only and unselected by default; they are distinct from separately stored sensitive declarations that require sensitive reconfirmation. The preview shows every exact normalized select label, and both it and the opaque option hash are bound into the approved action identity. Duplicate labels, radio values, free-form motivation, signatures, attestations, CAPTCHA, credentials, government IDs, banking/payment fields, unknown fields, conflicting options, and ambiguous compensation formats remain unresolved.

```mermaid
stateDiagram-v2
    [*] --> PreviewReady: inventory + exact target + saved selection
    PreviewReady --> Approved: user selects actions
    PreviewReady --> Expired: 30 minutes
    Approved --> Filling: approved document read or fill starts
    Approved --> Stale: profile document form or capability changed
    Filling --> Filled: every approved action applied
    Filling --> Stale: stale before mutation or full rollback
    Filling --> Partial: runtime stop with undoable writes
    Filling --> ManualFallback: no usable mutation or incomplete rollback
    Filled --> Undone: user undo
    Partial --> Undone: user undo
    Filled --> Confirmed: user confirms post-submit
    Partial --> Confirmed: user confirms post-submit
    ManualFallback --> Confirmed: user confirms manual submission
```

The form fingerprint binds target, adapter, ordered descriptors, value/option digests, groups, and structural controls. The plan fingerprint additionally binds profile revision, explicit application country, mapping-contract version, selected document hashes, and ordered action IDs. Preview sessions also snapshot the immutable selection. A changed country/profile/document selection, old mapping version, or changed form makes approval/capability use stale. Preview performs no mutation. Ready actions start selected; review and sensitive actions do not. Sensitive actions must be individually selected and the exact selected sensitive ID set must be reconfirmed at approval.

Approval issues a random 60-second capability bound to the pairing, session, immutable selection, fingerprints, and approved action IDs. Document bytes are returned only when that document's upload action was selected. Immediately before filling, the content script re-inventories the exact tab, and immediately before each individual write it rechecks that control's salted value/options and shape. A stale later action or post-write verification failure rolls back earlier Jobify writes without overwriting a user/ATS edit; complete restoration reports stale with zero remaining mutation, while incomplete restoration reports a prominent manual fallback with the possibly changed action IDs. Structural add-section actions run in a separate pass, may click only a guarded connected non-submit button whose live normalized label still matches the preview, require exactly one new section, roll back unexpected empty additions, and force a fresh preview before any value fill.

Approved values use native setters and normal `input`, `change`, and `blur` events without suppressing portal validation. File upload rebuilds one `File` only after filename, MIME type, size, acceptance, and SHA-256 checks. A page-memory undo journal retains prior values only inside the content-script object; undo is one-shot, refuses to remove a changed dynamic section, and reports only restored/failed counts to SQLite. Browser validation produces value-free event counts and stable reason codes. The local fill result and Undo control are shown even if its sanitized audit POST temporarily fails, so a dashboard restart cannot turn a successful mutation into an offered second fill. Durable status preserves `partial` or `manual_fallback`; `requires_repreview` remains a separate flag. If any operation fails, manual completion remains available.

### Explicit application confirmation and privacy

Neither server nor extension contains a final-submit action. A success marker may only offer a confirmation UI. The user must affirm that they personally submitted; then one transaction updates the existing workflow/application projection and appends immutable `application_submissions` and `job_workflow_events` rows. Extension confirmations require and link the exact reviewed profile/document/session provenance. A manual dashboard confirmation remains available without a configured profile and records truthful null provenance instead of fabricating a revision. The unique job constraint and idempotency-key hash make confirmation safe to retry.

Normal persistence and logs contain no raw form body, page HTML, cookie, credential, bearer value, pairing code, document bytes, sensitive answer value, prior undo value, provider body, or token-bearing URL. Only allowlisted identifiers, hashes, counts, versions, statuses, reason codes, and timestamps cross the audit boundary. Jobify never chooses a job, invents a qualification, generates an employer answer, clicks Submit, applies in bulk/background, solves CAPTCHA, logs in, or bypasses portal behavior.

## 11. Interfaces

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
| `GET /api/application-profile[ /revisions/{id}]` | Active state and immutable revision history; sensitive values require an explicit local projection |
| `POST /api/application-profile/revisions/validate` | Normalize a proposed profile without saving it |
| `POST /api/application-profile/revisions` | Append and activate an explicitly approved revision with optimistic state fencing |
| `POST /api/application-profile/revisions/{id}/activate` | Activate an existing immutable revision with optimistic fencing |
| `GET/POST /api/application-documents` | List metadata or create a resume/cover-letter identity |
| `POST /api/application-documents/{id}/versions` | Import a verified immutable PDF/DOCX version |
| `POST /api/application-documents/{id}/versions/{version_id}/profile-suggestions` | Produce transient, local, unapproved suggestions from one immutable résumé version |
| `POST /api/application-documents/{id}/archive` | Exclude a document from future selection without deletion |
| `GET/PUT /api/jobs/{id}/application-selection` | Read or revision-fence the pinned profile, nullable application country, and document choices for one job |
| `GET /api/autofill/pairings` | Local pairing and bridge status; credentials omitted |
| `POST /api/autofill/pairing-attempts` | Create one short-lived, single-use pairing code |
| `POST /api/autofill/pairings/{id}/revoke` | Idempotently revoke an extension installation |
| `/api/extension/v2/*` | Exact-origin, protocol/installation/bearer-bound preview, approval, approved-document, result, undo, and confirmation bridge |

Deprecated classify endpoints enqueue discovery and return the new asynchronous contract. Legacy ATS update fields are hints. Invalid inputs use 422; unknown companies 404; unresolved/ineligible operations 409.

The dashboard uses persistent badges, Board ID terminology, optional input only after unresolved discovery, scope proposal controls, registry warnings, and enabled scrape actions only for eligible companies. HTMX returns out-of-band row/summary/panel swaps. It never returns `HX-Refresh`. One-second polling exists only while a run is active; terminal partials omit the polling trigger.

## 12. Operations, rollout, and recovery

```bash
make check
make test
make assets
make extension-check
make extension-package
make private-data-backup
make docs-check
make discovery-smoke-test ARGS='--company "Example" --platform greenhouse --board-id example'
make smoke-test
make scheduler ARGS="status"
```

`make extension-package` currently produces the deterministic, verified artifact for
controlled local installation. A normal Chrome **Add to Chrome** experience requires
a Chrome Web Store-signed release; the current package has not been published. The
store-readiness gaps, recommended Private/trusted-tester channel, privacy/reviewer
requirements, release gates, updates, and rollback are maintained in
[EXTENSION_DISTRIBUTION.md](EXTENSION_DISTRIBUTION.md).

All development and automated verification must use temporary database, registry, managed-document, backup, log, clock, transport, and local HTML-fixture paths. Never use the running scheduler or active database as a fixture, install the development extension into the user's browser automatically, or contact a live ATS application page. Telegram remains independently disabled unless the operator explicitly enables it.

Controlled Phase 5.5.1 v5→v6 rollout:

1. Keep the autofill bridge and Telegram disabled. Preserve the current schedule setting, stop dashboard/workers for the short boundary, and require no active SQLite writers.
2. Create and verify a private-data backup, then record schema-v5 integrity/FKs, table counts, and hashes across every retained column. Migration 006 does not write managed documents, registry YAML, schedule state, or Telegram state.
3. Start exactly one v6 entrypoint with the configured backup directory. Let automatic migration create one verified pre-v6 database backup and checksum; do not use `rebuild-db`.
4. Verify schema 6, every retained v5 count/hash, both `application_country` columns, `mapping_contract_version`, and null values in all three added columns for every pre-v6 row. Confirm old preview rows remain history but cannot be approved.
5. Restart the normal dashboard/workers with the bridge still disabled. Confirm startup creates no profile revision, pairing, scrape request, application confirmation, ATS request, or Telegram delivery.
6. Edit the profile deliberately: select residence and phone countries independently, enter only country-scoped eligibility facts actually known, explicitly remove any legacy globals if desired, and click **Save profile**. That click validates and explicitly approves one new immutable revision; nothing is converted automatically.
7. On one retained canary job, pin the desired profile/documents and explicitly select its application country. Create a new private-data backup after these approved changes.
8. Build/package extension 0.5.6 twice and compare SHA-256. Manually load `extension/dist`; Jobify never installs it. Run the local Greenhouse/Lever country-and-phone fixtures before enabling the bridge.
9. Enable only the exact loopback bridge, pair protocol v2, and repeat the local fixture canary. Keep Telegram disabled. A live employer-form preview/fill is a later deliberate user-observed action, never an automated acceptance test; the user reviews and personally submits.

The 2026-08-09 production-MV3 canary completed those fixture gates with a disposable
Chromium profile, temporary schema-v6 database/document store, and an allowlist that
aborted every unexpected request. It verified close/reopen without re-pairing,
Greenhouse and Lever preview/approval/fill/Undo, approved résumé retrieval,
country-aware and unresolved mappings, zero Submit/final-button activation, and zero
application confirmations. The temporary pairing, credential, browser profile,
database, processes, and diagnostics were removed. This evidence permits a separate
normal-profile bridge rollout; it is not evidence of any live employer submission.

Recovery:

1. Stop every Jobify process.
2. Preserve the v6 database, managed documents, registry, and logs as checksum-verified diagnostics. Revoke or forget the extension pairing before using older code.
3. Verify the retained pre-v6 database backup and the latest compatible private-data backup on temporary paths, including database integrity/FKs and every document size/hash.
4. There is no down migration. Stop the extension bridge, atomically restore a compatible database and managed-document directory as one recovery unit, restore matching code/extension protocol, and verify again before restart.
5. Retain all diagnostics and original backups. Never use `rebuild-db` as rollback.

## 13. Verification contract

Tests cover fresh/v1/v2/v3/v4/v5 migration, one concurrent backup, full retained hashes including nonempty discovery/automation/profile/autofill history, v6 zero-backfill and old-mapping-session fencing, pending-chain rollback, restore after post-check failure, constraints/indexes/append-only triggers, strict empty envelopes, ambiguity, unsupported/custom fixtures, SSRF/DNS/redirect/body limits, request/key/scope idempotency, schedule arithmetic, leases/retries/restart/cancellation, stale results, notification promotion/suppression, Telegram definitive/ambiguous outcomes, registry export/retry/conflict, 200/202/404/409/412/422/426 APIs, persistent HTMX without refresh, real-Uvicorn responsiveness, Chromium focus/mobile/console behavior, and all Phase 5.2/5.3/5.4 regressions.

Phase 5.5/5.5.1 additionally tests profile normalization/immutability/optimistic revisions, single-action save validation and error recovery, recognized-country validation, legacy eligibility round-trip/removal, sensitive projection isolation, managed PDF/DOCX import/recovery/hash checks, bounded extractor-v2 coverage and country exclusions, automatic non-overwriting draft population, latest-operation undo with edited-value preservation, private-data backup, pairing expiry/revocation/origin/installation/protocol-v2 binding, exact application-target identity, cross-language country/mapping-version plan fingerprints, application-country staleness, eligibility mismatch/declaration fences, combined/split-phone controls, exact country identity, structural passes, capability/document scope, idempotent result/undo/confirmation, and hostile inputs. TypeScript tests cover both adapters and extension security contracts. Real Chromium runs only local sanitized Greenhouse/Lever fixtures with all unexpected network aborted and proves native events, file assignment, country-safe selection, undo, stale-form zero mutation, and zero Submit/final-button activation.

Live smoke checks are intentional, read-only, and separate from deterministic tests. Runtime counts are rollout observations, never documentation truth.
