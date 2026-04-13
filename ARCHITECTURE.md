# ARCHITECTURE.md

## Current Phase: 5 (Dashboard — COMPLETE) | Next: Phase 6
## Last Updated: 2026-04-13

---

## System Overview

Phases 1-5 complete and running. The project has:
- SQLite database with 7 tables, populated with 77 watchlist companies (all classified) and ~4,651 jobs
- Config system loading from .env (secrets) and user_profile.yaml (preferences)
- **AI client with real provider dispatch** (Anthropic, OpenAI, Ollama supported; Gemini stubbed)
  - Three-tier model support: quality (resume tailoring), fast (scoring/messages), none (disabled gracefully)
  - BYOK-ready: optional api_key param overrides .env config
  - Every AI call logged to ai_call_log table with token counts and duration
- **Resume tailoring CLI**: reads DOCX/TXT resume + job description (file or DB ID) → tailored markdown
- **Company sync tool**: library-first design, manages company watchlist via companies.txt or CLI
- **ATS classifier**: 3-layer detection (ATS API probes → career page discovery → manual URL override)
  - 77/77 companies classified (100%): 27 Greenhouse, 3 Lever, 5 Workday, 40 custom, 2 other
- **Career page scrapers**: Greenhouse + Lever scrapers with dedup pipeline
  - 28 Greenhouse companies scrapable, 3 Lever companies scrapable
  - Cross-source dedup via source_job_id (exact) + company+title+location (fuzzy)
- **Dashboard**: FastAPI + Jinja2 + Tailwind CSS + HTMX
  - JSON API routes (future React migration target) + server-rendered HTML pages
  - Dashboard home with stats cards, Kanban board, scheduler status, recent scrapes
  - Job list with filters (status, source, company, search) + server-side pagination
  - Job detail view with status updates and resume tailoring button
  - Company watchlist management (add/remove, ATS info, re-classify, scrape trigger)
  - "Scrape Now" buttons (global and per-platform)
  - Read-only scheduler status panel
  - Mobile-first responsive design
- Rotating file + console logging
- Scheduler stub (prints "not implemented" and exits)
- Makefile for process management
- Git repository initialized with .gitignore
- 177 passing tests across all modules

---

## Module Map

### Built (Phase 1)

```
core/logger.py       ← foundation, no dependencies
core/config.py       ← depends on logger; loads .env + user_profile.yaml
core/db.py           ← depends on config, logger; SQLite with 7 tables + paginated queries
core/ai_client.py    ← depends on config, logger, db; provider dispatch (Anthropic/OpenAI/Ollama)
                       AINotConfiguredError, AICallError, three-tier model support
                       BYOK-ready (optional api_key param), DB call logging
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
scrapers/greenhouse.py     ← Greenhouse boards API scraper (28 companies)
scrapers/lever.py          ← Lever postings API scraper (3 companies)
scrapers/run_scraper.py    ← CLI runner: scrape by platform, company, or all
                              asyncio.Semaphore(5) concurrency, formatted report output
```

### Built (Phase 4)

```
features/resume_tailor.py  ← library-first resume tailoring + CLI wrapper
                              read_resume() (DOCX/TXT/MD), read_job_description() (file/DB/stdin)
                              TailorResult dataclass, tailor_resume() pipeline
                              CLI: --resume, --job-id/--job-text, --output, --no-profile
```

### Built (Phase 5)

```
dashboard/app.py           ← FastAPI server with lifespan, Jinja2Templates, StaticFiles
                              Custom filters: timeago, format_number
dashboard/deps.py          ← Shared dependencies: get_db(), get_config()
dashboard/pages.py         ← Jinja2 page routes: /, /jobs, /jobs/{id}, /companies, /companies/{id}
dashboard/api/__init__.py  ← API router aggregation
dashboard/api/jobs.py      ← Job API: list, get, update status, tailor resume, stats
dashboard/api/companies.py ← Company API: list, get, add, remove, update, classify
dashboard/api/scraper.py   ← Scraper API: trigger scrape, get scrape status/history
dashboard/templates/       ← Jinja2 templates: base, index, jobs, job_detail, companies, company_detail
dashboard/templates/partials/ ← Reusable partials: job_card
dashboard/static/css/      ← Custom CSS for HTMX indicators, scrollbar styling
```

### Planned (not yet built)

```
scrapers/linkedin_public.py    ← Phase 6: public LinkedIn job search
scrapers/workday.py            ← Phase 7: Workday ATS scraper
scrapers/scheduler.py          ← Phase 6: real scheduler implementation
notifications/email_parser.py  ← Phase 8: Gmail/IMAP job alert parsing
notifications/telegram_bot.py  ← Phase 10: Telegram notifications
features/referral_finder.py    ← Phase 9: LinkedIn auth session
features/recruiter_outreach.py ← Phase 11: recruiter connections
features/interview_prep.py     ← Phase 14: HR/interview prep
```

---

## Database Schema

7 tables in SQLite (WAL journal mode, foreign keys enabled):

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

### scrape_log (new in Phase 5)
- id (PK AUTOINCREMENT), company_id (FK → companies), platform,
  jobs_found (default 0), jobs_new (default 0), errors,
  started_at, finished_at, status (default 'running')

---

## AI Integration

Real provider dispatch implemented in core/ai_client.py (Phase 4).
- **Providers**: Anthropic (full), OpenAI (full), Ollama (full via httpx), Gemini (stub)
- **Exceptions**: AINotConfiguredError (no key), AICallError (provider failure/SDK missing)
- SDK imports happen inside `_dispatch_*` methods — missing SDKs don't crash the module
- **BYOK**: `AIClient(config, api_key="override")` overrides .env key
- **DB logging**: every AI call logged to ai_call_log (function, tier, model, tokens, duration)
- **Implemented functions**: tailor_resume (quality tier, rich prompt with user profile context)
- **Stub functions** (dispatch works, prompts/parsing to be refined in their phases):
  score_job_relevance, generate_referral_message, generate_recruiter_note,
  answer_why_join, generate_hr_prep

---

## Dashboard Architecture (Phase 5)

Two-layer design: JSON API routes + Jinja2 server-rendered pages sharing the same DB functions.

### API Routes (dashboard/api/)
- `GET /api/jobs` — paginated + filtered job list
- `GET /api/jobs/{id}` — single job with company name
- `PATCH /api/jobs/{id}/status` — update job status (Kanban)
- `POST /api/jobs/{id}/tailor` — trigger resume tailoring
- `GET /api/jobs/stats` — status counts
- `GET /api/companies` — companies with job counts + last scraped
- `GET /api/companies/{id}` — single company
- `POST /api/companies` — add company to watchlist
- `DELETE /api/companies/{id}` — remove from watchlist
- `PATCH /api/companies/{id}` — update company fields
- `POST /api/companies/{id}/classify` — re-classify ATS
- `POST /api/companies/classify-all` — classification report
- `POST /api/scrape` — trigger one-off scrape
- `GET /api/scrape/status` — scrape history

### Page Routes (dashboard/pages.py)
- `GET /` — dashboard home (stats, Kanban, scheduler status, recent scrapes)
- `GET /jobs` — job list with filters + pagination
- `GET /jobs/{id}` — job detail with status update + tailor button
- `GET /companies` — company watchlist management
- `GET /companies/{id}` — company detail with jobs

### Frontend
- Tailwind CSS via CDN (no build step)
- HTMX for dynamic interactions (status updates, scrape triggers)
- Mobile-first responsive sidebar navigation

---

## Known Issues / Incomplete

- Scheduler is a stub (prints message, exits — real logic in Phase 6)
- user_profile.yaml is an empty template — user needs to fill it in
- Netflix career page URL stored as redirect/NotFound — needs manual override
- `source_job_id` column has no UNIQUE constraint — add in Phase 6 for scheduler concurrency
- Some cross-source fuzzy dedup matches detected (~534 across first full scrape) — tuning may be needed
- Salary range enrichment via AI — flagged for future approval, not yet built
- Resume tailoring in dashboard uses file path input (not upload) — file upload is future enhancement
- Tailwind dynamic color classes (bg-blue-100, bg-indigo-100, etc.) need CDN safelist or manual inclusion
- Kanban board is read-only display (no drag-and-drop) — status changes via buttons on job detail page
- Scraper is purely additive — no tracking of jobs that disappear from career pages (staleness tracking planned, see Decisions Log 2026-04-13)
- No "referral_requested" badge on Kanban cards — accepted in VALID_STATUSES but no UI badge yet

---

## Decisions Log

2026-04-12 — LinkedIn job discovery via public search scraping (speed) + email alerts (safety net), NOT authenticated scraping
2026-04-12 — LinkedIn authenticated session reserved ONLY for referral finding and approved outreach (Phase 9+)
2026-04-12 — Easy Apply pre-fill dropped entirely — marginal time savings not worth the automation risk
2026-04-12 — Career page scrapers built per ATS platform, not per company — 4-5 scrapers cover 80%+ of watchlist
2026-04-12 — ATS company mapping stored in DB, not hardcoded — survives rebrands/acquisitions
2026-04-12 — Three-tier AI model design: quality (resume tailoring), fast (scoring, messages), none (disabled gracefully)
2026-04-12 — AI is completely optional — no API key = non-AI features still work
2026-04-12 — Dashboard: FastAPI + Jinja2 + Tailwind, mobile-first responsive, clean JSON API separate from templates
2026-04-12 — Two-process architecture: scraper/scheduler + web server, managed via Makefile
2026-04-12 — Testing: fixtures for automated tests, separate smoke test command for live site verification
2026-04-12 — Phase order optimized for active job search: career page scrapers and resume tailoring before dashboard
2026-04-12 — test env leak fix: load_dotenv(override=True) + conftest.py autouse fixture to clean env vars
2026-04-12 — Company sync tool: library-first design so dashboard can call same functions
2026-04-12 — ATS classifier: 3-layer approach (known ATS probes → career page discovery → manual URL override)
2026-04-12 — SLUG_HINTS dict for non-obvious ATS slugs
2026-04-13 — Scraper base class uses ABC with shared pipeline for dedup and error reporting
2026-04-13 — Greenhouse scraper uses ?content=true for full descriptions in single API call
2026-04-13 — Lever scraper stores descriptionPlain (not HTML) for better AI scoring
2026-04-13 — Cross-phase rule: all external data parsers must handle missing/null fields defensively
2026-04-13 — Cross-phase rule: every AI integration must be proposed in phase plan and approved before implementation
2026-04-13 — Provider dispatch with _dispatch_* methods per provider, SDK imports inside methods
2026-04-13 — BYOK api_key parameter on AIClient for future multi-user support
2026-04-13 — Phase 4 complete: 134 tests, fully testable without API key
2026-04-13 — UI-completeness rule: every feature accessible via dashboard, not just CLI
2026-04-13 — Scheduler design: Phase 6 builds real scheduler, Phase 5 gets read-only status panel
2026-04-13 — Dashboard: Starlette 1.0 TemplateResponse API (request, name, context) — not the deprecated form
2026-04-13 — Dashboard: HTMX for Kanban status updates and scrape triggers, no custom JS framework
2026-04-13 — Dashboard: scrape_log table added for scrape history tracking
2026-04-13 — Dashboard: server-side pagination (50/page) for 4,651+ jobs — no client-side loading
2026-04-13 — Phase 5 complete: 177 tests passing, dashboard wired to live data
2026-04-13 — Staleness tracking for disappeared jobs: proposed approach is last_seen_on_source timestamp + 7-day threshold, auto-close only "new" status jobs, never touch user-managed statuses — approved for implementation in Phase 6
2026-04-13 — GitHub push prep: .gitignore updated, example files created (user_profile.example.yaml, companies.example.txt, .env.example)

---

## Next Session: Start Phase 6

### Status when session ended
- Phase 1 (Skeleton + Foundation) — **COMPLETE**
- Phase 2 (ATS Classification) — **COMPLETE** (77/77 companies classified)
- Phase 3 (Career Page Scrapers) — **COMPLETE** (Greenhouse + Lever)
- Phase 4 (Resume Tailoring) — **COMPLETE** (provider dispatch + CLI, fully tested with mocks)
- Phase 5 (Dashboard) — **COMPLETE** (14 API endpoints, 5 pages, 43 dashboard tests)
- 177 tests pass (`python -m pytest tests/ -v`)
- ~4,651 jobs in DB from 31 companies (28 Greenhouse + 3 Lever)
- Dashboard running at http://localhost:8000 via `make dashboard`

### What to do next session (in this order)
1. **Read CLAUDE.md and ARCHITECTURE.md** (always do this first)
2. **Enter plan mode** and design Phase 6 plan before building anything
3. **Phase 6** — Scheduler + LinkedIn Public Job Search Scraper:
   - Real scheduler implementation (APScheduler or simple loop)
   - Configurable via user_profile.yaml (active hours, interval, timezone)
   - LinkedIn public job search scraper
   - Dashboard scheduler controls (start/stop, interval editing)
   - Job staleness tracking (last_seen_on_source + auto-close after 7 days for "new" jobs)
4. **User still needs to provide** (for resume tailoring to work with real AI):
   - Filled user_profile.yaml
   - Master resume in DOCX format
   - AI_API_KEY + AI_PROVIDER in .env
