CREATE TABLE company_discovery_runs (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id              INTEGER NOT NULL REFERENCES companies(id),
    trigger                 TEXT NOT NULL CHECK(trigger IN (
                                'company_added', 'reactivated', 'retry', 'reverify',
                                'user_input', 'bulk', 'legacy_classify', 'scope_resolution',
                                'registry_import'
                            )),
    input_snapshot          TEXT NOT NULL CHECK(json_valid(input_snapshot)),
    request_fingerprint     TEXT NOT NULL CHECK(length(request_fingerprint) = 64),
    input_revision          INTEGER NOT NULL CHECK(input_revision >= 0),
    config_revision         INTEGER NOT NULL CHECK(config_revision >= 0),
    status                  TEXT NOT NULL CHECK(status IN (
                                'queued', 'running', 'retry_wait', 'succeeded',
                                'failed', 'cancelled', 'superseded'
                            )),
    terminal_outcome        TEXT NULL CHECK(terminal_outcome IS NULL OR terminal_outcome IN (
                                'ready_to_scrape', 'unsupported', 'needs_input', 'failed',
                                'cancelled', 'superseded'
                            )),
    planned_probe_count     INTEGER NOT NULL DEFAULT 0 CHECK(planned_probe_count >= 0),
    completed_probe_count   INTEGER NOT NULL DEFAULT 0 CHECK(
                                completed_probe_count >= 0
                                AND completed_probe_count <= planned_probe_count
                            ),
    attempts                INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
    max_attempts            INTEGER NOT NULL DEFAULT 3 CHECK(max_attempts BETWEEN 1 AND 10),
    available_at            TEXT NOT NULL,
    lease_owner             TEXT NULL,
    lease_expires_at        TEXT NULL,
    cancel_requested        INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0, 1)),
    selected_evidence_id    INTEGER NULL,
    reason_code             TEXT NULL,
    message                 TEXT NULL CHECK(message IS NULL OR length(message) <= 2000),
    created_at              TEXT NOT NULL,
    started_at              TEXT NULL,
    finished_at             TEXT NULL,
    duration_ms             INTEGER NULL CHECK(duration_ms IS NULL OR duration_ms >= 0),
    CHECK(
        (status = 'running' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)
        OR status <> 'running'
    )
);

CREATE TABLE company_discovery_evidence (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id                  INTEGER NOT NULL REFERENCES company_discovery_runs(id),
    company_id              INTEGER NOT NULL REFERENCES companies(id),
    confidence              TEXT NOT NULL CHECK(confidence IN (
                                'guessed', 'detected', 'endpoint_verified', 'manual_confirmed'
                            )),
    evidence_kind           TEXT NOT NULL,
    origin                  TEXT NOT NULL,
    candidate_platform      TEXT NULL,
    candidate_board_id      TEXT NULL,
    candidate_url           TEXT NULL CHECK(candidate_url IS NULL OR length(candidate_url) <= 2048),
    result                  TEXT NOT NULL,
    http_status             INTEGER NULL CHECK(http_status IS NULL OR http_status BETWEEN 100 AND 599),
    payload_hash            TEXT NULL CHECK(payload_hash IS NULL OR length(payload_hash) = 64),
    metadata_json           TEXT NOT NULL DEFAULT '{}' CHECK(
                                json_valid(metadata_json) AND length(metadata_json) <= 8192
                            ),
    observed_at             TEXT NOT NULL
);

CREATE TABLE company_discovery_state (
    company_id                  INTEGER PRIMARY KEY REFERENCES companies(id),
    state                       TEXT NOT NULL CHECK(state IN (
                                    'discovering', 'ready_to_scrape', 'unsupported',
                                    'needs_input', 'failed'
                                )),
    reason_code                 TEXT NOT NULL,
    message                     TEXT NULL CHECK(message IS NULL OR length(message) <= 2000),
    latest_requested_run_id     INTEGER NULL REFERENCES company_discovery_runs(id),
    latest_applied_run_id       INTEGER NULL REFERENCES company_discovery_runs(id),
    accepted_platform           TEXT NULL,
    accepted_board_id           TEXT NULL,
    accepted_career_page_url    TEXT NULL,
    accepted_provenance         TEXT NULL,
    verification_kind           TEXT NULL CHECK(verification_kind IS NULL OR verification_kind IN (
                                    'endpoint_verified', 'manual_confirmed_endpoint',
                                    'phase_5_2_snapshot', 'legacy_detected'
                                )),
    verified_at                 TEXT NULL,
    authoritative_scrape_id     INTEGER NULL REFERENCES scrape_log(id),
    proposed_platform           TEXT NULL,
    proposed_board_id           TEXT NULL,
    proposed_career_page_url    TEXT NULL,
    proposed_evidence_id        INTEGER NULL REFERENCES company_discovery_evidence(id),
    invalidated                 INTEGER NOT NULL DEFAULT 0 CHECK(invalidated IN (0, 1)),
    config_revision             INTEGER NOT NULL DEFAULT 0 CHECK(config_revision >= 0),
    last_attempted_at           TEXT NULL,
    updated_at                  TEXT NULL,
    CHECK(
        state <> 'ready_to_scrape'
        OR (
            accepted_platform IN ('greenhouse', 'lever')
            AND accepted_board_id IS NOT NULL
            AND length(trim(accepted_board_id)) > 0
            AND verification_kind IN (
                'endpoint_verified', 'manual_confirmed_endpoint', 'phase_5_2_snapshot'
            )
            AND invalidated = 0
            AND proposed_board_id IS NULL
        )
    ),
    CHECK(
        proposed_board_id IS NULL
        OR (proposed_platform IN ('greenhouse', 'lever') AND state = 'needs_input')
    )
);

CREATE TABLE company_discovery_events (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id              INTEGER NOT NULL REFERENCES companies(id),
    event_kind              TEXT NOT NULL,
    old_state               TEXT NULL,
    new_state               TEXT NULL,
    old_platform            TEXT NULL,
    new_platform            TEXT NULL,
    old_board_id            TEXT NULL,
    new_board_id            TEXT NULL,
    old_career_page_url     TEXT NULL,
    new_career_page_url     TEXT NULL,
    run_id                  INTEGER NULL REFERENCES company_discovery_runs(id),
    evidence_id             INTEGER NULL REFERENCES company_discovery_evidence(id),
    scrape_id               INTEGER NULL REFERENCES scrape_log(id),
    reason_code             TEXT NOT NULL,
    message                 TEXT NULL CHECK(message IS NULL OR length(message) <= 2000),
    occurred_at             TEXT NOT NULL
);

CREATE TRIGGER company_discovery_events_no_update
BEFORE UPDATE ON company_discovery_events
BEGIN
    SELECT RAISE(ABORT, 'company_discovery_events is append-only');
END;

CREATE TRIGGER company_discovery_events_no_delete
BEFORE DELETE ON company_discovery_events
BEGIN
    SELECT RAISE(ABORT, 'company_discovery_events is append-only');
END;

CREATE TRIGGER company_discovery_evidence_no_update
BEFORE UPDATE ON company_discovery_evidence
BEGIN
    SELECT RAISE(ABORT, 'company_discovery_evidence is immutable');
END;

CREATE TRIGGER company_discovery_evidence_no_delete
BEFORE DELETE ON company_discovery_evidence
BEGIN
    SELECT RAISE(ABORT, 'company_discovery_evidence is immutable');
END;

CREATE TABLE background_worker_leases (
    name                TEXT PRIMARY KEY,
    owner               TEXT NOT NULL,
    heartbeat_at        TEXT NOT NULL,
    expires_at          TEXT NOT NULL
);

CREATE TABLE registry_sync_outbox (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id          INTEGER NULL REFERENCES companies(id),
    registry_revision   INTEGER NOT NULL UNIQUE CHECK(registry_revision > 0),
    change_kind         TEXT NOT NULL,
    snapshot_json       TEXT NOT NULL CHECK(json_valid(snapshot_json)),
    status              TEXT NOT NULL DEFAULT 'pending' CHECK(status IN (
                            'pending', 'running', 'retry_wait', 'succeeded', 'failed'
                        )),
    attempts            INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
    available_at        TEXT NOT NULL,
    lease_owner         TEXT NULL,
    lease_expires_at    TEXT NULL,
    last_error          TEXT NULL CHECK(last_error IS NULL OR length(last_error) <= 2000),
    yaml_sha256         TEXT NULL CHECK(yaml_sha256 IS NULL OR length(yaml_sha256) = 64),
    created_at          TEXT NOT NULL,
    completed_at        TEXT NULL
);

CREATE TABLE registry_sync_state (
    singleton_id            INTEGER PRIMARY KEY CHECK(singleton_id = 1),
    desired_revision        INTEGER NOT NULL DEFAULT 0 CHECK(desired_revision >= 0),
    synced_revision         INTEGER NOT NULL DEFAULT 0 CHECK(
                                synced_revision >= 0 AND synced_revision <= desired_revision
                            ),
    last_registry_sha256    TEXT NULL CHECK(
                                last_registry_sha256 IS NULL OR length(last_registry_sha256) = 64
                            ),
    desired_registry_sha256 TEXT NULL CHECK(
                                desired_registry_sha256 IS NULL OR length(desired_registry_sha256) = 64
                            ),
    status                  TEXT NOT NULL DEFAULT 'uninitialized' CHECK(status IN (
                                'uninitialized', 'healthy', 'pending', 'retry_wait',
                                'failed', 'conflict'
                            )),
    conflict_reason         TEXT NULL CHECK(conflict_reason IS NULL OR length(conflict_reason) <= 2000),
    last_error              TEXT NULL CHECK(last_error IS NULL OR length(last_error) <= 2000),
    backup_path             TEXT NULL,
    backup_sha256           TEXT NULL CHECK(backup_sha256 IS NULL OR length(backup_sha256) = 64),
    updated_at              TEXT NULL
);

INSERT INTO registry_sync_state(singleton_id) VALUES (1);

CREATE UNIQUE INDEX uq_discovery_running_company
    ON company_discovery_runs(company_id) WHERE status = 'running';
CREATE UNIQUE INDEX uq_discovery_pending_replacement_company
    ON company_discovery_runs(company_id) WHERE status IN ('queued', 'retry_wait');
CREATE INDEX idx_discovery_claim
    ON company_discovery_runs(status, available_at, created_at);
CREATE INDEX idx_discovery_company_history
    ON company_discovery_runs(company_id, created_at DESC);
CREATE INDEX idx_discovery_evidence_company_run
    ON company_discovery_evidence(company_id, run_id, observed_at DESC);
CREATE INDEX idx_discovery_evidence_candidate
    ON company_discovery_evidence(candidate_platform, candidate_board_id, observed_at DESC);
CREATE INDEX idx_discovery_evidence_observed
    ON company_discovery_evidence(observed_at DESC);
CREATE INDEX idx_discovery_events_company
    ON company_discovery_events(company_id, occurred_at DESC);
CREATE INDEX idx_registry_outbox_claim
    ON registry_sync_outbox(status, available_at, registry_revision);

-- Existing configuration becomes state only when Phase 5.2 supplies exact,
-- company-owned, complete reconciliation proof. No discovery history is invented.
INSERT INTO company_discovery_state (
    company_id, state, reason_code, message,
    accepted_platform, accepted_board_id, accepted_career_page_url,
    accepted_provenance, verification_kind, verified_at,
    authoritative_scrape_id, config_revision, updated_at
)
SELECT
    c.id,
    CASE
        WHEN lower(trim(COALESCE(c.ats_platform, ''))) IN ('greenhouse', 'lever')
             AND EXISTS (
                 SELECT 1
                 FROM source_scope_sync s
                 JOIN scrape_log sl ON sl.id = s.latest_complete_scrape_id
                 WHERE s.company_id = c.id
                   AND lower(trim(s.source)) = lower(trim(c.ats_platform))
                   AND lower(trim(s.source_scope)) = lower(trim(c.ats_slug))
                   AND s.latest_complete_scrape_id IS NOT NULL
                   AND sl.company_id = c.id
                   AND lower(trim(sl.platform)) = lower(trim(c.ats_platform))
                   AND lower(trim(sl.source_scope)) = lower(trim(c.ats_slug))
                   AND sl.reconciliation_status = 'reconciled'
             ) THEN 'ready_to_scrape'
        WHEN lower(trim(COALESCE(c.ats_platform, ''))) NOT IN ('', 'greenhouse', 'lever')
             THEN 'unsupported'
        ELSE 'needs_input'
    END,
    CASE
        WHEN lower(trim(COALESCE(c.ats_platform, ''))) IN ('greenhouse', 'lever')
             AND EXISTS (
                 SELECT 1 FROM source_scope_sync s
                 JOIN scrape_log sl ON sl.id = s.latest_complete_scrape_id
                 WHERE s.company_id = c.id
                   AND lower(trim(s.source)) = lower(trim(c.ats_platform))
                   AND lower(trim(s.source_scope)) = lower(trim(c.ats_slug))
                   AND s.latest_complete_scrape_id IS NOT NULL
                   AND sl.company_id = c.id
                   AND lower(trim(sl.platform)) = lower(trim(c.ats_platform))
                   AND lower(trim(sl.source_scope)) = lower(trim(c.ats_slug))
                   AND sl.reconciliation_status = 'reconciled'
             ) THEN 'phase_5_2_snapshot'
        WHEN lower(trim(COALESCE(c.ats_platform, ''))) NOT IN ('', 'greenhouse', 'lever')
             THEN 'legacy_unsupported'
        WHEN lower(trim(COALESCE(c.ats_platform, ''))) IN ('greenhouse', 'lever')
             THEN 'unverified_legacy_target'
        ELSE 'discovery_required'
    END,
    CASE
        WHEN lower(trim(COALESCE(c.ats_platform, ''))) NOT IN ('', 'greenhouse', 'lever')
            THEN 'Detected platform is not supported for job ingestion.'
        ELSE NULL
    END,
    CASE WHEN lower(trim(COALESCE(c.ats_platform, ''))) IN ('greenhouse', 'lever')
              AND EXISTS (
                  SELECT 1 FROM source_scope_sync s
                  JOIN scrape_log sl ON sl.id = s.latest_complete_scrape_id
                  WHERE s.company_id = c.id
                    AND lower(trim(s.source)) = lower(trim(c.ats_platform))
                    AND lower(trim(s.source_scope)) = lower(trim(c.ats_slug))
                    AND sl.company_id = c.id
                    AND sl.reconciliation_status = 'reconciled'
              )
         THEN lower(trim(c.ats_platform))
         WHEN lower(trim(COALESCE(c.ats_platform, ''))) NOT IN ('', 'greenhouse', 'lever')
         THEN lower(trim(c.ats_platform)) END,
    CASE WHEN lower(trim(COALESCE(c.ats_platform, ''))) IN ('greenhouse', 'lever')
              AND EXISTS (
                  SELECT 1 FROM source_scope_sync s
                  JOIN scrape_log sl ON sl.id = s.latest_complete_scrape_id
                  WHERE s.company_id = c.id
                    AND lower(trim(s.source)) = lower(trim(c.ats_platform))
                    AND lower(trim(s.source_scope)) = lower(trim(c.ats_slug))
                    AND sl.company_id = c.id
                    AND sl.reconciliation_status = 'reconciled'
              )
         THEN lower(trim(c.ats_slug))
         WHEN lower(trim(COALESCE(c.ats_platform, ''))) NOT IN ('', 'greenhouse', 'lever')
         THEN NULLIF(trim(c.ats_slug), '') END,
    c.career_page_url,
    CASE
        WHEN lower(trim(COALESCE(c.ats_platform, ''))) IN ('greenhouse', 'lever')
             AND EXISTS (
                 SELECT 1 FROM source_scope_sync s
                 JOIN scrape_log sl ON sl.id = s.latest_complete_scrape_id
                 WHERE s.company_id = c.id
                   AND lower(trim(s.source)) = lower(trim(c.ats_platform))
                   AND lower(trim(s.source_scope)) = lower(trim(c.ats_slug))
                   AND sl.company_id = c.id
                   AND sl.reconciliation_status = 'reconciled'
             ) THEN 'phase_5_2_snapshot'
        WHEN lower(trim(COALESCE(c.ats_platform, ''))) NOT IN ('', 'greenhouse', 'lever')
             THEN 'legacy_detected'
        ELSE NULL
    END,
    CASE
        WHEN lower(trim(COALESCE(c.ats_platform, ''))) IN ('greenhouse', 'lever')
             AND EXISTS (
                 SELECT 1 FROM source_scope_sync s
                 JOIN scrape_log sl ON sl.id = s.latest_complete_scrape_id
                 WHERE s.company_id = c.id
                   AND lower(trim(s.source)) = lower(trim(c.ats_platform))
                   AND lower(trim(s.source_scope)) = lower(trim(c.ats_slug))
                   AND sl.company_id = c.id
                   AND sl.reconciliation_status = 'reconciled'
             ) THEN 'phase_5_2_snapshot'
        WHEN lower(trim(COALESCE(c.ats_platform, ''))) NOT IN ('', 'greenhouse', 'lever')
             THEN 'legacy_detected'
        ELSE NULL
    END,
    (
        SELECT s.latest_complete_snapshot_at
        FROM source_scope_sync s
        JOIN scrape_log sl ON sl.id = s.latest_complete_scrape_id
        WHERE s.company_id = c.id
          AND lower(trim(s.source)) = lower(trim(c.ats_platform))
          AND lower(trim(s.source_scope)) = lower(trim(c.ats_slug))
          AND sl.company_id = c.id
          AND sl.reconciliation_status = 'reconciled'
        LIMIT 1
    ),
    (
        SELECT s.latest_complete_scrape_id
        FROM source_scope_sync s
        JOIN scrape_log sl ON sl.id = s.latest_complete_scrape_id
        WHERE s.company_id = c.id
          AND lower(trim(s.source)) = lower(trim(c.ats_platform))
          AND lower(trim(s.source_scope)) = lower(trim(c.ats_slug))
          AND sl.company_id = c.id
          AND sl.reconciliation_status = 'reconciled'
        LIMIT 1
    ),
    0,
    NULL
FROM companies c;
