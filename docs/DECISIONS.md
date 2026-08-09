# Jobify decisions

This file records durable product and engineering choices. New entries should state
the decision, why it exists, and what would justify changing it.

## D001 — Source occurrence identity is authoritative

Use `(source, source_scope, source_job_id)`. Company, title, location, description,
or similarity must never automatically merge, suppress, or delete records. This
allows one company to publish multiple similar requisitions safely.

## D002 — Source availability and user workflow are separate

The user's state (`new`, `applied`, `interview`, `offer`, `rejected`) describes their
workflow. Source state (`open` or `closed_at_source`) describes portal
availability. Closing a source occurrence must not erase application history or
change the user's workflow state.

## D003 — First complete absence hides; nothing hard-deletes

One complete and successful exact-scope board reconciliation is
enough to mark an absent identity `closed_at_source` and hide it from the default
active view. Waiting for several misses would keep obviously unavailable jobs in the
inbox. The safeguard is reversibility: retain the database row and reopen it if the
identity returns. HTTP failure, partial parsing, quarantine, or an incomplete result
must never be treated as proof of closure.

## D004 — Dashboard is the primary user interface

Routine company, scrape, job, status, history, and tailoring actions belong in the
dashboard. Terminal commands remain for starting the local server, setup, safe
rebuild/recovery, tests, diagnostics, CI, and optional headless operation. They share
the same services and configured database; they are not separate products.

## D005 — Testing follows the changed surface

Every code change receives automated lint/compile and test coverage. Every UI
behavior change also receives browser-level testing against a real Uvicorn process;
visual presentation changes receive rendered inspection. Live ATS calls are reserved
for intentional smoke checks because external services are nondeterministic.

## D006 — Documentation has explicit ownership

`README.md` owns user entrypoints. `docs/JOBIFY_GUIDE.md` owns canonical behavior and
architecture. `docs/STATUS.md` owns current capability, verification, and next work.
`docs/DECISIONS.md` owns rationale. `docs/MARKET_RESEARCH.md` owns dated observations
from public product sources. `docs/ROADMAP.md` owns unapproved future proposals and
must not be treated as an implementation contract or locked decision. `PROJECT.md`
preserves the original vision and is not evidence that a feature currently exists.

## D007 — Live filters replace results, not the page

Search/location typing uses a short debounce, cancels superseded requests, and asks
a dedicated HTMX GET route for an HTML results partial. The mounted form is not
replaced, so focus and partially typed input remain stable. Select/date controls use
the same path immediately. Responses update the result count and canonical `/jobs`
history URL; a normal form GET remains the no-JavaScript fallback. This keeps the
server-rendered architecture while providing the interaction quality commonly
associated with client-heavy applications.

## D008 — Familiar faceted filtering uses OR within, AND across

Company and location are searchable multi-select facets implemented with Tailwind,
native details/checkbox semantics, small local JavaScript, and the existing HTMX
partial route. Bootstrap is not added because mixing design systems would increase
CSS weight and inconsistency. Repeated selections and comma-separated typed terms
are ORed within their facet; company, location, status, source, date, and text facets
combine with AND. Selected checkbox values appear as removable chips and canonical
URLs retain repeated values. Location facets are derived from unstructured source
strings for usability, but stored source-owned location text is never rewritten.

## D009 — Versioned databases migrate automatically behind a verified backup

The first Phase 5.3 entrypoint upgrades schema v1 or v2 to v3 automatically. A database-specific lock serializes starters; integrity/foreign-key checks, deterministic hashes for every retained table and column, an online backup, a SHA-256 sidecar, and backup-to-source comparison all happen before migration. The complete pending migration chain commits once. Post-commit verification repeats invariants and checks the derived discovery state. Failure before commit leaves the old version unchanged; failure after commit retains a diagnostic v3 snapshot and atomically restores the verified backup. Backups are never automatically deleted. Version-zero legacy schemas remain an explicit rebuild case.

### Phase 5.4 durable automation

Migration 004 is additive. It preserves all v3 discovery, registry-outbox, scrape, job, application, and legacy-notification content; adds nullable work references to `scrape_log`; creates one disabled four-hour schedule; and fabricates no execution or new notification history. The verifier applies the Phase 5.3 empty-history rule only to sources older than v3.

One logical request may point to work already owned by another request. The physical key is normalized company/platform/Board ID/configuration revision. Cancellation removes one request's interest and cancels physical work only when no non-cancelled request remains. A cancelled canonical notification request is reassigned to the oldest remaining interested request.

UTC timestamps and absolute interval arithmetic are authoritative. The IANA timezone affects display only. Enabling or changing the interval sets the next due time to `now + interval`; forward jumps create one catch-up and advance to the next future boundary; an active scheduled request absorbs later due boundaries.

New-job notification candidates are inserted in the same transaction as their job. A partial reconciliation leaves them hidden. A later complete snapshot promotes seen candidates and suppresses absent candidates. Only promoted events create inbox rows. Telegram activation records the current event watermark, so enabling never sends the existing inbox backlog.

Telegram sends through the fixed official HTTPS origin with proxy inheritance disabled. Tokens, chat IDs, message bodies, raw provider bodies, and token-bearing URLs are never stored or logged. Definitive failures can retry; a timeout or worker loss after transmission is `delivery_unknown` and requires explicit duplicate confirmation.

### Phase 5.5 and 5.5.1 private application data

Migration 005 preserves every v4 row, creates one inactive profile state, and creates
no profile, document, pairing, autofill, workflow, or submission history. Migration
006 preserves every v5 row across its existing columns, adds nullable application
country to selections/sessions and nullable mapping-contract provenance to sessions,
and deliberately leaves every new value null for retained history. It creates no
facts or events. Retained v5 previews remain auditable but cannot be approved or use
a fill capability under mapping contract v2.

## D010 — Closed tracked jobs stay visible in Pipeline

The default Jobs view, Recent Jobs, company previews, and Pipeline `new` show source-open rows only. Pipeline `applied`, `interview`, `offer`, and `rejected` includes both source states so portal closure cannot hide active user work. Direct positive-ID detail remains accessible. Closed and All Jobs filters expose every retained occurrence.

## D011 — Persistent snapshot ordering defeats late older responses

Every applied snapshot advances `source_scope_sync` for exactly one normalized source/scope. Ordering uses `(snapshot_at, scrape_id)`, so a response that was fetched earlier cannot overwrite newer committed evidence merely because it finishes later. A newer partial snapshot advances the applied watermark even though it closes nothing. Failed fetches and rolled-back transactions do not advance it. One source/scope may belong to only one company.

## D012 — Every real close/reopen transition is append-only

`job_source_state_events` records each `open → closed_at_source` and `closed_at_source → open` transition with the responsible scrape run and timestamp. Discovery and migration backfill are not transitions. Repeated absence of an already-closed row creates neither a new event nor a new closure timestamp.

## D013 — Readiness requires authoritative exact-target proof

A company is scrape-ready only when an exact normalized Greenhouse or Lever Board ID has a strict valid endpoint envelope, or an exact authoritative Phase 5.2 complete-snapshot proof created before migration. Generic HTTP 200 pages, guesses, legacy `last_verified`, malformed JSON, and manual hints are not readiness. Valid empty endpoint envelopes are authoritative.

## D014 — Name-only onboarding is asynchronous and durable

Company creation requires only a normalized name. Company row, initial state, queued run, and registry outbox entry commit atomically; network work happens later on independent connections. Run input, progress, evidence, retries, cancellation, and outcomes survive browser refresh and process restart. Discovery is a queue consumer, not a scheduler, and never starts scraping.

## D015 — Strong evidence cannot be clobbered by weak evidence

Manual selection plus endpoint verification outranks endpoint verification, which outranks detected platform evidence, which outranks deterministic guesses. Inconclusive and transient re-verification preserves a last-known-good ready target. Only a permanent exact-endpoint 404/410 or a verified unresolved scope conflict demotes readiness. Verification does not expire merely because time passes.

## D016 — Supported scope changes require confirmation

A newly verified Board ID that differs from the accepted Board ID is a proposal. Both values remain visible, the company becomes ineligible, and only **Use new Board ID** or **Keep current Board ID** resolves it. Accepting queues one final endpoint verification. No accepted scope change reconciles jobs from the old scope, and discovery never transfers another company's scope ownership.

## D017 — SQLite authority is mirrored through an outbox

SQLite is immediate operational authority; registry version 1 remains a durable accepted-configuration mirror. Every accepted configuration/watchlist mutation increments one global revision and appends an outbox row in the same transaction. Export uses a verified pre-write backup, same-directory fsync, atomic replace, reload validation, hashes, and idempotent acknowledgement. Missing YAML may be exported; externally changed YAML enters conflict and is never silently overwritten.

## D018 — Discovery HTTP access is fail-closed

All user and generated URL access passes one policy that accepts only public HTTP(S) hosts, rejects credentials/fragments/nonstandard ports/IP literals/local names, validates every DNS answer and redirect, forbids HTTPS downgrade, disables environment proxies, verifies TLS, limits redirects and decoded bytes, and records only bounded diagnostics and payload hashes. Supported ATS API URLs come only from fixed templates and validated Board IDs.

## D019 — Browser autofill is reviewed; submission is always manual

Jobify may use an explicitly paired local browser extension to preview and fill a
supported application form from user-approved, versioned profile values and selected
documents. It must leave unknown or ambiguous fields unresolved, never infer
sensitive/legal declarations, and visibly identify every warning before the user
proceeds.

Authorization and sponsorship additionally require an explicit per-job application
country and an exact matching saved country row. They remain review-only and
unselected by default; missing or conflicting country context fails closed.

The extension never chooses a job, bypasses CAPTCHA or portal controls, clicks the
final Submit action, or applies in the background. The user reviews the employer's
real form and personally submits it. A detected success page may offer **Mark
applied**, but Jobify changes workflow state only after explicit user confirmation.
This boundary delivers repetitive-data convenience without silently making external
representations on the user's behalf.

## D020 — SQLite owns one immutable application-profile timeline

Reviewed autofill uses one active revision from an append-only SQLite profile
timeline. Clicking **Save profile** after editing is explicit approval: the server
validates the draft, applies the optimistic state check, appends an immutable
revision, and advances the active pointer atomically. **Previous versions** stays
collapsed in the normal interface but retains deliberate **Restore this version**
access. A job may pin a different profile or document selection and its own explicit
application country. Residence country, phone country, and application country are
separate facts and never substitute for one another. Legacy global eligibility
booleans remain compatible history but are not autofill authority.
`user_profile.yaml` remains legacy AI/preferences context and is neither imported
into nor treated as authority for browser filling.

The normal editor calls exact reusable screening facts **Saved answers for employer
questions (optional)** and places them under collapsed **Advanced**. The label does
not broaden matching: an answer is reusable only for the same normalized question
text and any saved ATS/Board scope, and it remains reviewable on the employer-form
preview before filling.

## D021 — Managed application documents are private immutable copies

Resume and cover-letter versions are copied into a private Jobify directory as PDF
or DOCX after bounded type, signature, size, filename, and integrity validation. The
database stores metadata and hashes, not document bodies. Normal migration backup
covers SQLite; the private-data backup command covers one verified SQLite snapshot
and every available managed document together.

## D022 — The browser bridge is opt-in, paired, and capability-limited

The Manifest V3 extension has no persistent ATS host access. `activeTab` permits an
explicit user-started inspection of the current supported form, while optional
loopback access is requested during pairing. The bridge is disabled by default,
accepts one exact Chromium extension origin plus a hashed bearer credential, and
uses short-lived, one-use capabilities bound to a profile revision, document
selection, application country, mapping-contract version, form fingerprint, and
approved action IDs. Revocation or any selection change invalidates later access and
fills.

The toolbar action explicitly opens the side panel from its click callback so the
browser grants temporary active-tab access; automatic panel opening is not treated as
an equivalent grant. Installation identity is initialized once per worker epoch even
under concurrent startup. Authenticated session and approved-document reads use
`POST` because Chromium may omit Origin on extension `GET`; this transport choice
never permits a missing or `null` Origin and does not relax Host, CORS, bearer,
installation, protocol, capability, or CSRF checks. A transient loss of the active
tab after the localhost permission prompt is recoverable by bounded retry or reopening
from the toolbar without reinstalling or pairing again.

## D023 — Sensitive declarations are stored only by explicit opt-in and reconfirmed

The private local SQLite profile may contain user-entered demographic, disability,
veteran, criminal-history, salary-history, and other sensitive/legal declarations
because this is a single-user local tool. They remain isolated from the normal profile projection,
are never inferred or selected by default, and require explicit per-form approval.
The editor presents them as **Sensitive answers (optional)** under collapsed
**Advanced**; that friendlier label and placement do not weaken this boundary.
Their values, raw employer forms, credentials, cookies, and document bodies never
enter normal logs or autofill audit rows. Passwords, CAPTCHA, signatures,
attestations, government IDs, and banking data are never stored or filled.
Country-scoped authorization and sponsorship are ordinary factual review fields,
not demographic/sensitive declarations; they still never become default-selected.

## D024 — Submission confirmation is explicit and idempotent

A fill result never marks a job applied. After the user personally clicks the
employer's Submit control and sees an acceptance result, the extension may offer a
separate confirmation. That action atomically records one confirmed submission per
job, one append-only workflow event, and the existing application projection. The
record contains available profile/document/session identity and timestamps, never
submitted form values or HTML. Extension confirmations require exact reviewed
provenance; a dashboard confirmation for a fully manual application may retain null
profile/document/session provenance rather than fabricate a profile revision.

## D025 — Résumé extraction proposes facts but never becomes profile authority

Managed résumé versions may be parsed locally into transient, unapproved profile
suggestions. Importing a résumé automatically requests local extraction and adds only
unambiguous, non-conflicting suggestions to the unsaved browser draft; cover-letter
imports do not. Existing non-empty editor values always win, imported draft values are
visibly attributed and can be removed or undone. A failed or no-op later extraction
preserves the last successful fill's provenance and undo boundary, and a parser failure
never turns a successful immutable import into a failed import. The same action can be requested
again for an existing résumé version. No suggestion becomes autofill authority until
the user saves a server-validated profile.

The initial Phase 5.5 editor exposed **Review changes**, followed by **Approve & save
profile**; that final button—not an additional checkbox—was the recorded explicit
approval. The 2026-08-08 usability amendment removes the intermediate profile-review
screen and renames the final action **Save profile**. That one click is now the
explicit approval to validate, append, and activate the immutable revision. This is
a presentation change only: focused validation errors, optimistic conflict fencing,
dirty-state warnings, and workspace locking through success or a recoverable failure
remain. It does not remove or weaken the separate mandatory employer-form preview,
action selection, and sensitive reconfirmation in the extension.

Extractor contract v2 supports DOCX and text-based PDF content, cautious header
identity/contact/profile links, explicit skills, pipe-delimited records, and bounded
common employer-first or institution-first multiline history. Ambiguous title-first,
three-line, year-only, graduation-only, and other unsupported layouts remain manual;
confidence never turns a suggestion into authority. Both parsers run in a
separate local process with CPU, memory-growth, wall-time, input, output, expanded
container/stream, page, unit, and character bounds. One process-wide extraction slot
prevents aggregate memory amplification, and PDF text extraction cannot invoke an
external image decoder. Encrypted, scanned, malformed, oversized, and ambiguous
content fails closed; OCR and cloud AI are not silent fallbacks. It never infers a
phone region/calling code, residence or application country, country-scoped work
authorization, sponsorship, compensation, screening
answers, or sensitive/legal declarations. Raw extracted text and evidence snippets
are not stored or logged; transient provenance contains only the immutable document
hash, parser version, bounded locator, and evidence hash.

## D026 — Country context is explicit and non-transferable

Residence country describes the saved address; phone country constrains only a split
phone control; application country selects the eligibility row for one job. Each is
a recognized ISO alpha-2 value entered or selected explicitly. Jobify never derives
one from another, from résumé text, from a job's free-text location, or from an E.164
prefix.

Only country-scoped authorization/sponsorship rows may answer employer declarations.
Legacy globals never fill. The extension validates strict declaration/control
semantics and binds the server-returned application country and mapping version in
the plan fingerprint. The server independently validates declaration shape, country
semantics, control type, visible options, and exact application-country agreement.
Eligibility actions remain review-only. Split-phone filling requires one
blank editable country/number pair, an option naming exactly the saved phone country,
and a matching one-to-three-digit E.164 prefix. Bare, shared, overlapping, nonblank,
or partially recognized controls stay unresolved. Application country and mapping
contract version are persisted in the preview and cross-language plan fingerprint;
changing either makes prior approval/capability state stale.
