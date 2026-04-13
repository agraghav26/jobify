# ARCHITECTURE.md

## Current Phase: 3 (Career Page Scrapers — COMPLETE)
## Last Updated: 2026-04-13 (end of session 4)

---

## System Overview

Phases 1-3 complete and running. The project has:
- SQLite database with 6 tables, populated with 77 watchlist companies (all classified) and ~4,200+ jobs
- Config system loading from .env (secrets) and user_profile.yaml (preferences)
- AI client stubs with three-tier model support (quality/fast/none) — no real AI calls yet
- **Company sync tool**: library-first design, manages company watchlist via companies.txt or CLI
- **ATS classifier**: 3-layer detection (ATS API probes → career page discovery → manual URL override)
  - 77/77 companies classified (100%): 27 Greenhouse, 3 Lever, 5 Workday, 40 custom, 2 other
- **Career page scrapers**: Greenhouse + Lever scrapers with dedup pipeline
  - 28 Greenhouse companies scrapable (27 original + Alphagrep + Graviton, minus Quadeye with 0 postings)
  - 3 Lever companies scrapable (Directi/Atlassian reclassified away from Lever)
  - Cross-source dedup via source_job_id (exact) + company+title+location (fuzzy)
- Rotating file + console logging
- FastAPI dashboard stub (returns JSON at `/`)
- Scheduler stub (prints "not implemented" and exits)
- Makefile for process management + company sync + ATS classification + scraping
- Git repository initialized with .gitignore
- 98 passing tests across all modules

---

## Module Map

### Built (Phase 1)

```
core/logger.py       ← foundation, no dependencies
core/config.py       ← depends on logger; loads .env + user_profile.yaml
core/db.py           ← depends on config, logger; SQLite with 6 tables + get_company_by_name()
core/ai_client.py    ← depends on config, logger; stubs only (Phase 4 implements)
dashboard/app.py     ← stub FastAPI app
scrapers/scheduler.py ← stub, prints "not implemented"
```

### Built (Phase 2)

```
tools/company_sync.py     ← library-first company management: sync from file, add/remove single
                             SyncResult dataclass, COMPANY_ALIASES (GS→Goldman Sachs)
                             Dashboard-callable: sync_companies(), add_single_company(), remove_single_company()
tools/ats_classifier.py   ← 3-layer ATS detection: API probes → career page scan → manual URL
                             ClassificationResult dataclass, async httpx w/ semaphore(10)
                             SLUG_HINTS (~30 entries), ATS_HTML_SIGNATURES (~10 patterns)
                             Dashboard-callable: classify_company(), classify_all(), get_classification_report()
```

### Built (Phase 3)

```
scrapers/base_scraper.py   ← abstract scraper base: fetch → parse → dedup → insert pipeline
                              JobData + ScrapeResult dataclasses, BaseScraper ABC
                              Handles HTTP errors, parse errors per-job, dedup via find_duplicate_job()
scrapers/greenhouse.py     ← Greenhouse boards API scraper (28 companies, incl. Alphagrep + Graviton)
                              API: boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true
                              Returns all jobs in single JSON response, no pagination needed
scrapers/lever.py          ← Lever postings API scraper (3 companies after Directi/Atlassian reclassified)
                              API: api.lever.co/v0/postings/{slug}
                              Bare JSON array, epoch ms timestamps converted to ISO 8601
scrapers/run_scraper.py    ← CLI runner: scrape by platform, company, or all
                              --platform greenhouse|lever, --company "Name"
                              asyncio.Semaphore(5) concurrency, formatted report output
```

### Planned (not yet built)

```
scrapers/linkedin_public.py    ← Phase 6: public LinkedIn job search
scrapers/workday.py            ← Phase 7: Workday ATS scraper (5 companies: Uber, Microsoft, AutoDesk, Citadel, Confluent)
features/resume_tailor.py      ← Phase 4: CLI resume tailoring
notifications/email_parser.py  ← Phase 8: Gmail/IMAP job alert parsing
notifications/telegram_bot.py  ← Phase 10: Telegram notifications
features/referral_finder.py    ← Phase 9: LinkedIn auth session
features/recruiter_outreach.py ← Phase 11: recruiter connections
features/interview_prep.py     ← Phase 14: HR/interview prep
dashboard/api/                 ← Phase 5: JSON API routes
dashboard/templates/           ← Phase 5: Jinja2 templates
```

---

## Database Schema

Created and tested. 6 tables in SQLite (WAL journal mode, foreign keys enabled):

### jobs
- id (PK AUTOINCREMENT), source, source_job_id, title, company_id (FK → companies),
  description, location, salary_range, job_url, status (default 'new'),
  posted_date, discovered_date, applied_date, resume_version_used,
  response_received (default 0), response_date, relevance_score,
  created_at, updated_at

### companies
- id (PK AUTOINCREMENT), name (UNIQUE, NOT NULL), ats_platform, ats_slug,
  career_page_url, last_verified, is_watchlist (default 0), industry, notes,
  created_at, updated_at

### referral_candidates
- id (PK AUTOINCREMENT), job_id (FK → jobs), name, linkedin_url,
  connection_degree, company, role, message_draft, message_sent (default 0),
  sent_date, response_received (default 0), created_at, updated_at

### applications
- id (PK AUTOINCREMENT), job_id (FK → jobs, UNIQUE), status, applied_via,
  resume_version, cover_letter_version, applied_date, response_date,
  response_type, notes, created_at, updated_at

### notifications
- id (PK AUTOINCREMENT), job_id (FK → jobs), channel, sent_at, content_hash,
  created_at

### ai_call_log
- id (PK AUTOINCREMENT), function_name, tier, model, input_tokens_approx,
  output_tokens_approx, duration_ms, created_at

---

## AI Integration

Stubs implemented in core/ai_client.py. No real AI calls yet (Phase 4).
- AINotConfiguredError raised when AI_PROVIDER or AI_API_KEY missing
- NotImplementedError raised when configured but provider dispatch not built
- 6 stub functions: tailor_resume (quality tier), score_job_relevance,
  generate_referral_message, generate_recruiter_note, answer_why_join,
  generate_hr_prep (all fast tier)
- All calls route through _call() which checks config first

---

## Known Issues / Incomplete

- Dashboard is a stub (returns JSON, no HTML templates yet — Phase 5)
- Scheduler is a stub (prints message, exits — real logic in Phase 6)
- AI client is stubs only (no provider dispatch — Phase 4)
- user_profile.yaml is an empty template — user needs to fill it in
- Netflix career page URL stored as redirect/NotFound — needs manual override
- Quadeye Greenhouse board exists but has 0 public postings (small firm, likely campus/direct hiring only) — kept as greenhouse, no fix needed
- `source_job_id` column has no UNIQUE constraint — safe for single-user CLI, add in Phase 6 for scheduler concurrency
- Some cross-source fuzzy dedup matches detected (~534 across first full scrape) — tuning may be needed later

---

## Decisions Log

2026-04-12 — LinkedIn job discovery via public search scraping (speed) + email alerts (safety net), NOT authenticated scraping — reduces ban risk to near-zero for job discovery
2026-04-12 — LinkedIn authenticated session reserved ONLY for referral finding and approved outreach (Phase 9+)
2026-04-12 — Easy Apply pre-fill dropped entirely — marginal time savings not worth the automation risk
2026-04-12 — Career page scrapers built per ATS platform (Greenhouse, Lever, Workday, Ashby), not per company — 4-5 scrapers cover 80%+ of watchlist
2026-04-12 — ATS company mapping stored in DB (companies table), not hardcoded — survives rebrands/acquisitions
2026-04-12 — Three-tier AI model design: quality (resume tailoring), fast (scoring, messages), none (disabled gracefully)
2026-04-12 — AI is completely optional — no API key = non-AI features still work, AI features show clear "not configured" message
2026-04-12 — GitHub Copilot/Models ruled out — rate limits too low, company credentials inappropriate for personal project
2026-04-12 — Role synonym handling via AI scoring prompts, not keyword matching or manual synonym tables
2026-04-12 — Dashboard: FastAPI + Jinja2 + Tailwind, mobile-first responsive, clean JSON API separate from templates for future React migration
2026-04-12 — Two-process architecture: scraper/scheduler + web server, managed via Makefile
2026-04-12 — Testing: fixtures for automated tests, separate smoke test command for live site verification
2026-04-12 — Analytics columns included in DB schema from day one (response rates, resume versions, outreach results) even though no analytics UI yet
2026-04-12 — Resume output: AI produces markdown/plain text, user pastes into DOCX template manually. Formatted output can evolve later
2026-04-12 — Phase order optimized for active job search: career page scrapers and resume tailoring before dashboard, delivering CLI value on day one
2026-04-12 — Phase 1 complete: 39 tests passing, all verification commands succeeded
2026-04-12 — test env leak fix: load_dotenv(override=True) + conftest.py autouse fixture to clean env vars between tests
2026-04-12 — sqlite_sequence table filtered from table count assertions (appears with AUTOINCREMENT)
2026-04-12 — Company sync tool: library-first design so dashboard (Phase 5) can call same functions. Soft-delete (is_watchlist=False) preserves associated data
2026-04-12 — ATS classifier: 3-layer approach (known ATS probes → career page discovery → manual URL override). Covers 88% of companies automatically
2026-04-12 — SLUG_HINTS dict for non-obvious ATS slugs (Meta→facebook, HRT→hudsonrivertrading, DoorDash→doordashusa, Glean→gleanwork, Harness→harnessinc, etc.)
2026-04-12 — Greenhouse embed URL regex: check ?for=slug parameter before path-based extraction to handle iframe embed URLs correctly
2026-04-12 — Phase 2 complete: 78 tests passing (19 ats_classifier + 17 company_sync + 3 new db + 39 Phase 1), 77 companies synced, 68 classified
2026-04-13 — Git repository initialized with .gitignore (was overdue from Phase 1-2)
2026-04-13 — Scraper base class uses ABC with fetch_jobs() + parse_job() abstract methods; shared pipeline handles dedup, insertion, error reporting
2026-04-13 — JobData intermediate dataclass decouples API parsing from DB insertion — enables cross-platform normalization
2026-04-13 — Greenhouse scraper uses ?content=true flag for full HTML descriptions in single API call
2026-04-13 — Lever scraper stores descriptionPlain (not HTML) — better for future AI scoring
2026-04-13 — No retry logic in scrapers — scrapers report errors, scheduler (Phase 6) will own retry strategy
2026-04-13 — Cross-phase rule: all external data parsers must handle missing/null fields gracefully (.get(), None defaults, never crash)
2026-04-13 — Cross-phase rule: every AI integration must be proposed in phase plan and approved before implementation
2026-04-13 — Salary range enrichment via AI flagged for Phase 4 approval (not built in Phase 3)
2026-04-13 — Phase 3 complete: 98 tests passing (20 scraper + 78 Phase 1-2), ~4,200 jobs scraped from 31 companies
2026-04-13 — Directi reclassified: Lever→custom. Directi is a holding company; hiring done through Media.net subsidiary (media.net/careers)
2026-04-13 — Atlassian reclassified: Lever→custom. Migrated from Lever to Avature ATS (JS-rendered career page)
2026-04-13 — Optiver reclassified: Greenhouse→other. Migrated from Greenhouse to SmartRecruiters
2026-04-13 — All 9 unknown companies classified: Alphagrep+Graviton (Greenhouse), AutoDesk+Citadel+Confluent (Workday), Flipkart+Gojek+Nirvana (custom), Millenium (other/Eightfold AI)
2026-04-13 — Phase 3 cleanup complete: 77/77 companies classified (0 unknowns), 28 Greenhouse, 3 Lever, 5 Workday, 40 custom, 2 other

---

## Next Session: Start Here

### Status when session ended
- Phase 1 (Skeleton + Foundation) — **COMPLETE**
- Phase 2 (ATS Classification) — **COMPLETE**
- Phase 3 (Career Page Scrapers) — **COMPLETE** (including cleanup: all 77 companies classified)
- 98 tests pass (`python -m pytest tests/ -v`)
- ~4,200 jobs in DB from 31 companies (28 Greenhouse + 3 Lever)
- Git initialized, commits through Phase 3 cleanup
- ATS distribution: 28 Greenhouse, 3 Lever, 5 Workday, 40 custom, 2 other

### What to do next session (in this order)
1. **Read CLAUDE.md and ARCHITECTURE.md** (always do this first)
2. **Begin Phase 4** — Resume Tailoring (AI + CLI):
   - Implement ai_client.py with real provider dispatch (Anthropic first)
   - Build tailor_resume() — master resume (DOCX) + job description → markdown output
   - Build score_job_relevance() — AI scoring for job filtering
   - Consider: enrich_salary_range() — AI web search for missing salary data (needs user approval)
   - CLI interface for resume tailoring
   - All tests must use mocked AI responses (no API key required to run tests)
   - When API key is added later, everything should just work without code changes
3. **User still needs to provide** (needed for full Phase 4 functionality):
   - Filled user_profile.yaml
   - Master resume in DOCX format
   - AI_API_KEY + AI_PROVIDER in .env (not needed for tests — mocked)