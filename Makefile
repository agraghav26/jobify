.PHONY: setup test smoke-test sync-companies classify-ats scrape tailor-resume dashboard scraper run stop

# --- Setup ---
setup:
	python3 -m venv venv && . venv/bin/activate && pip install -r requirements.txt

# --- Testing ---
test:
	. venv/bin/activate && python -m pytest tests/ -v

smoke-test:
	. venv/bin/activate && python -m scrapers.smoke_test

# --- Company Management ---
sync-companies:
	. venv/bin/activate && python -m tools.company_sync

classify-ats:
	. venv/bin/activate && python -m tools.ats_classifier

scrape:
	. venv/bin/activate && python -m scrapers.run_scraper

tailor-resume:
	. venv/bin/activate && python -m features.resume_tailor $(ARGS)

# --- Processes ---
dashboard:
	. venv/bin/activate && uvicorn dashboard.app:app --reload --port 8000

scraper:
	. venv/bin/activate && python -m scrapers.scheduler

run:
	@mkdir -p .pids
	$(MAKE) dashboard & echo $$! > .pids/dashboard.pid
	$(MAKE) scraper & echo $$! > .pids/scraper.pid
	@echo "Dashboard and scraper started. Use 'make stop' to kill both."

stop:
	@for f in .pids/*.pid; do [ -f "$$f" ] && kill $$(cat "$$f") 2>/dev/null; done
	@rm -f .pids/*.pid
	@echo "All processes stopped."
