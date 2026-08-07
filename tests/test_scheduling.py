from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.db import get_connection, init_db
from core.scheduling import (
    ScheduleConflictError,
    get_schedule,
    materialize_due_request,
    update_schedule,
)


def test_enable_waits_interval_and_forward_jump_coalesces(tmp_path):
    path = tmp_path / "schedule.db"
    init_db(path, backup_dir=tmp_path / "backups")
    conn = get_connection(path)
    start = datetime(2026, 8, 2, tzinfo=timezone.utc)
    initial = get_schedule(conn)
    assert initial["enabled"] is False
    enabled = update_schedule(
        conn, revision=initial["revision"], enabled=True,
        interval_minutes=240, timezone_name="Asia/Kolkata", clock=lambda: start,
    )
    assert enabled["next_due_at"] == (start + timedelta(hours=4)).isoformat()
    assert materialize_due_request(
        conn, clock=lambda: start + timedelta(hours=3)
    ) is None
    request = materialize_due_request(
        conn, clock=lambda: start + timedelta(hours=13)
    )
    assert request["trigger"] == "scheduled_catch_up"
    assert request["missed_interval_count"] == 2
    assert get_schedule(conn)["next_due_at"] == (
        start + timedelta(hours=16)
    ).isoformat()
    conn.close()


def test_slightly_late_due_boundary_is_not_labeled_catch_up(tmp_path):
    path = tmp_path / "schedule.db"
    init_db(path, backup_dir=tmp_path / "backups")
    conn = get_connection(path)
    start = datetime(2026, 8, 2, tzinfo=timezone.utc)
    initial = get_schedule(conn)
    update_schedule(
        conn, revision=initial["revision"], enabled=True,
        interval_minutes=240, timezone_name="Asia/Kolkata", clock=lambda: start,
    )

    request = materialize_due_request(
        conn, clock=lambda: start + timedelta(hours=4, seconds=30)
    )

    assert request["trigger"] == "scheduled"
    assert request["missed_interval_count"] == 0
    event = conn.execute(
        "SELECT event_kind FROM scrape_schedule_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert event["event_kind"] == "due"
    conn.close()


def test_schedule_revision_timezone_and_interval_validation(tmp_path):
    path = tmp_path / "schedule.db"
    init_db(path, backup_dir=tmp_path / "backups")
    conn = get_connection(path)
    with pytest.raises(ValueError, match="between 60 and 10080"):
        update_schedule(conn, revision=0, interval_minutes=59)
    with pytest.raises(ValueError, match="IANA"):
        update_schedule(conn, revision=0, timezone_name="Mars/Olympus")
    changed = update_schedule(conn, revision=0, timezone_name="UTC")
    with pytest.raises(ScheduleConflictError, match="stale"):
        update_schedule(conn, revision=0, enabled=True)
    assert changed["revision"] == 1
    conn.close()
