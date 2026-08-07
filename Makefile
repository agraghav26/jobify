VENV ?= venv
PYTHON := $(VENV)/bin/python
PIP := $(VENV)/bin/pip

.PHONY: setup assets check test docs-check extension-check extension-build extension-package private-data-backup smoke-test discovery-smoke-test sync-companies classify-ats scrape scheduler tailor-resume dashboard dashboard-dev rebuild-db

setup:
	python3 -m venv $(VENV)
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt -r requirements-dev.txt
	$(PYTHON) -m playwright install chromium
	npm ci
	$(MAKE) assets
	$(MAKE) extension-build

assets:
	npm run assets

check:
	$(PYTHON) -m ruff check autofill core dashboard features notifications scrapers tools tests
	$(PYTHON) -m compileall -q autofill core dashboard features notifications scrapers tools

test:
	$(PYTHON) -m pytest -q

docs-check:
	$(PYTHON) -m tools.validate_mermaid

extension-check:
	npm run extension:check

extension-build:
	npm run extension:build

extension-package: extension-build
	$(PYTHON) tools/package_extension.py

private-data-backup:
	$(PYTHON) -m tools.backup_private_data $(ARGS)

smoke-test:
	$(PYTHON) -m scrapers.smoke_test

discovery-smoke-test:
	$(PYTHON) -m tools.discovery_smoke_test $(ARGS)

sync-companies:
	@echo "companies.txt is deprecated; prefer company_registry.yaml."
	$(PYTHON) -m tools.company_sync

classify-ats:
	$(PYTHON) -m tools.ats_classifier

scrape:
	$(PYTHON) -m scrapers.run_scraper $(ARGS)

scheduler:
	$(PYTHON) -m scrapers.scheduler $(ARGS)

tailor-resume:
	$(PYTHON) -m features.resume_tailor $(ARGS)

dashboard:
	$(PYTHON) -m uvicorn dashboard.app:app --host 127.0.0.1 --port 8000

dashboard-dev:
	$(PYTHON) -m uvicorn dashboard.app:app --host 127.0.0.1 --port 8000 --reload

# Dry-run by default. To execute: make rebuild-db ARGS=--confirm-rebuild
rebuild-db:
	$(PYTHON) -m tools.rebuild_db $(ARGS)
