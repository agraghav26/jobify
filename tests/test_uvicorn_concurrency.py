"""Real-server concurrency coverage for request-scoped SQLite behavior."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx


def test_live_server_runtime_paths_are_fully_isolated(live_server):
    """The subprocess must never fall back to project runtime directories."""
    temporary_root = Path(live_server["db_path"]).parent.resolve()
    backup_dir = Path(live_server["backup_dir"]).resolve()
    registry_path = Path(live_server["registry_path"]).resolve()
    documents_dir = Path(live_server["documents_dir"]).resolve()
    log_path = Path(live_server["log_path"]).resolve()

    assert backup_dir == temporary_root / "runtime-backups"
    assert registry_path == temporary_root / "missing-registry.yaml"
    assert documents_dir == temporary_root / "application-documents"
    assert log_path == temporary_root / "jobify.log"
    assert backup_dir.is_dir()
    assert list(backup_dir.glob(".migration-*.lock"))
    assert all(
        candidate.is_relative_to(temporary_root)
        for candidate in (backup_dir, registry_path, documents_dir, log_path)
    )


def test_concurrent_pages_apis_and_writes_have_no_thread_or_lock_errors(live_server):
    base_url = live_server["url"]
    job_id = live_server["job_id"]
    operations = []
    for index in range(60):
        if index % 11 == 0:
            operations.append(("GET", "/application-profile", None))
        elif index % 7 == 0:
            operations.append(("GET", "/api/application-profile", None))
        elif index % 5 == 0:
            status = ["new", "applied", "interview", "offer", "rejected"][index % 5]
            operations.append(("PATCH", f"/api/jobs/{job_id}/status", {"status": status}))
        elif index % 4 == 0:
            operations.append(("GET", "/api/companies", None))
        elif index % 3 == 0:
            lifecycle = ["open", "closed_at_source", "all"][index % 3]
            operations.append((
                "GET",
                f"/jobs?search=Browser&date_from=2026-08-01&source_state={lifecycle}",
                None,
            ))
        else:
            operations.append(("GET", "/api/jobs?per_page=10", None))

    def request(operation):
        method, path, body = operation
        with httpx.Client(base_url=base_url, timeout=10) as client:
            return client.request(method, path, json=body)

    with ThreadPoolExecutor(max_workers=16) as executor:
        responses = list(executor.map(request, operations))

    assert {response.status_code for response in responses} == {200}
    text = "\n".join(response.text for response in responses)
    assert "SQLite objects created in a thread" not in text
    assert "database is locked" not in text

    with httpx.Client(base_url=base_url) as client:
        job = client.get(f"/api/jobs/{job_id}").json()
    assert job["status"] in {"new", "applied", "interview", "offer", "rejected"}
