-- Phase 5.5: private, versioned application facts and reviewed autofill.
-- This migration creates no profile, document, pairing, autofill, workflow, or
-- submission history.  Existing application rows are deliberately untouched.

CREATE TABLE application_profile_state (
    singleton_id            INTEGER PRIMARY KEY CHECK(singleton_id = 1),
    active_revision_id      TEXT NULL REFERENCES application_profile_revisions(id),
    revision                INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0),
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);

CREATE TABLE application_profile_revisions (
    id                      TEXT PRIMARY KEY CHECK(length(id) = 36),
    revision_number         INTEGER NOT NULL UNIQUE CHECK(revision_number > 0),
    parent_revision_id      TEXT NULL REFERENCES application_profile_revisions(id),
    contract_version        INTEGER NOT NULL DEFAULT 1 CHECK(contract_version = 1),
    facts_json              TEXT NOT NULL CHECK(json_valid(facts_json)),
    sensitive_facts_json    TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(sensitive_facts_json)),
    facts_hash              TEXT NOT NULL CHECK(length(facts_hash) = 64),
    sensitive_facts_hash    TEXT NOT NULL CHECK(length(sensitive_facts_hash) = 64),
    created_at              TEXT NOT NULL,
    approved_at             TEXT NOT NULL
);

INSERT INTO application_profile_state(
    singleton_id, active_revision_id, revision, created_at, updated_at
) VALUES (
    1, NULL, 0,
    strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'),
    strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
);

CREATE TRIGGER application_profile_revisions_no_update
BEFORE UPDATE ON application_profile_revisions
BEGIN SELECT RAISE(ABORT, 'application profile revisions are immutable'); END;
CREATE TRIGGER application_profile_revisions_no_delete
BEFORE DELETE ON application_profile_revisions
BEGIN SELECT RAISE(ABORT, 'application profile revisions are immutable'); END;

CREATE TABLE application_documents (
    id                      TEXT PRIMARY KEY CHECK(length(id) = 36),
    kind                    TEXT NOT NULL CHECK(kind IN ('resume', 'cover_letter')),
    label                   TEXT NOT NULL CHECK(length(trim(label)) BETWEEN 1 AND 200),
    archived_at             TEXT NULL,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);

CREATE TABLE application_document_versions (
    id                      TEXT PRIMARY KEY CHECK(length(id) = 36),
    document_id             TEXT NOT NULL REFERENCES application_documents(id),
    version_number          INTEGER NOT NULL CHECK(version_number > 0),
    original_filename       TEXT NOT NULL CHECK(length(trim(original_filename)) BETWEEN 1 AND 180),
    media_type              TEXT NOT NULL CHECK(media_type IN (
                                'application/pdf',
                                'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
                            )),
    byte_size               INTEGER NOT NULL CHECK(byte_size BETWEEN 1 AND 10485760),
    sha256                  TEXT NOT NULL CHECK(length(sha256) = 64),
    storage_key             TEXT NOT NULL UNIQUE CHECK(
                                length(storage_key) BETWEEN 38 AND 41
                                AND storage_key NOT LIKE '%/%'
                                AND storage_key NOT LIKE '%\\%'
                            ),
    import_state            TEXT NOT NULL CHECK(import_state IN ('staging', 'available', 'failed')),
    reason_code             TEXT NULL CHECK(reason_code IS NULL OR length(reason_code) <= 100),
    created_at              TEXT NOT NULL,
    available_at            TEXT NULL,
    UNIQUE(document_id, version_number),
    CHECK(
        (import_state = 'available' AND available_at IS NOT NULL AND reason_code IS NULL)
        OR (import_state = 'failed' AND available_at IS NULL AND reason_code IS NOT NULL)
        OR (import_state = 'staging' AND available_at IS NULL)
    )
);

CREATE TRIGGER application_document_versions_content_immutable
BEFORE UPDATE ON application_document_versions
WHEN NEW.id <> OLD.id
  OR NEW.document_id <> OLD.document_id
  OR NEW.version_number <> OLD.version_number
  OR NEW.original_filename <> OLD.original_filename
  OR NEW.media_type <> OLD.media_type
  OR NEW.byte_size <> OLD.byte_size
  OR NEW.sha256 <> OLD.sha256
  OR NEW.storage_key <> OLD.storage_key
  OR NEW.created_at <> OLD.created_at
  OR OLD.import_state <> 'staging'
  OR NEW.import_state NOT IN ('available', 'failed')
BEGIN SELECT RAISE(ABORT, 'application document version is immutable'); END;
CREATE TRIGGER application_document_versions_no_delete
BEFORE DELETE ON application_document_versions
BEGIN SELECT RAISE(ABORT, 'application document versions are immutable'); END;

CREATE TABLE application_profile_document_defaults (
    profile_revision_id     TEXT NOT NULL REFERENCES application_profile_revisions(id),
    kind                    TEXT NOT NULL CHECK(kind IN ('resume', 'cover_letter')),
    document_version_id     TEXT NOT NULL REFERENCES application_document_versions(id),
    created_at              TEXT NOT NULL,
    PRIMARY KEY(profile_revision_id, kind)
);

CREATE TRIGGER application_profile_document_defaults_no_update
BEFORE UPDATE ON application_profile_document_defaults
BEGIN SELECT RAISE(ABORT, 'profile document defaults are immutable'); END;
CREATE TRIGGER application_profile_document_defaults_no_delete
BEFORE DELETE ON application_profile_document_defaults
BEGIN SELECT RAISE(ABORT, 'profile document defaults are immutable'); END;

CREATE TABLE job_application_selections (
    job_id                      INTEGER PRIMARY KEY REFERENCES jobs(id),
    profile_revision_id         TEXT NOT NULL REFERENCES application_profile_revisions(id),
    resume_document_version_id  TEXT NULL REFERENCES application_document_versions(id),
    cover_letter_document_version_id TEXT NULL REFERENCES application_document_versions(id),
    revision                    INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0),
    created_at                  TEXT NOT NULL,
    updated_at                  TEXT NOT NULL
);

CREATE TABLE extension_pairing_attempts (
    id                      TEXT PRIMARY KEY CHECK(length(id) = 36),
    code_hash               TEXT NOT NULL UNIQUE CHECK(length(code_hash) = 64),
    expires_at              TEXT NOT NULL,
    failed_attempts         INTEGER NOT NULL DEFAULT 0 CHECK(failed_attempts BETWEEN 0 AND 5),
    consumed_at             TEXT NULL,
    created_at              TEXT NOT NULL
);

CREATE TABLE extension_pairings (
    id                      TEXT PRIMARY KEY CHECK(length(id) = 36),
    installation_id         TEXT NOT NULL CHECK(length(installation_id) = 36),
    extension_origin        TEXT NOT NULL CHECK(length(extension_origin) BETWEEN 51 AND 51),
    extension_version       TEXT NOT NULL CHECK(length(trim(extension_version)) BETWEEN 1 AND 40),
    credential_hash         TEXT NOT NULL UNIQUE CHECK(length(credential_hash) = 64),
    created_at              TEXT NOT NULL,
    last_used_at            TEXT NOT NULL,
    revoked_at              TEXT NULL
);

CREATE UNIQUE INDEX uq_extension_pairing_active_installation
    ON extension_pairings(installation_id) WHERE revoked_at IS NULL;
CREATE INDEX idx_extension_pairing_active_origin
    ON extension_pairings(extension_origin, revoked_at, last_used_at DESC);
CREATE INDEX idx_extension_pairing_attempt_expiry
    ON extension_pairing_attempts(expires_at, consumed_at);

CREATE TABLE autofill_sessions (
    id                          TEXT PRIMARY KEY CHECK(length(id) = 36),
    pairing_id                  TEXT NOT NULL REFERENCES extension_pairings(id),
    job_id                      INTEGER NOT NULL REFERENCES jobs(id),
    source                      TEXT NOT NULL CHECK(source IN ('greenhouse', 'lever')),
    source_scope                TEXT NOT NULL CHECK(length(trim(source_scope)) > 0),
    source_job_id               TEXT NOT NULL CHECK(length(trim(source_job_id)) > 0),
    application_origin          TEXT NOT NULL CHECK(length(application_origin) BETWEEN 8 AND 255),
    application_path            TEXT NOT NULL CHECK(length(application_path) BETWEEN 1 AND 1000),
    adapter_version             TEXT NOT NULL CHECK(length(trim(adapter_version)) BETWEEN 1 AND 80),
    profile_revision_id         TEXT NOT NULL REFERENCES application_profile_revisions(id),
    resume_document_version_id  TEXT NULL REFERENCES application_document_versions(id),
    cover_letter_document_version_id TEXT NULL REFERENCES application_document_versions(id),
    form_fingerprint            TEXT NOT NULL CHECK(length(form_fingerprint) = 64),
    plan_fingerprint            TEXT NOT NULL CHECK(length(plan_fingerprint) = 64),
    preview_idempotency_hash    TEXT NOT NULL CHECK(length(preview_idempotency_hash) = 64),
    preview_payload_hash        TEXT NOT NULL CHECK(length(preview_payload_hash) = 64),
    status                      TEXT NOT NULL CHECK(status IN (
                                    'preview_ready', 'approved', 'filling', 'filled',
                                    'partial', 'stale', 'manual_fallback',
                                    'success_offer', 'confirmed', 'expired', 'undone'
                                )),
    ready_count                 INTEGER NOT NULL DEFAULT 0 CHECK(ready_count >= 0),
    review_count                INTEGER NOT NULL DEFAULT 0 CHECK(review_count >= 0),
    missing_count               INTEGER NOT NULL DEFAULT 0 CHECK(missing_count >= 0),
    sensitive_count             INTEGER NOT NULL DEFAULT 0 CHECK(sensitive_count >= 0),
    unsupported_count           INTEGER NOT NULL DEFAULT 0 CHECK(unsupported_count >= 0),
    eligible_action_ids_json    TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(eligible_action_ids_json)),
    sensitive_action_ids_json   TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(sensitive_action_ids_json)),
    default_action_ids_json     TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(default_action_ids_json)),
    document_action_ids_json    TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(document_action_ids_json)),
    selected_action_ids_json    TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(selected_action_ids_json)),
    approval_id                 TEXT NULL UNIQUE CHECK(approval_id IS NULL OR length(approval_id) = 36),
    approved_at                 TEXT NULL,
    approval_idempotency_hash   TEXT NULL CHECK(
                                    approval_idempotency_hash IS NULL OR length(approval_idempotency_hash) = 64
                                ),
    approval_payload_hash       TEXT NULL CHECK(
                                    approval_payload_hash IS NULL OR length(approval_payload_hash) = 64
                                ),
    fill_capability_hash        TEXT NULL CHECK(
                                    fill_capability_hash IS NULL OR length(fill_capability_hash) = 64
                                ),
    capability_expires_at       TEXT NULL,
    capability_consumed_at      TEXT NULL,
    requires_repreview          INTEGER NOT NULL DEFAULT 0 CHECK(requires_repreview IN (0, 1)),
    result_idempotency_hash     TEXT NULL CHECK(
                                    result_idempotency_hash IS NULL OR length(result_idempotency_hash) = 64
                                ),
    result_payload_hash         TEXT NULL CHECK(
                                    result_payload_hash IS NULL OR length(result_payload_hash) = 64
                                ),
    undo_idempotency_hash       TEXT NULL CHECK(
                                    undo_idempotency_hash IS NULL OR length(undo_idempotency_hash) = 64
                                ),
    undo_payload_hash           TEXT NULL CHECK(
                                    undo_payload_hash IS NULL OR length(undo_payload_hash) = 64
                                ),
    expires_at                  TEXT NOT NULL,
    reason_code                 TEXT NULL CHECK(reason_code IS NULL OR length(reason_code) <= 100),
    created_at                  TEXT NOT NULL,
    updated_at                  TEXT NOT NULL,
    finished_at                 TEXT NULL,
    CHECK(
        (fill_capability_hash IS NULL AND capability_expires_at IS NULL)
        OR (fill_capability_hash IS NOT NULL AND capability_expires_at IS NOT NULL)
    ),
    CHECK(
        (approval_idempotency_hash IS NULL AND approval_payload_hash IS NULL)
        OR (approval_idempotency_hash IS NOT NULL AND approval_payload_hash IS NOT NULL)
    ),
    CHECK(
        (result_idempotency_hash IS NULL AND result_payload_hash IS NULL)
        OR (result_idempotency_hash IS NOT NULL AND result_payload_hash IS NOT NULL)
    ),
    CHECK(
        (undo_idempotency_hash IS NULL AND undo_payload_hash IS NULL)
        OR (undo_idempotency_hash IS NOT NULL AND undo_payload_hash IS NOT NULL)
    ),
    CHECK(
        (status IN ('filled','partial','stale','manual_fallback','confirmed','expired','undone')
         AND finished_at IS NOT NULL)
        OR status NOT IN ('filled','partial','stale','manual_fallback','confirmed','expired','undone')
    )
);

CREATE INDEX idx_autofill_session_job
    ON autofill_sessions(job_id, created_at DESC);
CREATE INDEX idx_autofill_session_expiry
    ON autofill_sessions(status, expires_at);
CREATE INDEX idx_autofill_session_pairing
    ON autofill_sessions(pairing_id, created_at DESC);
CREATE UNIQUE INDEX uq_autofill_preview_idempotency
    ON autofill_sessions(pairing_id, preview_idempotency_hash);
CREATE UNIQUE INDEX uq_autofill_approval_idempotency
    ON autofill_sessions(pairing_id, approval_idempotency_hash)
    WHERE approval_idempotency_hash IS NOT NULL;
CREATE UNIQUE INDEX uq_autofill_result_idempotency
    ON autofill_sessions(pairing_id, result_idempotency_hash)
    WHERE result_idempotency_hash IS NOT NULL;
CREATE UNIQUE INDEX uq_autofill_undo_idempotency
    ON autofill_sessions(pairing_id, undo_idempotency_hash)
    WHERE undo_idempotency_hash IS NOT NULL;

CREATE TABLE autofill_events (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id              TEXT NOT NULL REFERENCES autofill_sessions(id),
    pairing_id              TEXT NOT NULL REFERENCES extension_pairings(id),
    event_kind              TEXT NOT NULL CHECK(event_kind IN (
                                'preview_created', 'preview_approved', 'fill_started',
                                'fill_completed', 'fill_partial', 'stale',
                                'validation', 'undo', 'manual_fallback',
                                'success_offered', 'application_confirmed'
                            )),
    reason_code             TEXT NULL CHECK(reason_code IS NULL OR length(reason_code) <= 100),
    ready_count             INTEGER NOT NULL DEFAULT 0 CHECK(ready_count >= 0),
    review_count            INTEGER NOT NULL DEFAULT 0 CHECK(review_count >= 0),
    missing_count           INTEGER NOT NULL DEFAULT 0 CHECK(missing_count >= 0),
    sensitive_count         INTEGER NOT NULL DEFAULT 0 CHECK(sensitive_count >= 0),
    unsupported_count       INTEGER NOT NULL DEFAULT 0 CHECK(unsupported_count >= 0),
    validation_count        INTEGER NOT NULL DEFAULT 0 CHECK(validation_count >= 0),
    restored_count          INTEGER NOT NULL DEFAULT 0 CHECK(restored_count >= 0),
    failed_count            INTEGER NOT NULL DEFAULT 0 CHECK(failed_count >= 0),
    occurred_at             TEXT NOT NULL
);

CREATE TRIGGER autofill_events_no_update BEFORE UPDATE ON autofill_events
BEGIN SELECT RAISE(ABORT, 'autofill events are append-only'); END;
CREATE TRIGGER autofill_events_no_delete BEFORE DELETE ON autofill_events
BEGIN SELECT RAISE(ABORT, 'autofill events are append-only'); END;

CREATE TABLE job_workflow_events (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id                  INTEGER NOT NULL REFERENCES jobs(id),
    event_kind              TEXT NOT NULL CHECK(event_kind IN ('application_confirmed')),
    idempotency_key_hash    TEXT NOT NULL UNIQUE CHECK(length(idempotency_key_hash) = 64),
    from_status             TEXT NOT NULL CHECK(from_status IN (
                                'new', 'applied', 'interview', 'offer', 'rejected'
                            )),
    to_status               TEXT NOT NULL CHECK(to_status IN (
                                'applied', 'interview', 'offer', 'rejected'
                            )),
    autofill_session_id     TEXT NULL REFERENCES autofill_sessions(id),
    profile_revision_id     TEXT NULL REFERENCES application_profile_revisions(id),
    occurred_at             TEXT NOT NULL,
    CHECK(autofill_session_id IS NULL OR profile_revision_id IS NOT NULL)
);

CREATE TRIGGER job_workflow_events_no_update BEFORE UPDATE ON job_workflow_events
BEGIN SELECT RAISE(ABORT, 'job workflow events are append-only'); END;
CREATE TRIGGER job_workflow_events_no_delete BEFORE DELETE ON job_workflow_events
BEGIN SELECT RAISE(ABORT, 'job workflow events are append-only'); END;

CREATE TABLE application_submissions (
    id                          TEXT PRIMARY KEY CHECK(length(id) = 36),
    job_id                      INTEGER NOT NULL UNIQUE REFERENCES jobs(id),
    application_id              INTEGER NOT NULL UNIQUE REFERENCES applications(id),
    profile_revision_id         TEXT NULL REFERENCES application_profile_revisions(id),
    resume_document_version_id  TEXT NULL REFERENCES application_document_versions(id),
    cover_letter_document_version_id TEXT NULL REFERENCES application_document_versions(id),
    autofill_session_id         TEXT NULL REFERENCES autofill_sessions(id),
    idempotency_key_hash        TEXT NOT NULL UNIQUE CHECK(length(idempotency_key_hash) = 64),
    applied_via                 TEXT NOT NULL CHECK(applied_via IN ('extension', 'dashboard_manual')),
    confirmed_at                TEXT NOT NULL,
    created_at                  TEXT NOT NULL,
    CHECK(
        (applied_via = 'extension'
         AND profile_revision_id IS NOT NULL
         AND autofill_session_id IS NOT NULL)
        OR
        (applied_via = 'dashboard_manual' AND autofill_session_id IS NULL)
    )
);

CREATE TRIGGER application_submissions_validate_extension_provenance
BEFORE INSERT ON application_submissions
WHEN NEW.applied_via = 'extension'
 AND NOT EXISTS (
     SELECT 1
     FROM autofill_sessions s
     WHERE s.id = NEW.autofill_session_id
       AND s.job_id = NEW.job_id
       AND s.profile_revision_id = NEW.profile_revision_id
       AND s.resume_document_version_id IS NEW.resume_document_version_id
       AND s.cover_letter_document_version_id IS NEW.cover_letter_document_version_id
       AND s.status IN ('filled', 'partial', 'manual_fallback', 'success_offer', 'confirmed')
 )
BEGIN SELECT RAISE(ABORT, 'extension submission provenance does not match its reviewed session'); END;

CREATE INDEX idx_application_submissions_confirmed
    ON application_submissions(confirmed_at DESC, id);

CREATE TRIGGER application_submissions_no_update
BEFORE UPDATE ON application_submissions
BEGIN SELECT RAISE(ABORT, 'application submissions are append-only'); END;
CREATE TRIGGER application_submissions_no_delete
BEFORE DELETE ON application_submissions
BEGIN SELECT RAISE(ABORT, 'application submissions are append-only'); END;
