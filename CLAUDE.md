# Repository instructions

Read [docs/JOBIFY_GUIDE.md](docs/JOBIFY_GUIDE.md),
[docs/STATUS.md](docs/STATUS.md), and [docs/DECISIONS.md](docs/DECISIONS.md)
before changing behavior.

- Preserve source occurrence identity as `(source, source_scope, source_job_id)`. Never merge, suppress, or delete a job because company, title, location, or description looks similar.
- Absence may close a job only after an authoritative, complete reconciliation of the exact normalized `(source, source_scope)`. Failed, partial, quarantined, conflicting, interrupted, or superseded runs may never close by absence; positive sightings may still update or reopen.
- Discovery never inserts, updates, closes, or reopens jobs and never creates scrape or Phase 5.2 lifecycle records.
- Scraping requires an active company plus protected exact Greenhouse/Lever Board ID proof. Fail closed on projection, ownership, invalidation, or proposal conflicts.
- A manual career URL is retained but never short-circuits broader probing. Weaker guesses or detections never replace stronger accepted verified evidence or advance `last_verified`.
- SQLite is operational authority. Accepted configuration changes and registry-outbox rows commit together; external YAML divergence requires explicit resolution.
- Use raw SQLite and numbered SQL migrations. Do not introduce an ORM.
- Keep JSON APIs and HTMX HTML actions separate; browser containers must receive HTML partials.
- Keep Jobify single-user, local-only, and bound to `127.0.0.1` until authentication is deliberately designed.
- Scheduling and notifications exist only through the Phase 5.4 durable SQLite queue. Do not imply that LinkedIn, email, browser push, matching/scoring, or cross-source merging exists. Source lifecycle remains limited to verified exact-scope scrape reconciliation.
- Reviewed autofill uses only an explicitly approved SQLite application-profile revision and immutable managed PDF/DOCX versions. `user_profile.yaml` remains AI/preferences context and is never an autofill authority.
- Preserve the reviewed-autofill boundary: preview before mutation, exact Greenhouse/Lever adapters, unresolved ambiguity, explicit sensitive-answer reconfirmation, stale-form fencing, and a user-controlled final Submit click. Never add generic page scripts, autonomous application, CAPTCHA/login handling, invented answers, or silent workflow updates.
- Keep the extension bridge disabled by default, exact-origin paired and revocable. Never persist or log raw employer forms, credentials, cookies, document bodies, fill values, pairing codes/tokens, or sensitive answer values in operational audit records.
- Preserve private registries, databases, logs, profiles, and backups. Delete a backup only
  when the user explicitly authorizes the exact resolved artifact.
- Run `make check` and `make test` for code changes. Every UI behavior change must also
  pass a browser-level test against real Uvicorn; visually inspect layout when presentation changes.
  Use `make smoke-test` only when live read-only network checks are intended.
- Maintain the documentation contract: `README.md` for user entrypoints,
  `docs/JOBIFY_GUIDE.md` for canonical behavior/architecture, `docs/STATUS.md` for
  current capability and next work, and `docs/DECISIONS.md` for durable rationale.
  Update examples, tests, migrations, and diagrams with every relevant behavioral change.
