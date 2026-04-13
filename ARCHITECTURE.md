# ARCHITECTURE.md

## Current Phase: 2 (ATS Classification — COMPLETE)
## Last Updated: 2026-04-12 (end of session 3)

---

## System Overview

Phases 1-2 complete and running. The project has:
- SQLite database with 6 tables, now populated with 77 watchlist companies and ATS classifications
- Config system loading from .env (secrets) and user_profile.yaml (preferences)
- AI client stubs with three-tier model support (quality/fast/none) — no real AI calls yet
- **Company sync tool**: library-first design, manages company watchlist via companies.txt or CLI
- **ATS classifier**: 3-layer detection (ATS API probes → career page discovery → manual URL override)
  - 68/77 companies classified (88%): 27 Greenhouse, 5 Lever, 2 Workday, 34 custom, 9 unknown
- Rotating file + console logging
- FastAPI dashboard stub (returns JSON at `/`)
- Scheduler stub (prints "not implemented" and exits)
- Makefile for process management + company sync + ATS classification
- 78 passing tests across all modules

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

### Planned (not yet built)

```
scrapers/base_scraper.py      ← Phase 3: abstract class
scrapers/greenhouse.py         ← Phase 3: Greenhouse ATS scraper (27 companies ready)
scrapers/lever.py              ← Phase 3: Lever ATS scraper (5 companies ready)
scrapers/linkedin_public.py    ← Phase 6: public LinkedIn job search
scrapers/workday.py            ← Phase 7: Workday ATS scraper (2 companies ready)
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

- `jobify.db` created in project root during verification — should be gitignored or deleted
- No .gitignore file yet — should add one with: .env, *.db, venv/, logs/, .pids/, __pycache__/
- Dashboard is a stub (returns JSON, no HTML templates yet — Phase 5)
- Scheduler is a stub (prints message, exits — real logic in Phase 6)
- AI client is stubs only (no provider dispatch — Phase 4)
- user_profile.yaml is an empty template — user needs to fill it in
- 9 companies still unclassified (Alphagrep, AutoDesk, Citadel, Confluent, Flipkart, Gojek, Graviton, Millenium, Nirvana) — user can resolve with `--company "X" --url "..."`
- Netflix career page URL stored as redirect/NotFound — needs manual override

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

---

## Next Session: Start Here

### Status when session ended
- Phase 1 (Skeleton + Foundation) — **COMPLETE**
- Phase 2 (ATS Classification) — **COMPLETE**
- 78 tests pass (`python -m pytest tests/ -v`)
- 77 companies synced, 68 classified (27 Greenhouse, 5 Lever, 2 Workday, 34 custom, 9 unknown)
- 9 unknowns flagged for manual classification via `--company "X" --url "..."`

### What to do next session (in this order)
1. **Read CLAUDE.md and ARCHITECTURE.md** (always do this first)
2. **Get user review** of Phase 2 — user should check classification results
3. **Optionally resolve remaining unknowns** with manual URLs
4. **If approved, begin Phase 3** — Career Page Scrapers (Greenhouse + Lever first):
   - Build scrapers/base_scraper.py (abstract class)
   - Build scrapers/greenhouse.py (27 companies have Greenhouse slugs ready)
   - Build scrapers/lever.py (5 companies have Lever slugs ready)
   - Store jobs in SQLite, deduplicate by source_job_id
   - Cross-source dedup: fuzzy match on company + normalized title + location
5. **User still needs to provide** (not blocking Phase 3, needed for Phase 4):
   - Filled user_profile.yaml
   - Master resume in DOCX format
   - API key decision