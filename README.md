# Jobify

Personal job search automation agent that catches jobs you miss from company career pages and LinkedIn.

## Current Status

**Phase 5** — Dashboard (complete)

Phases 1-5 complete. AI client with provider dispatch (Anthropic, OpenAI, Ollama), resume tailoring CLI, dashboard with Kanban board + job/company management + scrape triggers, 77 companies classified, ~4,651 jobs scraped.
177 tests passing.

## Prerequisites

- Python 3.10+
- git

## Setup

```bash
# 1. Clone the repo
git clone <repo-url>
cd jobify

# 2. Set up the virtual environment
make setup

# 3. Configure secrets
cp .env.example .env
# Edit .env — fill in API keys (optional, AI features disabled gracefully without them)

# 4. Fill in your job search preferences
cp user_profile.example.yaml user_profile.yaml
# Edit user_profile.yaml — target roles, location, salary, dealbreakers

# 5. Add your target companies (one per line)
cp companies.example.txt companies.txt
# Edit companies.txt — add your target companies

# 6. Load companies into the database
make sync-companies

# 7. Detect which ATS each company uses
make classify-ats
```

## Usage

```bash
# Run tests
make test

# Start the dashboard (port 8000)
make dashboard

# Start the scraper/scheduler
make scraper

# Start both dashboard and scraper
make run

# Stop all background processes
make stop

# Run one-off scrape of all companies
make scrape

# Tailor a resume for a job
make tailor-resume ARGS="--resume resume.docx --job-id 42"
```

### Scraping Jobs

```bash
# Scrape all Greenhouse + Lever companies
make scrape

# Scrape only one platform
python -m scrapers.run_scraper --platform greenhouse

# Scrape a single company
python -m scrapers.run_scraper --company "Anthropic"
```

### Company Management

```bash
# Sync companies.txt with the database
make sync-companies

# Add or remove a single company
python -m tools.company_sync --add "NewCorp"
python -m tools.company_sync --remove "OldCorp"

# Classify ATS for all unclassified companies
make classify-ats

# Manually set a company's career page URL
python -m tools.ats_classifier --company "XYZ" --url "https://xyz.com/careers"

# View current ATS classification results
python -m tools.ats_classifier --show
```

### Resume Tailoring

Requires `AI_PROVIDER` and `AI_API_KEY` in `.env`. Without them, all non-AI features still work — AI features show a clear "not configured" message.

```bash
# Tailor resume for a job from the database
python -m features.resume_tailor --resume resume.docx --job-id 42

# Tailor resume using a job description file
python -m features.resume_tailor --resume resume.docx --job-text jd.txt

# Pipe job description from stdin
cat jd.txt | python -m features.resume_tailor --resume resume.txt --job-text -

# Save output to a file
python -m features.resume_tailor --resume resume.docx --job-id 42 --output tailored.md
```

## Phase Roadmap

| Phase | Name | Status |
|-------|------|--------|
| 1 | Skeleton + Foundation | Done |
| 2 | ATS Classification Utility | Done |
| 3 | Career Page Scrapers (Greenhouse + Lever) | Done |
| 4 | Resume Tailoring (AI + CLI) | Done |
| 5 | Dashboard (wired to live data) | Done |
| 6 | Scheduler + LinkedIn Public Job Search Scraper | Planned |
| 7 | Workday + Other ATS Scrapers | Planned |
| 8 | Email Alert Parsing (safety net) | Planned |
| 9 | Referral Finder + LinkedIn Auth | Planned |
| 10 | Telegram Notifications | Planned |
| 11 | Recruiter Connection Requests | Planned |
| 12 | Naukri Direct Scraper | Planned |
| 13 | InstaHyre Scraper | Planned |
| 14 | HR & Interview Prep | Planned |

## Project Structure

```
core/           Core modules (config, database, AI client, logging)
scrapers/       Job scrapers per ATS platform + CLI runner
tools/          Standalone utilities (company sync, ATS classifier)
features/       AI-powered features (resume tailoring)
notifications/  Telegram bot, email alert parser (planned)
dashboard/      FastAPI web dashboard + JSON API + Jinja2 templates
tests/          Test suite with fixtures (177 tests)
```

## Example Files

The repo includes example/template files for easy onboarding:

| File | Purpose | Copy to |
|------|---------|---------|
| `.env.example` | Environment variables (API keys, DB path) | `.env` |
| `user_profile.example.yaml` | Job search preferences template | `user_profile.yaml` |
| `companies.example.txt` | Company watchlist format example | `companies.txt` |

## Contributing

This project is currently in active personal use. Contributing guidelines will be added when the project is ready for open source release.

## License

TBD
