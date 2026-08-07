"""Shared test fixtures for Jobify."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

# Env vars that Settings reads from os.environ — clean them between tests.
_AI_ENV_VARS = [
    "AI_PROVIDER", "AI_API_KEY", "AI_MODEL_QUALITY", "AI_MODEL_FAST",
    "OLLAMA_BASE_URL", "DB_PATH", "PROFILE_PATH", "REGISTRY_PATH",
    "LOG_LEVEL", "LOG_PATH", "BACKUP_DIR",
    "DISCOVERY_WORKER_ENABLED", "DISCOVERY_ATTEMPT_TIMEOUT",
    "DISCOVERY_CONNECT_TIMEOUT", "DISCOVERY_READ_TIMEOUT",
    "DISCOVERY_MAX_REDIRECTS", "DISCOVERY_BODY_LIMIT",
    "DISCOVERY_MAX_ATTEMPTS", "DISCOVERY_CONCURRENCY",
    "DISCOVERY_LEADER_HEARTBEAT", "DISCOVERY_LEASE_EXPIRY",
    "DISCOVERY_SHUTDOWN_TIMEOUT",
    "AUTOMATION_WORKER_ENABLED", "SCRAPE_CONCURRENCY", "SCRAPE_ATTEMPT_TIMEOUT",
    "AUTOMATION_LEADER_HEARTBEAT", "AUTOMATION_LEASE_EXPIRY",
    "AUTOMATION_SHUTDOWN_TIMEOUT", "TELEGRAM_NOTIFICATIONS_ENABLED",
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GMAIL_CREDENTIALS_PATH",
    "APPLICATION_DOCUMENTS_DIR", "APPLICATION_DOCUMENT_MAX_BYTES",
    "AUTOFILL_BRIDGE_ENABLED", "AUTOFILL_DASHBOARD_ORIGIN",
    "DASHBOARD_DEVELOPER_DOCS_ENABLED", "DASHBOARD_ALLOW_TESTSERVER",
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """Remove Jobify env leakage and isolate fallback runtime write paths."""
    for var in _AI_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    for name, path in {
        "DB_PATH": tmp_path / "jobify.db",
        "PROFILE_PATH": tmp_path / "user_profile.yaml",
        "REGISTRY_PATH": tmp_path / "company_registry.yaml",
        "LOG_PATH": tmp_path / "jobify.log",
        "BACKUP_DIR": tmp_path / "backups",
        "APPLICATION_DOCUMENTS_DIR": tmp_path / "application-documents",
    }.items():
        monkeypatch.setenv(name, str(path))
    from core.config import reset_settings_cache
    reset_settings_cache()
    yield
    reset_settings_cache()


@pytest.fixture
def live_server(tmp_path):
    """Run a real Uvicorn process against an isolated, seeded database."""
    from core.db import add_company, add_job, get_connection, init_db

    db_path = tmp_path / "live.db"
    backup_dir = tmp_path / "runtime-backups"
    registry_path = tmp_path / "missing-registry.yaml"
    documents_dir = tmp_path / "application-documents"
    log_path = tmp_path / "jobify.log"
    init_db(db_path, backup_dir=tmp_path / "seed-backups")
    conn = get_connection(db_path)
    company_id = add_company(
        conn, name="Browser Test Co", ats_platform="greenhouse",
        ats_slug="browser-test-co", is_watchlist=True,
    )
    inactive_id = add_company(conn, name="Inactive Test Co", is_watchlist=False)
    second_company_id = add_company(
        conn, name="Second Browser Co", ats_platform="greenhouse",
        ats_slug="second-browser-co", is_watchlist=True,
    )
    job_id = add_job(
        conn, source="greenhouse", source_scope="browser-test-co",
        source_job_id="browser-job-1", title="Browser Engineer",
        company_id=company_id, description="Build reliable browser workflows",
        location="Remote", posted_date="2026-08-01T00:00:00Z",
    )
    add_job(
        conn, source="greenhouse", source_scope="browser-test-co",
        source_job_id="browser-job-2", title="Office Designer",
        company_id=company_id, description="Work from the studio",
        location="New York", posted_date="2026-08-01T00:00:00Z",
    )
    add_job(
        conn, source="greenhouse", source_scope="browser-test-co",
        source_job_id="browser-job-london", title="London Engineer",
        company_id=company_id, description="Build in London",
        location="London, United Kingdom", posted_date="2026-08-01T00:00:00Z",
    )
    add_job(
        conn, source="greenhouse", source_scope="second-browser-co",
        source_job_id="browser-job-dublin", title="Dublin Engineer",
        company_id=second_company_id, description="Build in Dublin",
        location="Dublin, Ireland", posted_date="2026-08-01T00:00:00Z",
    )
    conn.close()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.update({
        "DB_PATH": str(db_path),
        "PROFILE_PATH": str(tmp_path / "missing-profile.yaml"),
        "REGISTRY_PATH": str(registry_path),
        "BACKUP_DIR": str(backup_dir),
        "LOG_PATH": str(log_path),
        "APPLICATION_DOCUMENTS_DIR": str(documents_dir),
        "AI_PROVIDER": "ollama",
        "AI_MODEL_QUALITY": "test-model",
        "OLLAMA_BASE_URL": "http://127.0.0.1:1",
        "DISCOVERY_WORKER_ENABLED": "false",
        "AUTOMATION_WORKER_ENABLED": "false",
        "TELEGRAM_NOTIFICATIONS_ENABLED": "false",
        "TELEGRAM_BOT_TOKEN": "",
        "TELEGRAM_CHAT_ID": "",
        "AUTOFILL_BRIDGE_ENABLED": "false",
        "AUTOFILL_DASHBOARD_ORIGIN": f"http://127.0.0.1:{port}",
    })
    process = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "dashboard.app:app",
            "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
        ],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("Uvicorn exited before becoming ready")
            try:
                if httpx.get(base_url + "/api/jobs/stats", timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        else:
            raise RuntimeError("Timed out waiting for Uvicorn")
        yield {
            "url": base_url,
            "db_path": str(db_path),
            "backup_dir": str(backup_dir),
            "registry_path": str(registry_path),
            "documents_dir": str(documents_dir),
            "log_path": str(log_path),
            "company_id": company_id,
            "inactive_id": inactive_id,
            "second_company_id": second_company_id,
            "job_id": job_id,
        }
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
