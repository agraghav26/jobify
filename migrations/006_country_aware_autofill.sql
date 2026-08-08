-- Phase 5.5.1: explicit application-country provenance for reviewed autofill.
-- Existing selections and previews remain valid history with a NULL country;
-- this migration does not infer a country or create any application facts.

ALTER TABLE job_application_selections
    ADD COLUMN application_country TEXT NULL
    CHECK(
        application_country IS NULL
        OR (
            length(application_country) = 2
            AND application_country = upper(application_country)
            AND application_country GLOB '[A-Z][A-Z]'
        )
    );

ALTER TABLE autofill_sessions
    ADD COLUMN application_country TEXT NULL
    CHECK(
        application_country IS NULL
        OR (
            length(application_country) = 2
            AND application_country = upper(application_country)
            AND application_country GLOB '[A-Z][A-Z]'
        )
    );

-- A NULL value identifies an unversioned v5 preview. Such a preview is retained
-- as history but may not be approved or used after this migration.
ALTER TABLE autofill_sessions
    ADD COLUMN mapping_contract_version INTEGER NULL
    CHECK(
        mapping_contract_version IS NULL
        OR mapping_contract_version BETWEEN 1 AND 1000
    );
