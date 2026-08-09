# Architecture

Canonical behavior and architecture live in
[docs/JOBIFY_GUIDE.md](docs/JOBIFY_GUIDE.md). Current state and next work live in
[docs/STATUS.md](docs/STATUS.md); durable rationale lives in
[docs/DECISIONS.md](docs/DECISIONS.md). Dated external-product observations live in
[docs/MARKET_RESEARCH.md](docs/MARKET_RESEARCH.md), while unapproved future proposals
live in [docs/ROADMAP.md](docs/ROADMAP.md).

The guide owns the implemented feature matrix, high- and low-level architecture,
schema/migrations, source identity policy, adapter/API contracts, operations,
testing, and privacy boundaries. The roadmap must never be read as evidence that a
feature exists or a decision is approved. Maintain the complete documentation set
according to the repository instructions.

The current Phase 5.5.1 boundary has four local trust zones:

1. SQLite stores the authoritative immutable profile revisions, document metadata,
   per-job selections (including explicit application country), pairing hashes,
   sanitized autofill events, and one confirmed submission per job.
2. Managed private storage keeps immutable PDF/DOCX bytes under opaque names. The
   database and this directory must be backed up and restored together.
3. The localhost dashboard owns profile/document management and exposes an
   opt-in protocol-v2 extension bridge restricted to one exact loopback origin,
   paired Chromium origins, bearer hashes, installation IDs, and short-lived fill
   capabilities. Session and approved-document reads use authenticated POST so
   Chromium supplies Origin without weakening the missing/null-origin rejection.
4. The Manifest V3 extension inventories only the active supported application tab,
   opens its side panel from an explicit toolbar action that grants temporary
   `activeTab`, previews before mutation, re-fingerprints before fill, and has no code
   path for final submission. Pairing survives the bounded post-permission tab retry
   path, and fresh installation identity is single-flight.

`autofill/` owns validation, deterministic mapping, pairing, capabilities, managed
documents, sanitized audit, and explicit application confirmation. `extension/src/`
owns the Greenhouse/Lever DOM contracts and fill/undo engine. Scraping, scheduling,
discovery, source lifecycle, and notifications remain independent of this flow.

Country boundaries are explicit and independent: residence country describes the
saved address, phone country constrains split-phone mapping, and a job's application
country selects only the matching country-scoped authorization/sponsorship facts.
The application country is part of the durable selection, preview session, plan
fingerprint, and stale-selection fence; no layer derives it from a job location.
Historical v5 sessions retain null country/mapping provenance and are readable but
cannot approve or use a fill capability. New sessions bind country and mapping
contract v2 into the server/extension plan fingerprint.
