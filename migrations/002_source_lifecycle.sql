ALTER TABLE jobs ADD COLUMN last_seen_at TEXT NULL;
ALTER TABLE jobs ADD COLUMN last_seen_scrape_id INTEGER NULL REFERENCES scrape_log(id);
ALTER TABLE jobs ADD COLUMN closed_at_source_at TEXT NULL;
ALTER TABLE jobs ADD COLUMN source_state TEXT NOT NULL DEFAULT 'open'
    CHECK (
        source_state IN ('open', 'closed_at_source')
        AND (
            (source_state = 'open' AND closed_at_source_at IS NULL)
            OR (source_state = 'closed_at_source' AND closed_at_source_at IS NOT NULL)
        )
    );

ALTER TABLE scrape_log ADD COLUMN source_scope TEXT NULL;
ALTER TABLE scrape_log ADD COLUMN snapshot_at TEXT NULL;
ALTER TABLE scrape_log ADD COLUMN seen_count INTEGER NOT NULL DEFAULT 0
    CHECK(seen_count >= 0);
ALTER TABLE scrape_log ADD COLUMN newly_closed INTEGER NOT NULL DEFAULT 0
    CHECK(newly_closed >= 0);
ALTER TABLE scrape_log ADD COLUMN reopened INTEGER NOT NULL DEFAULT 0
    CHECK(reopened >= 0);
ALTER TABLE scrape_log ADD COLUMN currently_open INTEGER NULL
    CHECK(currently_open >= 0);
ALTER TABLE scrape_log ADD COLUMN reconciliation_status TEXT NOT NULL DEFAULT 'not_attempted'
    CHECK(reconciliation_status IN (
        'not_attempted', 'reconciled', 'skipped_incomplete',
        'superseded', 'failed'
    ));

CREATE TABLE source_scope_sync (
    source                              TEXT NOT NULL CHECK(length(trim(source)) > 0),
    source_scope                        TEXT NOT NULL CHECK(length(trim(source_scope)) > 0),
    company_id                          INTEGER NOT NULL REFERENCES companies(id),
    latest_applied_snapshot_at          TEXT NOT NULL,
    latest_applied_scrape_id            INTEGER NOT NULL REFERENCES scrape_log(id),
    latest_complete_snapshot_at         TEXT NULL,
    latest_complete_scrape_id           INTEGER NULL REFERENCES scrape_log(id),
    updated_at                          TEXT NOT NULL,
    PRIMARY KEY (source, source_scope),
    CHECK (
        (latest_complete_snapshot_at IS NULL AND latest_complete_scrape_id IS NULL)
        OR (latest_complete_snapshot_at IS NOT NULL AND latest_complete_scrape_id IS NOT NULL)
    )
);

CREATE TABLE job_source_state_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          INTEGER NOT NULL REFERENCES jobs(id),
    scrape_run_id   INTEGER NOT NULL REFERENCES scrape_log(id),
    from_state      TEXT NOT NULL CHECK(from_state IN ('open', 'closed_at_source')),
    to_state        TEXT NOT NULL CHECK(to_state IN ('open', 'closed_at_source')),
    occurred_at     TEXT NOT NULL,
    UNIQUE(job_id, scrape_run_id, to_state),
    CHECK(from_state <> to_state)
);

CREATE INDEX idx_jobs_source_state_discovered
    ON jobs(source_state, discovered_date DESC);
CREATE INDEX idx_jobs_scope_lifecycle_seen
    ON jobs(source, source_scope, source_state, last_seen_scrape_id);
CREATE INDEX idx_scrape_scope_history
    ON scrape_log(platform, source_scope, started_at DESC);
CREATE INDEX idx_job_source_events_history
    ON job_source_state_events(job_id, occurred_at DESC);
