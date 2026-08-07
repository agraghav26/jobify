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

The current Phase 5.5 boundary has four local trust zones:

1. SQLite stores the authoritative immutable profile revisions, document metadata,
   per-job selections, pairing hashes, sanitized autofill events, and one confirmed
   submission per job.
2. Managed private storage keeps immutable PDF/DOCX bytes under opaque names. The
   database and this directory must be backed up and restored together.
3. The localhost dashboard owns profile/document management and exposes an
   opt-in, versioned extension bridge restricted to one exact loopback origin,
   paired Chromium origins, bearer hashes, installation IDs, and short-lived fill
   capabilities.
4. The Manifest V3 extension inventories only the active supported application tab,
   previews before mutation, re-fingerprints before fill, and has no code path for
   final submission.

`autofill/` owns validation, deterministic mapping, pairing, capabilities, managed
documents, sanitized audit, and explicit application confirmation. `extension/src/`
owns the Greenhouse/Lever DOM contracts and fill/undo engine. Scraping, scheduling,
discovery, source lifecycle, and notifications remain independent of this flow.
