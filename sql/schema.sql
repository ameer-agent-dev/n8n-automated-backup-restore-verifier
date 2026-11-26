-- ============================================================================
-- Project 02: Auditor-Grade Offsite Backup Integrity & Clean-Room Restore Drill
-- Schema: proj02_backup (strictly isolated in shared n8n_portfolio Postgres)
-- Guardrail: NEVER dropped or mutated during cleanroom restores; all restores
--            run inside isolated throwaway databases on proj02-cleanroom-pg.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS proj02_backup;

-- 1. Backup targets registered for automated clean-room restore drills
CREATE TABLE IF NOT EXISTS proj02_backup.backup_targets (
    target_id                  SERIAL PRIMARY KEY,
    target_key                 TEXT NOT NULL UNIQUE,
    display_name               TEXT NOT NULL,
    bucket_name                TEXT NOT NULL DEFAULT 'backups-immutable',
    object_key                 TEXT NOT NULL,
    canary_key                 TEXT NOT NULL,
    manifest_key               TEXT NOT NULL,
    expected_tables            JSONB NOT NULL DEFAULT '{}'::jsonb,
    smoke_query                TEXT NOT NULL DEFAULT 'SELECT 1 AS ok',
    max_canary_age_hours       NUMERIC(10,2) NOT NULL DEFAULT 24.00,
    required_lock_mode         TEXT NOT NULL DEFAULT 'GOVERNANCE',
    rto_sla_seconds            NUMERIC(10,2) NOT NULL DEFAULT 300.00,
    downtime_cost_per_hour_usd NUMERIC(12,2) NOT NULL DEFAULT 0.00,
    enabled                    BOOLEAN NOT NULL DEFAULT TRUE,
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Immutable-append audit log of every restore drill attempt (preserves failures & reruns)
CREATE TABLE IF NOT EXISTS proj02_backup.restore_drills (
    id                         BIGSERIAL PRIMARY KEY,
    drill_id                   TEXT NOT NULL UNIQUE,
    target_id                  INTEGER NOT NULL REFERENCES proj02_backup.backup_targets(target_id) ON DELETE RESTRICT,
    execution_id               TEXT,
    idempotency_key            TEXT UNIQUE,
    trigger_source             TEXT NOT NULL DEFAULT 'webhook',
    status                     TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN (
            'queued',
            'precheck_passed',
            'precheck_failed',
            'restored',
            'restore_failed',
            'rto_drift',
            'awaiting_signoff',
            'archived',
            'rejected',
            'error_cleaned'
        )),
    -- Stage 1: Immutability, Canary & Manifest Pre-check
    immutability_verified      BOOLEAN NOT NULL DEFAULT FALSE,
    object_lock_mode           TEXT,
    retain_until               TIMESTAMPTZ,
    canary_fresh               BOOLEAN NOT NULL DEFAULT FALSE,
    canary_age_minutes         NUMERIC(10,2),
    manifest_sha256_verified   BOOLEAN NOT NULL DEFAULT FALSE,
    precheck_details           JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- Stage 2: Isolated Clean-Room Restore & SQL Assertions
    cleanroom_db_name          TEXT,
    cleanroom_cleaned          BOOLEAN NOT NULL DEFAULT FALSE,
    restore_success            BOOLEAN NOT NULL DEFAULT FALSE,
    restore_elapsed_seconds    NUMERIC(10,3),
    rto_baseline_seconds       NUMERIC(10,3),
    rto_drift_ratio            NUMERIC(10,3),
    rto_drift_detected         BOOLEAN NOT NULL DEFAULT FALSE,
    sql_assertions_passed      BOOLEAN NOT NULL DEFAULT FALSE,
    sql_assertion_details      JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- Stage 3: Signed PDF Evidence & Off-System Delivery
    pdf_object_key             TEXT,
    pdf_sha256                 TEXT,
    sig_object_key             TEXT,
    signature_b64              TEXT,
    signature_verified         BOOLEAN NOT NULL DEFAULT FALSE,
    email_sent                 BOOLEAN NOT NULL DEFAULT FALSE,
    hitl_resume_url            TEXT,
    error_message              TEXT,
    started_at                 TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at               TIMESTAMPTZ,
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_p02_drills_target_started
    ON proj02_backup.restore_drills (target_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_p02_drills_status
    ON proj02_backup.restore_drills (status);

-- 3. Rolling 30-day RTO baseline measurements per target
CREATE TABLE IF NOT EXISTS proj02_backup.rto_baselines (
    id                         BIGSERIAL PRIMARY KEY,
    target_id                  INTEGER NOT NULL REFERENCES proj02_backup.backup_targets(target_id) ON DELETE RESTRICT,
    drill_id                   TEXT NOT NULL UNIQUE,
    measured_seconds           NUMERIC(10,3) NOT NULL CHECK (measured_seconds > 0),
    sample_weight              NUMERIC(10,2) NOT NULL DEFAULT 1.00,
    recorded_at                TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_p02_rto_target_recorded
    ON proj02_backup.rto_baselines (target_id, recorded_at DESC);

-- 4. Stakeholder HITL attestation & sign-off ledger
CREATE TABLE IF NOT EXISTS proj02_backup.audit_signoffs (
    id                             BIGSERIAL PRIMARY KEY,
    signoff_id                     TEXT NOT NULL UNIQUE,
    drill_id                       TEXT NOT NULL REFERENCES proj02_backup.restore_drills(drill_id) ON DELETE RESTRICT,
    reviewer_name                  TEXT NOT NULL,
    reviewer_email                 TEXT NOT NULL,
    decision                       TEXT NOT NULL CHECK (decision IN ('approved', 'exception_accepted', 'rejected')),
    attestation_notes              TEXT,
    signature_verified_by_reviewer BOOLEAN NOT NULL DEFAULT TRUE,
    previous_status                TEXT NOT NULL,
    new_status                     TEXT NOT NULL,
    signed_at                      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_p02_signoffs_drill
    ON proj02_backup.audit_signoffs (drill_id, signed_at DESC);
