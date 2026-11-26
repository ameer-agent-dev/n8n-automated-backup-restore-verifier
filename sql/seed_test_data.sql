-- ============================================================================
-- Project 02: Idempotent Seed Data for Clean-Room Backup Restore Drills
-- Scoped strictly to proj02_backup schema.
-- ============================================================================

INSERT INTO proj02_backup.backup_targets (
    target_key,
    display_name,
    bucket_name,
    object_key,
    canary_key,
    manifest_key,
    expected_tables,
    smoke_query,
    max_canary_age_hours,
    required_lock_mode,
    rto_sla_seconds,
    downtime_cost_per_hour_usd,
    enabled
)
VALUES
(
    'prod-erp-pg',
    'Production ERP PostgreSQL Cluster',
    'backups-immutable',
    'targets/prod-erp-pg/latest.dump',
    'targets/prod-erp-pg/canary.json',
    'targets/prod-erp-pg/manifest.json',
    '{
      "app_customers": {"min_rows": 5, "max_rows": 100000},
      "app_orders": {"min_rows": 10, "max_rows": 500000},
      "app_audit_ledger": {"min_rows": 5, "max_rows": 1000000}
    }'::jsonb,
    'SELECT COUNT(*) AS settled_orders, COALESCE(SUM(total_amount_usd), 0)::NUMERIC(12,2) AS settled_revenue_usd FROM public.app_orders WHERE status = ''SETTLED''',
    24.00,
    'GOVERNANCE',
    300.00,
    18500.00,
    TRUE
),
(
    'corrupted-erp-pg',
    'Corrupted Dump Fixture (Checksum-Valid / Unbootable)',
    'backups-immutable',
    'targets/corrupted-erp-pg/corrupted.dump',
    'targets/corrupted-erp-pg/canary.json',
    'targets/corrupted-erp-pg/manifest.json',
    '{
      "app_customers": {"min_rows": 5, "max_rows": 100000},
      "app_orders": {"min_rows": 10, "max_rows": 500000}
    }'::jsonb,
    'SELECT COUNT(*) AS settled_orders FROM public.app_orders WHERE status = ''SETTLED''',
    24.00,
    'GOVERNANCE',
    300.00,
    18500.00,
    FALSE
),
(
    'stale-canary-pg',
    'Stale Canary Fixture (72h Expired Heartbeat)',
    'backups-immutable',
    'targets/stale-canary-pg/latest.dump',
    'targets/stale-canary-pg/canary.json',
    'targets/stale-canary-pg/manifest.json',
    '{
      "app_customers": {"min_rows": 5, "max_rows": 100000}
    }'::jsonb,
    'SELECT COUNT(*) AS customer_count FROM public.app_customers',
    24.00,
    'GOVERNANCE',
    300.00,
    12000.00,
    FALSE
)
ON CONFLICT (target_key) DO UPDATE SET
    display_name               = EXCLUDED.display_name,
    bucket_name                = EXCLUDED.bucket_name,
    object_key                 = EXCLUDED.object_key,
    canary_key                 = EXCLUDED.canary_key,
    manifest_key               = EXCLUDED.manifest_key,
    expected_tables            = EXCLUDED.expected_tables,
    smoke_query                = EXCLUDED.smoke_query,
    max_canary_age_hours       = EXCLUDED.max_canary_age_hours,
    required_lock_mode         = EXCLUDED.required_lock_mode,
    rto_sla_seconds            = EXCLUDED.rto_sla_seconds,
    downtime_cost_per_hour_usd = EXCLUDED.downtime_cost_per_hour_usd,
    enabled                    = EXCLUDED.enabled,
    updated_at                 = NOW();

-- Seed rolling 30-day RTO baseline samples for prod-erp-pg (AVG = 2.000s -> 1.5x drift threshold = 3.000s)
WITH tgt AS (
    SELECT target_id FROM proj02_backup.backup_targets WHERE target_key = 'prod-erp-pg'
)
INSERT INTO proj02_backup.rto_baselines (target_id, drill_id, measured_seconds, sample_weight, recorded_at)
SELECT tgt.target_id, v.drill_id, v.measured_seconds, 1.00, NOW() - v.age_interval
FROM tgt
CROSS JOIN (
    VALUES
        ('seed-baseline-prod-erp-01', 1.800::numeric(10,3), INTERVAL '14 days'),
        ('seed-baseline-prod-erp-02', 2.050::numeric(10,3), INTERVAL '11 days'),
        ('seed-baseline-prod-erp-03', 1.950::numeric(10,3), INTERVAL '8 days'),
        ('seed-baseline-prod-erp-04', 2.100::numeric(10,3), INTERVAL '5 days'),
        ('seed-baseline-prod-erp-05', 2.100::numeric(10,3), INTERVAL '2 days')
) AS v(drill_id, measured_seconds, age_interval)
ON CONFLICT (drill_id) DO NOTHING;
