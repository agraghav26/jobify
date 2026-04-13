# CLAUDE.md — Job Search Automation Agent
# Read this file at the start of EVERY session before doing anything else.
# Last updated: 2026-04-13 (Phases 1-5 complete, 177 tests, ready for Phase 6)

---

## What This Project Is

A personal job search automation agent built for single-user local use first,
with architecture that can scale to cloud + multi-user later.
Full project vision is in PROJECT.md — read that too if starting fresh.

Key value proposition: catch jobs the user misses — company career page
postings that are never checked, and LinkedIn jobs that arrive hours late
via native notifications.

---

## Rule #1 — Always Working Software

At every step, what exists must run.
Never build two modules at the same time.
Never leave the codebase in a broken state between sessions.
If a session ends mid-feature, note exactly what is incomplete in ARCHITECTURE.md.

---

## Rule #2 — One Feature at a Time

Complete and test one feature fully before starting the next.
"Complete" means: it runs, it handles errors gracefully, and it has at least one test.
Do not scaffold multiple modules and fill them in later.

---

## Rule #3 — UI-Completeness

Every feature must be accessible through the dashboard UI, not just CLI.
Features are built CLI-first for speed, then wired into the dashboard in Phase 5+.
If a new feature is added in any phase after Phase 5, it must include a dashboard route.
The CLI remains available as a power-user interface and for scripting/automation.

---

## Build Phase Order (Revised 2026-04-12)

Follow this exact sequence. Do not skip ahead. Do not reorder.
Optimized for delivering value fastest during active job search.

### Phase 1 — Skeleton + Foundation (**DONE**)
- Project folder structure
- SQLite schema (jobs, companies, referral_candidates, applications, notifications, ai_call_log, scrape_log)
  - Include analytics columns from day one (response_rates, resume_version_used, etc.)
  - companies table includes: ats_platform, ats_slug, career_page_url, last_verified
- Config system: .env for secrets, user_profile.yaml for preferences
- ai_client.py stub with three-tier model support (see AI Integration section)
- Basic logging setup
- Makefile for process management

### Phase 2 — ATS Classification Utility (**DONE**)
- Build a utility script that takes a company list and detects which ATS each uses
- Check known public endpoints: Greenhouse, Lever, Workday, Ashby APIs
- Fetch career pages and scan for ATS HTML signatures
- Output: company -> ATS mapping stored in the companies DB table
- Flag unknowns for manual classification
- Run this once before building scrapers

### Phase 3 — Career Page Scrapers (Greenhouse + Lever first) (**DONE**)
- Build one scraper per ATS platform, NOT per company
- Greenhouse scraper: boards.greenhouse.io/{slug}/jobs (public JSON API)
- Lever scraper: jobs.lever.co/{slug} (public HTML, predictable structure)
- Store in SQLite, deduplicate by job_id where available
- Cross-source dedup: fuzzy match on company + normalized title + location
- Verify via CLI or direct DB query — no UI yet

### Phase 4 — Resume Tailoring (AI + CLI) (**DONE**)
- Build and fully test ai_client.py (three-tier model support)
- tailor_resume(): takes master resume (DOCX) + job description -> markdown output
- CLI interface: feed job description, get tailored resume back
- User pastes output into their resume template manually
- Usable immediately from CLI while dashboard is being built
- If no API key configured: feature shows clear "not configured" message

### Phase 5 — Dashboard (wired to live data from day one) (**DONE**)
- FastAPI backend with two layers:
  - JSON API routes (clean, separate — future React migration target)
  - Jinja2 templates consuming those same API routes
- Tailwind CSS, mobile-first responsive design
- Kanban board: New -> Applied -> Interview -> Offer -> Rejected
- Job list view with filters (source, company, status, date range)
- Company watchlist management (add/remove, view/edit ATS mappings, trigger re-classify)
- Per-job: "Generate tailored resume" button (calls ai_client.py)
- Manual "Scrape now" button (trigger one-off scrape from UI)
- Scheduler status panel (read-only): last scrape time, next run, per-company status
- Status updates persist to DB via HTMX button clicks on job detail page
- Runs as its own process (separate from scraper/scheduler)
- **UI-completeness rule**: every CLI feature must have a UI equivalent in the dashboard.
  If a feature is built CLI-first in an earlier phase, the dashboard route is added in Phase 5.

### Phase 6 — Scheduler + LinkedIn Public Job Search Scraper
- **Scheduler (real implementation)**: replaces the stub in scrapers/scheduler.py
  - Python-based scheduler (APScheduler or simple loop)
  - Runs Greenhouse + Lever scrapers on interval during active hours
  - Configurable via user_profile.yaml:
    ```yaml
    scheduler:
      active_hours: { start: "09:00", end: "21:00" }
      timezone: "Asia/Kolkata"
      scrape_interval_minutes: 60
    ```
  - Dashboard shows scheduler status (read-only initially)
  - Retry on transient errors, skip on persistent failures
- **LinkedIn public job search scraper**:
  - Scrape linkedin.com/jobs/search (public, no auth required)
  - Poll every 30-60 min during active hours (9am-9pm IST)
  - This is the "speed layer" — catches LinkedIn jobs faster than email alerts
  - Merge with existing job feed, cross-source dedup
  - No authenticated LinkedIn session needed for this
- **Dashboard scheduler controls** (added to Phase 5 dashboard):
  - Start/stop scheduler from UI
  - Edit scrape interval and active hours from UI
  - Per-company "pause scraping" toggle
  - These controls persist to user_profile.yaml or DB

### Phase 7 — Workday + Other ATS Scrapers
- Workday scraper (covers enterprise companies)
- Ashby scraper if enough companies use it
- Expand career page coverage based on ATS classification results

### Phase 8 — Email Alert Parsing (safety net layer)
- Gmail API / IMAP integration
- Parse LinkedIn job alert emails (from jobs-noreply@linkedin.com)
- Parse Naukri job alert emails
- This is the safety net — catches anything the scrapers miss
- Diff against DB, only surface truly new jobs

### Phase 9 — Referral Finder + LinkedIn Authenticated Session
- For each job, find 2nd-degree connections / employees at that company
- This is the ONLY phase that uses an authenticated LinkedIn session
- Show ranked candidates in dashboard with suggested personalized message
- Hybrid flow only: agent prepares, user clicks Send — never auto-send
- AI generates personalized referral messages (fast tier)

### Phase 10 — Telegram Notifications
- Telegram bot integration
- Consolidated alerts: job details + referral candidates + direct link
- Smart polling trigger: only notify on genuinely new jobs
- Active hours only (9am-9pm IST), no night alerts

### Phase 11 — Recruiter Connection Requests
- Dashboard section: recommended recruiters at target companies
- Shows: recruiter name, company, relevance, suggested personalized note
- Hybrid flow: user approves, agent sends — never auto-send

### Phase 12 — Naukri Direct Scraper
- Add Naukri.com job scraping
- Merge with existing feed, cross-source dedup
- Lower priority since Naukri email alerts partially cover this

### Phase 13 — InstaHyre Scraper
- Add InstaHyre job scraping
- Merge with existing feed, cross-source dedup

### Phase 14 — HR & Interview Prep (build last)
- Per job: "Why do you want to join [Company]?" using live company research
- HR questions + suggested answers based on JD + resume
- Technical/behavioral interview questions
- Only start this after Phases 1–13 are stable and tested

---

## AI Integration Rules

### ai_client.py is the ONLY place AI calls happen
Every module that needs AI calls this file. No module calls an AI API directly.
This file is the abstraction layer — swapping providers means changing this file only.

### Three-tier model design
Each AI function is assigned a tier. Tier assignment is per-function, not per-module,
so individual functions can be promoted/demoted by changing config, not code.

**Quality tier** — strong model for tasks where output quality directly represents the user:
- `tailor_resume()` — resume tailoring

**Fast tier** — cheap/fast model for high-volume or lower-stakes tasks:
- `score_job_relevance()` — job scoring (handles role synonyms natively via prompt)
- `generate_referral_message()` — can be promoted to quality tier if output isn't good enough
- `generate_recruiter_note()`
- `answer_why_join()`
- `generate_hr_prep()`

**None tier** — no AI configured:
- All non-AI features work fully (scraping, tracking, notifications, dashboard)
- AI features show clear "API key not configured" message in UI
- No silent failures, no crashes

### Interface contract (implement from Phase 1 as stubs)
```python
def tailor_resume(master_resume: str, job_description: str) -> str: ...
def generate_referral_message(candidate: dict, job: dict, user_profile: dict) -> str: ...
def generate_recruiter_note(recruiter: dict, job: dict, user_profile: dict) -> str: ...
def answer_why_join(company: str, job_description: str, user_profile: dict) -> str: ...
def generate_hr_prep(job_description: str, user_profile: dict) -> list[dict]: ...
def score_job_relevance(job: dict, user_profile: dict) -> float: ...
```

### Provider config (in .env)
```
AI_PROVIDER=anthropic        # or: openai, ollama, gemini
AI_MODEL_QUALITY=claude-sonnet-4-20250514       # quality tier
AI_MODEL_FAST=claude-haiku-4-5-20251001         # fast tier
AI_API_KEY=                  # leave empty = AI features disabled gracefully
OLLAMA_BASE_URL=http://localhost:11434           # only needed for ollama
```

### AI is completely optional — this is mandatory
If AI_API_KEY is missing or AI_PROVIDER is not set:
- All non-AI features must still work (scraping, tracking, notifications)
- AI features show a clear "API key not configured" message in the UI and CLI
- No silent failures, no crashes
- This is a hard requirement, not a nice-to-have

### GitHub Copilot / GitHub Models — ruled out
GitHub Models rate limits (50-100 requests/day, 8K token cap) are too low for this use case.
Company GitHub org credentials should not be used for personal projects.
Recommended: personal Anthropic API key when ready. Cost estimate: $0.30-1.50/day active use.

### Multi-user / BYOK readiness
Design ai_client.py so it can accept an optional api_key parameter.
Currently it reads from .env (single user).
When multi-user is added, each user passes their own key — no code rewrite needed.
Each user can configure their own tier-to-model mapping.

### Token/cost awareness
Log every AI call: which function, tier used, model used, approximate token count.
This makes cost visible before moving to cloud.

### Role synonym handling
Job relevance scoring uses AI, NOT keyword matching. The AI model natively understands
that "SDE", "MTS", "Software Developer", "Backend Engineer" are equivalent roles.
The user_profile.yaml includes target role titles; the scoring prompt instructs the
model to interpret synonyms broadly. No manual synonym table needed.

---

## Notification Strategy (Agreed 2026-04-12)

Hybrid approach with two layers:

### Speed layer — active scrapers (primary)
- Career page scrapers (ATS-based): poll every 30-60 min during active hours (9am-9pm IST)
- LinkedIn public job search scraper: poll every 30-60 min during active hours
- Diff against last known DB state, alert only on new entries
- Sleep at night — no polling outside active hours

### Safety net layer — email alert parsing (secondary)
- Parse LinkedIn job alert emails (from jobs-noreply@linkedin.com) via Gmail API / IMAP
- Parse Naukri job alert emails
- Catches anything the active scrapers miss
- LinkedIn alerts are daily digests (NOT real-time) — this is a backup, not the speed layer

### Deduplication
- Always diff against last known state
- Never send duplicate alerts for the same job
- Cross-source dedup: job_id where available, fuzzy match (company + normalized title + location) otherwise

### LinkedIn alert setup
Done manually by user (one-time task, ~70-80 alerts):
- One alert per watchlist company (not one broad alert)
- Frequency: Daily (LinkedIn's most frequent option)
- No experience level filter (LinkedIn misclassifies often, let AI scoring handle this)
- Gmail filter: label all emails from jobs-noreply@linkedin.com, skip inbox

---

## LinkedIn Strategy (Agreed 2026-04-12)

### Job discovery — NO authenticated session needed
- **Speed layer**: Scrape linkedin.com/jobs/search (public, no login required)
  - Poll every 30-60 min during active hours
  - Minimal bot-detection risk since no auth cookies are sent
- **Safety net**: Parse LinkedIn job alert emails via Gmail API / IMAP
  - Daily digests, catches anything the public scraper misses
- **Easy Apply pre-fill**: DROPPED — too much risk for marginal time savings
  - Instead: tool opens application link, tailored resume on clipboard, user fills 3 fields

### Authenticated session — ONLY for referral and outreach (Phase 9+)
Reserved exclusively for:
- Viewing referral candidates (2nd-degree connections, employees at target company)
- Sending user-approved connection requests and messages

LinkedIn actively detects automation. These rules are non-negotiable for authenticated sessions:
- Randomize delays between actions (never fixed intervals)
- Mimic human behavior: scroll, pause, vary click timing
- Use undetected-chromedriver or Playwright with stealth plugins
- Set daily limits: max 20 connection requests/day, max 10 messages/day
- If rate-limited or CAPTCHA appears: stop immediately, log it, notify user via Telegram
- Never auto-send anything on LinkedIn — hybrid approval flow only, always
- Reference: https://github.com/GodsScion/Auto_job_applier_linkedIn for anti-detection patterns

### Auto-setup of LinkedIn alerts: NOT automated
User sets up alerts manually (one-time, ~60-90 min).
The tool can generate the correct search URLs per watchlist company to speed this up.

---

## Reference Repos (consult these, don't copy blindly)

- LinkedIn scraping + anti-detection: https://github.com/GodsScion/Auto_job_applier_linkedIn
- Playwright + AI job bot with Telegram + dashboard: search GitHub topics/job-application-bot
- Naukri automation patterns: search GitHub topics/naukri-automation

When stuck on a specific scraping problem, ask: "How did open source tools solve this?"
then adapt for our architecture.

---

## Tech Stack (Agreed 2026-04-12)

### Backend
- **Language**: Python
- **Web framework**: FastAPI
- **Templating**: Jinja2 (server-rendered HTML)
- **Database**: SQLite locally (design for future migration to hosted DB)
- **Config**: .env for secrets, user_profile.yaml for preferences

### Frontend
- **CSS**: Tailwind CSS, mobile-first responsive design
- **Architecture**: Server-rendered HTML consuming JSON API routes
- **API layer**: Clean JSON API routes kept separate from templates
  - Future React migration swaps the template layer only, API stays untouched
- **Responsive**: Must work well on desktop, laptop, and mobile screens — not an afterthought

### Process Architecture
- **Two separate processes**, decoupled:
  - Scraper/scheduler process: runs scrapers on schedule, updates DB
  - Web server process: serves dashboard, handles API requests
  - If one crashes, the other keeps running
- **Process management**: Makefile
  - `make dashboard` — start web server
  - `make scraper` — start scheduler/scraper
  - `make run` — start both (background processes with PID tracking)
  - `make stop` — kill both cleanly

### Browser Automation (for LinkedIn authenticated session only)
- Playwright with stealth plugins (preferred) or undetected-chromedriver
- Only used in Phase 9+ for referral lookups and approved outreach
- NOT used for job scraping (public endpoints + email parsing instead)

### Testing
- **Automated tests**: run against saved HTML fixtures (fast, stable)
- **Smoke tests**: separate manual command that hits live sites to verify scrapers still work
- Fixtures can go stale silently — smoke tests catch this

---

## Career Page / ATS Strategy (Agreed 2026-04-12)

### Approach: one scraper per ATS platform, not per company
Target companies use a small number of ATS platforms. Build scrapers for the platforms,
not individual companies.

### Known ATS platforms and their endpoints
| ATS | Endpoint pattern | Format |
|-----|-----------------|--------|
| Greenhouse | boards.greenhouse.io/{slug}/jobs | Public JSON API |
| Lever | jobs.lever.co/{slug} | Public HTML, predictable structure |
| Workday | {company}.wd{1-5}.myworkdayjobs.com | Discoverable API patterns |
| Ashby | jobs.ashbyhq.com/{slug} | Public JSON API |

### ATS mapping stored in DB, not code
The companies table stores: ats_platform, ats_slug, career_page_url, last_verified.
The Phase 2 classification utility populates these.
If a company rebrands or changes ATS, update the DB row — no code change needed.

### Classification utility (Phase 2)
Automated detection: try known URLs, scan career page HTML for ATS signatures.
Flag unknowns for manual classification (~10-20% of list expected).
Run once before building scrapers to determine build priority.

---

## Architecture Doc — Update Every Session

ARCHITECTURE.md must be kept current at all times.
At the end of every session, update it with:
- What was built or changed
- Key decisions made and why
- What is incomplete or known broken
- What to do next session

If ARCHITECTURE.md doesn't exist yet, create it in Session 1.

## README Doc — Update Every Phase

README.md must be updated at the end of every phase — same rule as ARCHITECTURE.md.
Both files get updated together, every session, no exceptions.

README.md reflects the user-facing state of the project:
- Current phase and status
- Setup and run instructions (kept accurate as new tools are added)
- Phase roadmap progress

Template:
```
# ARCHITECTURE.md

## Current Phase: [X]
## Last Updated: [date]

## System Overview
[brief description of what currently exists and works]

## Module Map
[list of modules, what each does, what it depends on]

## Database Schema
[current SQLite tables and key fields]

## AI Integration
[current provider, which functions are implemented]

## Known Issues / Incomplete
[anything broken or half-done]

## Decisions Log
[date] - [decision] - [reason]

## Next Session: Start Here
[exact next step]
```

---

## Folder Structure (enforce from Session 1)

```
/
├── CLAUDE.md              ← this file
├── PROJECT.md             ← full project vision
├── ARCHITECTURE.md        ← living doc, update every session
├── Makefile               ← process management (make run, make stop, etc.)
├── .env                   ← secrets, never commit
├── .env.example           ← template showing required env vars (committed)
├── user_profile.yaml      ← job preferences, target companies, criteria (never commit)
├── user_profile.example.yaml ← template for user_profile.yaml (committed)
├── companies.txt          ← company watchlist, one per line (never commit)
├── companies.example.txt  ← template for companies.txt (committed)
├── requirements.txt
│
├── core/
│   ├── __init__.py
│   ├── ai_client.py       ← ALL AI calls go here, nowhere else (three-tier model support)
│   ├── db.py              ← all database operations (7 tables, paginated queries)
│   ├── config.py          ← loads .env and user_profile.yaml
│   └── logger.py
│
├── scrapers/
│   ├── __init__.py
│   ├── base_scraper.py    ← abstract class all scrapers inherit
│   ├── greenhouse.py      ← Greenhouse ATS scraper
│   ├── lever.py           ← Lever ATS scraper
│   ├── run_scraper.py     ← CLI runner for scraping
│   ├── workday.py         ← Phase 7: Workday ATS scraper (planned)
│   ├── linkedin_public.py ← Phase 6: LinkedIn public job search (planned)
│   ├── naukri.py          ← Phase 12 (planned)
│   ├── instahyre.py       ← Phase 13 (planned)
│   └── scheduler.py       ← Phase 6: real scheduler (currently stub)
│
├── tools/
│   ├── __init__.py
│   ├── company_sync.py    ← company watchlist sync from file or CLI
│   └── ats_classifier.py  ← utility: detect which ATS each company uses
│
├── features/
│   ├── __init__.py
│   ├── resume_tailor.py   ← DOCX/TXT resume + job desc -> tailored markdown
│   ├── referral_finder.py ← Phase 9 (planned)
│   ├── recruiter_outreach.py ← Phase 11 (planned)
│   └── interview_prep.py  ← Phase 14, stub only until then
│
├── notifications/
│   ├── __init__.py
│   ├── telegram_bot.py    ← Phase 10 (planned)
│   └── email_parser.py    ← Phase 8: Gmail API / IMAP (planned)
│
├── dashboard/
│   ├── __init__.py
│   ├── app.py             ← FastAPI server (lifespan, Jinja2, static files)
│   ├── deps.py            ← shared dependencies (get_db, get_config)
│   ├── pages.py           ← Jinja2 page routes (5 pages)
│   ├── api/
│   │   ├── __init__.py    ← router aggregation
│   │   ├── jobs.py        ← job API routes (5 endpoints)
│   │   ├── companies.py   ← company API routes (7 endpoints)
│   │   └── scraper.py     ← scraper API routes (2 endpoints)
│   ├── static/
│   │   └── css/custom.css
│   └── templates/
│       ├── base.html
│       ├── index.html
│       ├── jobs.html
│       ├── job_detail.html
│       ├── companies.html
│       ├── company_detail.html
│       └── partials/
│           └── job_card.html
│
└── tests/
    ├── conftest.py        ← shared fixtures (temp DB, test client)
    ├── fixtures/          ← saved HTML/JSON for scraper tests
    ├── test_ai_client.py
    ├── test_ats_classifier.py
    ├── test_company_sync.py
    ├── test_config.py
    ├── test_dashboard.py  ← 43 tests (DB, API, pages)
    ├── test_db.py
    ├── test_resume_tailor.py
    └── test_scrapers.py
```

---

## What "Done" Means for Each Module

A module is done when:
1. It runs without errors on real data
2. It handles the main failure cases gracefully (network error, auth failure, no results)
3. It has at least one test in /tests/
4. ARCHITECTURE.md is updated to reflect it

A module is NOT done just because it's written.

---

## Questions to Ask Before Starting Any New Module

1. Does this module need to call AI? If yes, does ai_client.py have that function yet?
2. Does this module write to the DB? If yes, is the schema already correct for it?
3. Does this module have a UI component? If yes, is the dashboard route planned?
4. What happens if this module fails silently — does the rest of the system still work?

---

## Things to Never Do

- Never auto-submit a job application without explicit user confirmation
- Never auto-send a LinkedIn message or connection request without user approval
- Never make AI calls from anywhere except ai_client.py
- Never hardcode API keys — always use .env
- Never start Phase N+1 if Phase N has known broken tests or incomplete features
- Never build the HR prep module before everything else is stable (it's Phase 14 for a reason)
- Never use an authenticated LinkedIn session for job discovery scraping (use public endpoints)
- Never pre-fill application forms on any portal (Easy Apply dropped — too risky for marginal value)
- Never hardcode ATS mappings in code — always store in DB
- Never build a static/hardcoded dashboard phase — wire to real data from day one
- Never use company GitHub Copilot/org credentials for this personal project