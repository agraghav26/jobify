# Jobify

Personal job search automation agent that catches jobs you miss from company career pages and LinkedIn.

## Current Status

**Phase 3** — Career Page Scrapers (complete)

Phases 1-3 complete. 77 companies loaded, all 77 classified. Greenhouse + Lever scrapers operational — ~4,200 jobs scraped from 31 companies on first run.
98 tests passing.

## Prerequisites

- Python 3.10+
- git

## Setup

```bash
# 1. Clone and set up the virtual environment
make setup

# 2. Configure secrets
cp .env.example .env
# Edit .env — fill in API keys (optional, AI features disabled gracefully without them)

# 3. Fill in your job search preferences
# Edit user_profile.yaml — target roles, location, salary, dealbreakers

# 4. Add your target companies (one per line)
# Edit companies.txt

# 5. Load companies into the database
make sync-companies

# 6. Detect which ATS each company uses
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

## Phase Roadmap

| Phase | Name | Status |
|-------|------|--------|
| 1 | Skeleton + Foundation | Done |
| 2 | ATS Classification Utility | Done |
| 3 | Career Page Scrapers (Greenhouse + Lever) | Done |
| 4 | Resume Tailoring (AI + CLI) | Planned |
| 5 | Dashboard (wired to live data) | Planned |
| 6 | LinkedIn Public Job Search Scraper | Planned |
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
scrapers/       Job scrapers per ATS platform + scheduler
tools/          Standalone utilities (company sync, ATS classifier)
features/       AI-powered features (resume tailoring, referral finder)
notifications/  Telegram bot, email alert parser
dashboard/      FastAPI web dashboard + API
tests/          Test suite with fixtures
```

## Contributing

This project is currently in active personal use. Contributing guidelines will be added when the project is ready for open source release.

## License

TBD
