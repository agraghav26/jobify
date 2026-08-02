-- Phase 5.4: durable scrape scheduling, execution, and notifications.
-- All new automation is opt-in. Existing jobs and scrape history are retained
-- without fabricating requests or notification events.

ALTER TABLE company_discovery_runs ADD COLUMN lease_token TEXT NULL;
ALTER TABLE company_discovery_runs ADD COLUMN lease_generation INTEGER NOT NULL DEFAULT 0
    CHECK(lease_generation >= 0);

ALTER TABLE scrape_log ADD COLUMN scrape_work_item_id TEXT NULL REFERENCES scrape_work_items(id);
ALTER TABLE scrape_log ADD COLUMN attempt_number INTEGER NULL
    CHECK(attempt_number IS NULL OR attempt_number > 0);

CREATE TABLE scrape_schedule_state (
    singleton_id              INTEGER PRIMARY KEY CHECK(singleton_id = 1),
    enabled                   INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0, 1)),
    interval_minutes          INTEGER NOT NULL DEFAULT 240
                              CHECK(interval_minutes BETWEEN 60 AND 10080),
    display_timezone          TEXT NOT NULL DEFAULT 'Asia/Kolkata'
                              CHECK(length(trim(display_timezone)) > 0),
    next_due_at               TEXT NULL,
    last_materialized_boundary_at TEXT NULL,
    revision                  INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0),
    created_at                TEXT NOT NULL,
    updated_at                TEXT NOT NULL,
    CHECK((enabled = 0 AND next_due_at IS NULL) OR enabled = 1)
);

INSERT INTO scrape_schedule_state(
    singleton_id, enabled, interval_minutes, display_timezone,
    next_due_at, revision, created_at, updated_at
) VALUES (1, 0, 240, 'Asia/Kolkata', NULL, 0,
          strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'),
          strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'));

CREATE TABLE scrape_requests (
    id                       TEXT PRIMARY KEY,
    trigger                  TEXT NOT NULL CHECK(trigger IN (
                                 'manual_company', 'manual_all', 'run_now',
                                 'scheduled', 'scheduled_catch_up', 'retry'
                             )),
    selection_snapshot       TEXT NOT NULL CHECK(json_valid(selection_snapshot)),
    request_fingerprint      TEXT NOT NULL CHECK(length(request_fingerprint) = 64),
    idempotency_key_hash     TEXT NULL CHECK(
                                 idempotency_key_hash IS NULL OR length(idempotency_key_hash) = 64
                             ),
    parent_request_id        TEXT NULL REFERENCES scrape_requests(id),
    schedule_revision        INTEGER NULL CHECK(schedule_revision IS NULL OR schedule_revision >= 0),
    scheduled_boundary_at    TEXT NULL,
    missed_interval_count    INTEGER NOT NULL DEFAULT 0 CHECK(missed_interval_count >= 0),
    status                   TEXT NOT NULL CHECK(status IN (
                                 'queued', 'running', 'cancel_requested',
                                 'succeeded', 'partial', 'failed', 'cancelled'
                             )),
    cancellation_requested   INTEGER NOT NULL DEFAULT 0 CHECK(cancellation_requested IN (0, 1)),
    requested_count          INTEGER NOT NULL DEFAULT 0 CHECK(requested_count >= 0),
    owned_count              INTEGER NOT NULL DEFAULT 0 CHECK(owned_count >= 0),
    coalesced_count          INTEGER NOT NULL DEFAULT 0 CHECK(coalesced_count >= 0),
    completed_count          INTEGER NOT NULL DEFAULT 0 CHECK(completed_count >= 0),
    succeeded_count          INTEGER NOT NULL DEFAULT 0 CHECK(succeeded_count >= 0),
    partial_count            INTEGER NOT NULL DEFAULT 0 CHECK(partial_count >= 0),
    failed_count             INTEGER NOT NULL DEFAULT 0 CHECK(failed_count >= 0),
    cancelled_count          INTEGER NOT NULL DEFAULT 0 CHECK(cancelled_count >= 0),
    superseded_count         INTEGER NOT NULL DEFAULT 0 CHECK(superseded_count >= 0),
    excluded_count           INTEGER NOT NULL DEFAULT 0 CHECK(excluded_count >= 0),
    exclusion_counts         TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(exclusion_counts)),
    total_found              INTEGER NOT NULL DEFAULT 0 CHECK(total_found >= 0),
    new_added                INTEGER NOT NULL DEFAULT 0 CHECK(new_added >= 0),
    existing_updated         INTEGER NOT NULL DEFAULT 0 CHECK(existing_updated >= 0),
    duplicates_skipped       INTEGER NOT NULL DEFAULT 0 CHECK(duplicates_skipped >= 0),
    quarantined              INTEGER NOT NULL DEFAULT 0 CHECK(quarantined >= 0),
    error_count              INTEGER NOT NULL DEFAULT 0 CHECK(error_count >= 0),
    seen_count               INTEGER NOT NULL DEFAULT 0 CHECK(seen_count >= 0),
    newly_closed             INTEGER NOT NULL DEFAULT 0 CHECK(newly_closed >= 0),
    reopened                 INTEGER NOT NULL DEFAULT 0 CHECK(reopened >= 0),
    reason_code              TEXT NULL,
    message                  TEXT NULL CHECK(message IS NULL OR length(message) <= 2000),
    requested_at             TEXT NOT NULL,
    started_at               TEXT NULL,
    finished_at              TEXT NULL,
    duration_ms              INTEGER NULL CHECK(duration_ms IS NULL OR duration_ms >= 0),
    CHECK(
        (status IN ('succeeded','partial','failed','cancelled') AND finished_at IS NOT NULL)
        OR status NOT IN ('succeeded','partial','failed','cancelled')
    ),
    CHECK(
        (trigger IN ('scheduled','scheduled_catch_up')
         AND schedule_revision IS NOT NULL AND scheduled_boundary_at IS NOT NULL)
        OR trigger NOT IN ('scheduled','scheduled_catch_up')
    )
);

CREATE TABLE scrape_work_items (
    id                       TEXT PRIMARY KEY,
    company_id               INTEGER NOT NULL REFERENCES companies(id),
    company_name             TEXT NOT NULL,
    platform                 TEXT NOT NULL CHECK(platform IN ('greenhouse','lever')),
    source_scope             TEXT NOT NULL CHECK(length(trim(source_scope)) > 0),
    config_revision          INTEGER NOT NULL CHECK(config_revision >= 0),
    originating_request_id   TEXT NOT NULL REFERENCES scrape_requests(id),
    notification_request_id  TEXT NULL REFERENCES scrape_requests(id),
    priority                 INTEGER NOT NULL CHECK(priority BETWEEN 1 AND 1000),
    status                   TEXT NOT NULL CHECK(status IN (
                                 'queued', 'running', 'retry_wait', 'succeeded',
                                 'partial', 'failed', 'cancelled', 'superseded'
                             )),
    claim_count              INTEGER NOT NULL DEFAULT 0 CHECK(claim_count >= 0),
    failure_count            INTEGER NOT NULL DEFAULT 0 CHECK(failure_count >= 0),
    max_attempts             INTEGER NOT NULL DEFAULT 3 CHECK(max_attempts BETWEEN 1 AND 10),
    available_at             TEXT NOT NULL,
    cancellation_requested   INTEGER NOT NULL DEFAULT 0 CHECK(cancellation_requested IN (0, 1)),
    lease_owner              TEXT NULL,
    lease_token              TEXT NULL,
    lease_generation         INTEGER NOT NULL DEFAULT 0 CHECK(lease_generation >= 0),
    lease_expires_at         TEXT NULL,
    total_found              INTEGER NOT NULL DEFAULT 0 CHECK(total_found >= 0),
    new_added                INTEGER NOT NULL DEFAULT 0 CHECK(new_added >= 0),
    existing_updated         INTEGER NOT NULL DEFAULT 0 CHECK(existing_updated >= 0),
    duplicates_skipped       INTEGER NOT NULL DEFAULT 0 CHECK(duplicates_skipped >= 0),
    quarantined              INTEGER NOT NULL DEFAULT 0 CHECK(quarantined >= 0),
    error_count              INTEGER NOT NULL DEFAULT 0 CHECK(error_count >= 0),
    seen_count               INTEGER NOT NULL DEFAULT 0 CHECK(seen_count >= 0),
    newly_closed             INTEGER NOT NULL DEFAULT 0 CHECK(newly_closed >= 0),
    reopened                 INTEGER NOT NULL DEFAULT 0 CHECK(reopened >= 0),
    final_scrape_log_id      INTEGER NULL REFERENCES scrape_log(id),
    reason_code              TEXT NULL,
    message                  TEXT NULL CHECK(message IS NULL OR length(message) <= 2000),
    created_at               TEXT NOT NULL,
    started_at               TEXT NULL,
    finished_at              TEXT NULL,
    duration_ms              INTEGER NULL CHECK(duration_ms IS NULL OR duration_ms >= 0),
    CHECK(
        (status = 'running' AND lease_owner IS NOT NULL AND lease_token IS NOT NULL
         AND lease_expires_at IS NOT NULL)
        OR status <> 'running'
    ),
    CHECK(
        (status IN ('succeeded','partial','failed','cancelled','superseded')
         AND finished_at IS NOT NULL)
        OR status NOT IN ('succeeded','partial','failed','cancelled','superseded')
    )
);

CREATE TABLE scrape_request_targets (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id               TEXT NOT NULL REFERENCES scrape_requests(id),
    company_id               INTEGER NOT NULL REFERENCES companies(id),
    company_name             TEXT NOT NULL,
    platform                 TEXT NULL,
    source_scope             TEXT NULL,
    config_revision          INTEGER NULL CHECK(config_revision IS NULL OR config_revision >= 0),
    work_item_id             TEXT NULL REFERENCES scrape_work_items(id),
    disposition              TEXT NOT NULL CHECK(disposition IN (
                                 'owned', 'coalesced', 'cancelled', 'superseded', 'skipped'
                             )),
    reason_code              TEXT NULL,
    created_at               TEXT NOT NULL,
    updated_at               TEXT NOT NULL,
    UNIQUE(request_id, company_id)
);

CREATE TABLE scrape_schedule_events (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    event_kind               TEXT NOT NULL CHECK(event_kind IN (
                                 'enabled', 'disabled', 'interval_changed',
                                 'timezone_changed', 'due', 'catch_up', 'coalesced_tick'
                             )),
    old_revision             INTEGER NOT NULL CHECK(old_revision >= 0),
    new_revision             INTEGER NOT NULL CHECK(new_revision >= 0),
    request_id               TEXT NULL REFERENCES scrape_requests(id),
    boundary_at              TEXT NULL,
    missed_interval_count    INTEGER NOT NULL DEFAULT 0 CHECK(missed_interval_count >= 0),
    reason                   TEXT NULL CHECK(reason IS NULL OR length(reason) <= 2000),
    occurred_at              TEXT NOT NULL
);

CREATE TABLE scrape_execution_events (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    work_item_id             TEXT NOT NULL REFERENCES scrape_work_items(id),
    request_id               TEXT NULL REFERENCES scrape_requests(id),
    event_kind               TEXT NOT NULL,
    lease_generation         INTEGER NULL CHECK(lease_generation IS NULL OR lease_generation >= 0),
    attempt_number           INTEGER NULL CHECK(attempt_number IS NULL OR attempt_number > 0),
    reason_code              TEXT NULL,
    message                  TEXT NULL CHECK(message IS NULL OR length(message) <= 2000),
    occurred_at              TEXT NOT NULL
);

CREATE TRIGGER scrape_requests_selection_immutable
BEFORE UPDATE ON scrape_requests
WHEN NEW.trigger <> OLD.trigger
  OR NEW.selection_snapshot <> OLD.selection_snapshot
  OR NEW.request_fingerprint <> OLD.request_fingerprint
  OR NEW.idempotency_key_hash IS NOT OLD.idempotency_key_hash
  OR NEW.parent_request_id IS NOT OLD.parent_request_id
  OR NEW.schedule_revision IS NOT OLD.schedule_revision
  OR NEW.scheduled_boundary_at IS NOT OLD.scheduled_boundary_at
BEGIN SELECT RAISE(ABORT, 'scrape request selection is immutable'); END;

CREATE TRIGGER scrape_work_target_immutable
BEFORE UPDATE ON scrape_work_items
WHEN NEW.company_id <> OLD.company_id
  OR NEW.company_name <> OLD.company_name
  OR NEW.platform <> OLD.platform
  OR NEW.source_scope <> OLD.source_scope
  OR NEW.config_revision <> OLD.config_revision
  OR NEW.originating_request_id <> OLD.originating_request_id
BEGIN SELECT RAISE(ABORT, 'scrape work target is immutable'); END;

CREATE TRIGGER scrape_schedule_events_no_update BEFORE UPDATE ON scrape_schedule_events
BEGIN SELECT RAISE(ABORT, 'scrape_schedule_events is append-only'); END;
CREATE TRIGGER scrape_schedule_events_no_delete BEFORE DELETE ON scrape_schedule_events
BEGIN SELECT RAISE(ABORT, 'scrape_schedule_events is append-only'); END;
CREATE TRIGGER scrape_execution_events_no_update BEFORE UPDATE ON scrape_execution_events
BEGIN SELECT RAISE(ABORT, 'scrape_execution_events is append-only'); END;
CREATE TRIGGER scrape_execution_events_no_delete BEFORE DELETE ON scrape_execution_events
BEGIN SELECT RAISE(ABORT, 'scrape_execution_events is append-only'); END;

CREATE UNIQUE INDEX uq_scrape_scheduled_boundary
    ON scrape_requests(scheduled_boundary_at)
    WHERE trigger IN ('scheduled','scheduled_catch_up');
CREATE UNIQUE INDEX uq_scrape_request_idempotency
    ON scrape_requests(idempotency_key_hash) WHERE idempotency_key_hash IS NOT NULL;
CREATE UNIQUE INDEX uq_scrape_active_manual_fingerprint
    ON scrape_requests(request_fingerprint)
    WHERE trigger IN ('manual_company','manual_all','run_now')
      AND status IN ('queued','running','cancel_requested');
CREATE UNIQUE INDEX uq_scrape_waiting_scope_revision
    ON scrape_work_items(company_id, platform, source_scope, config_revision)
    WHERE status IN ('queued','retry_wait');
CREATE UNIQUE INDEX uq_scrape_running_scope
    ON scrape_work_items(platform, source_scope) WHERE status='running';
CREATE INDEX idx_scrape_work_claim
    ON scrape_work_items(status, priority, available_at, created_at);
CREATE INDEX idx_scrape_work_lease_expiry
    ON scrape_work_items(status, lease_expires_at);
CREATE INDEX idx_scrape_request_history
    ON scrape_requests(requested_at DESC, id);
CREATE INDEX idx_scrape_target_request
    ON scrape_request_targets(request_id, disposition, company_id);
CREATE INDEX idx_scrape_target_company
    ON scrape_request_targets(company_id, created_at DESC);
CREATE INDEX idx_scrape_execution_history
    ON scrape_execution_events(work_item_id, occurred_at DESC);

CREATE TABLE job_notification_events (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key                TEXT NOT NULL UNIQUE CHECK(length(event_key) = 64),
    event_type               TEXT NOT NULL CHECK(event_type = 'new_job'),
    source                   TEXT NOT NULL,
    source_scope             TEXT NOT NULL,
    source_job_id            TEXT NOT NULL,
    job_id                   INTEGER NOT NULL REFERENCES jobs(id),
    company_id               INTEGER NOT NULL REFERENCES companies(id),
    first_seen_scrape_id     INTEGER NOT NULL REFERENCES scrape_log(id),
    first_seen_work_item_id  TEXT NULL REFERENCES scrape_work_items(id),
    release_scrape_id        INTEGER NULL REFERENCES scrape_log(id),
    release_work_item_id     TEXT NULL REFERENCES scrape_work_items(id),
    release_request_id       TEXT NULL REFERENCES scrape_requests(id),
    state                    TEXT NOT NULL CHECK(state IN (
                                 'pending_reconciliation', 'ready', 'suppressed'
                             )),
    reason_code              TEXT NOT NULL,
    created_at               TEXT NOT NULL,
    ready_at                 TEXT NULL,
    suppressed_at            TEXT NULL,
    UNIQUE(event_type, source, source_scope, source_job_id)
);

CREATE TABLE notification_inbox (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id                 INTEGER NOT NULL UNIQUE REFERENCES job_notification_events(id),
    created_at               TEXT NOT NULL,
    read_at                  TEXT NULL
);

CREATE TABLE notification_channel_state (
    channel                  TEXT PRIMARY KEY CHECK(channel = 'telegram'),
    configured               INTEGER NOT NULL DEFAULT 0 CHECK(configured IN (0, 1)),
    enabled                  INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0, 1)),
    activation_event_id      INTEGER NULL REFERENCES job_notification_events(id),
    health                   TEXT NOT NULL DEFAULT 'disabled' CHECK(health IN (
                                 'disabled', 'misconfigured', 'healthy', 'degraded'
                             )),
    last_success_at          TEXT NULL,
    last_error               TEXT NULL CHECK(last_error IS NULL OR length(last_error) <= 2000),
    updated_at               TEXT NOT NULL
);

INSERT INTO notification_channel_state(
    channel, configured, enabled, health, updated_at
) VALUES ('telegram', 0, 0, 'disabled', strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'));

CREATE TABLE notification_digests (
    id                       TEXT PRIMARY KEY,
    request_id               TEXT NOT NULL REFERENCES scrape_requests(id),
    part_number              INTEGER NOT NULL CHECK(part_number > 0),
    part_count               INTEGER NOT NULL CHECK(part_count > 0),
    payload_hash             TEXT NOT NULL CHECK(length(payload_hash) = 64),
    status                   TEXT NOT NULL CHECK(status IN (
                                 'queued', 'running', 'retry_wait', 'succeeded',
                                 'failed', 'delivery_unknown'
                             )),
    attempts                 INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
    available_at             TEXT NOT NULL,
    lease_owner              TEXT NULL,
    lease_token              TEXT NULL,
    lease_generation         INTEGER NOT NULL DEFAULT 0 CHECK(lease_generation >= 0),
    lease_expires_at         TEXT NULL,
    provider_message_id      TEXT NULL,
    last_error               TEXT NULL CHECK(last_error IS NULL OR length(last_error) <= 2000),
    created_at               TEXT NOT NULL,
    started_at               TEXT NULL,
    finished_at              TEXT NULL,
    UNIQUE(request_id, part_number),
    CHECK(
        (status='running' AND lease_owner IS NOT NULL AND lease_token IS NOT NULL
         AND lease_expires_at IS NOT NULL)
        OR status <> 'running'
    )
);

CREATE TABLE notification_digest_items (
    digest_id                TEXT NOT NULL REFERENCES notification_digests(id),
    event_id                 INTEGER NOT NULL UNIQUE REFERENCES job_notification_events(id),
    position                 INTEGER NOT NULL CHECK(position >= 0),
    PRIMARY KEY(digest_id, event_id),
    UNIQUE(digest_id, position)
);

CREATE TABLE notification_delivery_attempts (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    digest_id                TEXT NOT NULL REFERENCES notification_digests(id),
    attempt_number           INTEGER NOT NULL CHECK(attempt_number > 0),
    outcome                  TEXT NOT NULL CHECK(outcome IN (
                                 'succeeded', 'definitive_transient_failure',
                                 'permanent_failure', 'delivery_unknown'
                             )),
    http_status              INTEGER NULL CHECK(http_status IS NULL OR http_status BETWEEN 100 AND 599),
    ambiguous                INTEGER NOT NULL DEFAULT 0 CHECK(ambiguous IN (0, 1)),
    error_code               TEXT NULL,
    duration_ms              INTEGER NOT NULL CHECK(duration_ms >= 0),
    occurred_at              TEXT NOT NULL,
    UNIQUE(digest_id, attempt_number)
);

CREATE TRIGGER notification_delivery_attempts_no_update
BEFORE UPDATE ON notification_delivery_attempts
BEGIN SELECT RAISE(ABORT, 'notification_delivery_attempts is append-only'); END;
CREATE TRIGGER notification_delivery_attempts_no_delete
BEFORE DELETE ON notification_delivery_attempts
BEGIN SELECT RAISE(ABORT, 'notification_delivery_attempts is append-only'); END;

CREATE INDEX idx_notification_inbox_unread
    ON notification_inbox(read_at, created_at DESC);
CREATE INDEX idx_notification_event_state
    ON job_notification_events(state, created_at, id);
CREATE INDEX idx_notification_event_request
    ON job_notification_events(release_request_id, state, id);
CREATE INDEX idx_notification_digest_claim
    ON notification_digests(status, available_at, created_at);
