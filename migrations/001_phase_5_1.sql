CREATE TABLE companies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK(length(trim(name)) > 0),
    ats_platform    TEXT,
    ats_slug        TEXT,
    career_page_url TEXT,
    last_verified   TEXT,
    is_watchlist    INTEGER NOT NULL DEFAULT 1 CHECK(is_watchlist IN (0, 1)),
    industry        TEXT,
    notes           TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE scrape_log (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id           INTEGER REFERENCES companies(id),
    platform             TEXT NOT NULL,
    total_found          INTEGER NOT NULL DEFAULT 0,
    new_added            INTEGER NOT NULL DEFAULT 0,
    existing_updated     INTEGER NOT NULL DEFAULT 0,
    duplicates_skipped   INTEGER NOT NULL DEFAULT 0,
    quarantine_count     INTEGER NOT NULL DEFAULT 0,
    error_count          INTEGER NOT NULL DEFAULT 0,
    error_messages       TEXT NOT NULL DEFAULT '[]',
    started_at           TEXT NOT NULL,
    finished_at          TEXT,
    duration_ms          INTEGER,
    status               TEXT NOT NULL DEFAULT 'running'
                         CHECK(status IN ('running', 'succeeded', 'partial', 'failed'))
);

CREATE TABLE jobs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source              TEXT NOT NULL CHECK(length(trim(source)) > 0),
    source_scope        TEXT NOT NULL CHECK(length(trim(source_scope)) > 0),
    source_job_id       TEXT NOT NULL CHECK(length(trim(source_job_id)) > 0),
    identity_method     TEXT NOT NULL CHECK(identity_method IN ('native_id', 'canonical_url')),
    title               TEXT NOT NULL CHECK(length(trim(title)) > 0),
    company_id          INTEGER REFERENCES companies(id),
    description         TEXT,
    location            TEXT,
    salary_range        TEXT,
    job_url             TEXT,
    status              TEXT NOT NULL DEFAULT 'new'
                        CHECK(status IN ('new', 'applied', 'interview', 'offer', 'rejected')),
    posted_date         TEXT,
    discovered_date     TEXT NOT NULL,
    applied_date        TEXT,
    resume_version_used TEXT,
    notes               TEXT,
    response_received   INTEGER NOT NULL DEFAULT 0 CHECK(response_received IN (0, 1)),
    response_date       TEXT,
    relevance_score     REAL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE UNIQUE INDEX uq_jobs_source_identity
    ON jobs(source, source_scope, source_job_id)
    WHERE source IS NOT NULL AND source_scope IS NOT NULL AND source_job_id IS NOT NULL;
CREATE INDEX idx_jobs_filtering
    ON jobs(status, source, company_id, discovered_date DESC);
CREATE INDEX idx_jobs_company ON jobs(company_id);
CREATE INDEX idx_jobs_status_date ON jobs(status, discovered_date DESC);

CREATE TABLE ingest_quarantine (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    scrape_run_id     INTEGER REFERENCES scrape_log(id),
    company_id        INTEGER REFERENCES companies(id),
    source            TEXT,
    source_scope      TEXT,
    reason            TEXT NOT NULL,
    raw_hash          TEXT NOT NULL,
    raw_payload       TEXT NOT NULL CHECK(length(raw_payload) <= 32768),
    resolution_state  TEXT NOT NULL DEFAULT 'pending'
                      CHECK(resolution_state IN ('pending', 'resolved', 'ignored')),
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX idx_quarantine_resolution
    ON ingest_quarantine(resolution_state, created_at DESC);
CREATE INDEX idx_quarantine_scrape ON ingest_quarantine(scrape_run_id);

CREATE TABLE referral_candidates (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id              INTEGER NOT NULL REFERENCES jobs(id),
    name                TEXT,
    linkedin_url        TEXT,
    connection_degree   INTEGER,
    company             TEXT,
    role                TEXT,
    message_draft       TEXT,
    message_sent        INTEGER NOT NULL DEFAULT 0 CHECK(message_sent IN (0, 1)),
    sent_date           TEXT,
    response_received   INTEGER NOT NULL DEFAULT 0 CHECK(response_received IN (0, 1)),
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE applications (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id               INTEGER NOT NULL UNIQUE REFERENCES jobs(id),
    status               TEXT NOT NULL CHECK(status IN ('applied', 'interview', 'offer', 'rejected')),
    applied_via          TEXT,
    resume_version       TEXT,
    cover_letter_version TEXT,
    applied_date         TEXT NOT NULL,
    response_date        TEXT,
    response_type        TEXT,
    notes                TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
CREATE INDEX idx_applications_status ON applications(status, applied_date DESC);

CREATE TABLE notifications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id       INTEGER NOT NULL REFERENCES jobs(id),
    channel      TEXT NOT NULL,
    sent_at      TEXT,
    content_hash TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    UNIQUE(job_id, channel, content_hash)
);

CREATE TABLE ai_call_log (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    function_name         TEXT NOT NULL,
    tier                  TEXT NOT NULL,
    model                 TEXT NOT NULL,
    input_tokens_approx   INTEGER NOT NULL DEFAULT 0,
    output_tokens_approx  INTEGER NOT NULL DEFAULT 0,
    duration_ms           INTEGER NOT NULL DEFAULT 0,
    created_at            TEXT NOT NULL
);

CREATE INDEX idx_companies_watchlist_name ON companies(is_watchlist, name);
CREATE INDEX idx_scrape_history ON scrape_log(started_at DESC);
CREATE INDEX idx_scrape_company_history ON scrape_log(company_id, started_at DESC);
