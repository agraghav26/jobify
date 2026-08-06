# Jobify

Jobify is a local, single-user job-search inbox for Greenhouse and Lever career boards. It preserves every source occurrence by `(source, source_scope, source_job_id)`, provides a localhost dashboard for review and application tracking, and can optionally tailor a resume through Anthropic, OpenAI, or a keyless local Ollama model.

Phase 5.4 adds durable scraping, elapsed-time scheduling, and new-job notifications. Every manual, CLI, Run-now, and scheduled trigger enters one SQLite queue; a lease elects one worker owner and the existing exact-source reconciliation pipeline remains the only ingestion primitive. The global schedule starts disabled, defaults to four hours, and waits one full interval when enabled. The dashboard inbox receives only newly inserted jobs confirmed by a complete authoritative snapshot. Optional Telegram digests are disabled unless the enable flag, token, and chat ID are all present.

Phase 5.3 company discovery remains the sole admission authority. Enter only a company name: Jobify queues background probes, retains explainable evidence, and marks the company scrape-ready only after an exact Greenhouse or Lever Board ID passes strict endpoint verification. Workday, Ashby, custom, and other sources stay visible as unsupported. Discovery never starts a scrape and never changes jobs.

Source lifecycle remains independent from the user's workflow. Jobs remain `new`, `applied`, `interview`, `offer`, or `rejected`, while their portal occurrence is separately `open` or `closed_at_source`. Durable scheduling and reconciliation-gated notifications are implemented in Phase 5.4. Additional ATS adapters, matching/ranking, deeper application workflow, and application assistance remain future proposals.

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

On the first Phase 5.4 startup, an existing versioned database is migrated automatically to schema v4. Jobify locks the database, re-reads its version, creates one verified online backup, applies the entire pending migration chain in one transaction, verifies every retained table/column hash (including legitimate Phase 5.3 history), and restores the backup if post-commit verification fails. The v4 schedule is disabled and no request or notification history is fabricated. Do not use `rebuild-db` as an upgrade path.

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
make dashboard        # production-style localhost server
make dashboard-dev    # localhost server with reload
```

`company_registry.yaml`, `user_profile.yaml`, `.env`, databases, logs, and backups are private/ignored. `companies.txt` remains supported only as a deprecated name-import format.

The maintained documentation set is:

- [docs/JOBIFY_GUIDE.md](docs/JOBIFY_GUIDE.md): canonical product behavior and architecture.
- [docs/STATUS.md](docs/STATUS.md): current implementation state, verification, and next batch.
- [docs/DECISIONS.md](docs/DECISIONS.md): important decisions and their rationale.
- [docs/MARKET_RESEARCH.md](docs/MARKET_RESEARCH.md): dated public-product comparison and lessons.
- [docs/ROADMAP.md](docs/ROADMAP.md): proposed personal-tool phases and decisions awaiting approval.
- [PROJECT.md](PROJECT.md): original vision, not a current implementation contract.
