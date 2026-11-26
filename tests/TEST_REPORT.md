# n8n-automated-backup-restore-verifier: End-to-End Verification Test Report

**Executed At (UTC):** `20261126T065802Z`  
**Target Environment:** Live local n8n (`http://localhost:5678`), PostgreSQL (`proj02_backup`), MinIO Object Lock (`backups-immutable`), Gotenberg (`:3000`), Mailpit (`:8025`), Clean-Room Runner (`:8102`)  
**Overall Result:** **`6/6 PASSED`** (`ALL GREEN`)

---

## 1. Live Scenario Results Matrix

| ID | Test Scenario | Result | HTTP | n8n Exec ID | Drill ID | Postgres State Transition | Cryptographic / Service Proof | Duration |
| :--- | :--- | :---: | :---: | :---: | :--- | :--- | :--- | :---: |
| S1 | Valid MinIO Backup Clean-Room Restore, Signed PDF & Mailpit Delivery | **PASS** | `200` | `58` (success) | `drill-prod-erp-pg-58` | status=awaiting_signoff, lock=GOVERNANCE, rto=0.211s/1.699s, cleaned=True | Mailpit ID=2J9ueUyrVoVwhoUwxgmktf (PDF=131782B, SIG=256B); Independent `openssl dgst -sha256 -verify` -> `Verified OK`; Orphans=0 | 1.85s |
| S2 | Corrupted Dump Failure Alert, Preserved Audit Row & Guaranteed Cleanup | **PASS** | `200` | `62` (success) | `drill-corrupted-erp-pg-62` | status=restore_failed, sha256_ok=True, restore_ok=False, cleaned=True | MockSink event=True, Mailpit alert=True, Error=`pg_restore failed (exit=1): pg_restore: error: could not read from input fi`, Orphans=0 | 1.28s |
| S3 | Simulated Slow Restore Triggers RTO_DRIFT Warning (>1.5x Baseline) | **PASS** | `200` | `66` (success) | `drill-prod-erp-pg-66` | status=rto_drift, elapsed=4.704s vs baseline=1.487s (ratio=3.163x) | MockSink rto_drift_warning=True, Mailpit Subject=`[Backup Drill RTO_DRIFT] prod-erp-pg: drill-prod-erp-pg-66`, Orphans=0 | 5.97s |
| S4 | Stale Canary Fails Sub-WF 1 Pre-Check (Sub-WF 2 Restore Skipped) | **PASS** | `200` | `70` (success) | `drill-stale-canary-pg-70` | status=precheck_failed, canary_fresh=False, age=4326.9m, cleanroom_db=None | restore_skipped=True, MockSink alert=True, Reason=`Canary stale: age 4326.9 min exceeds max 1440.0 min (generated_at=2026` | 0.85s |
| S5 | Stakeholder HITL Sign-Off Transitions Drill to `archived` | **PASS** | `200` | `73` (success) | `drill-prod-erp-pg-58` | restore_drills.status=archived; audit_signoffs=awaiting_signoff->archived (approved) | signoff_id=signoff-drill-prod-erp-pg-58-approved, reviewer=Jane Auditor, CISA, MockSink=True | 0.17s |
| S6 | Idempotency Dedup, 400/404 Validation Guards & Schema Integrity | **PASS** | `200` | `74` (success) | `drill-prod-erp-pg-58` | backup_targets=3 (unmutated), orphan_cleanroom_dbs=0 | dedup=True, bad_run=400, unknown_target=404, bad_signoff=400 | 0.71s |

---

## 2. Cryptographic & Clean-Room Hygiene Proofs

- **Independent OpenSSL Verification (`S1` email attachments downloaded from Mailpit API):** `openssl dgst -sha256 -verify audit_public.pem -signature audit.pdf.sig audit.pdf` → **`Verified OK`** (`PDF=131782 bytes`, `SIG=256 bytes`)
- **OpenSSL & PostgreSQL Client Versions:** `OpenSSL 3.0.22 25 Aug 2026 (Library: OpenSSL 3.0.22 25 Aug 2026)` | `pg_restore (PostgreSQL) 16.16 (Debian 16.16-1.pgdg12+1)`
- **Active Ephemeral Clean-Room Databases Remaining (`GET /cleanroom/status`):** **`0`** (`[]`)
- **Orphan Ephemeral Docker Containers Remaining:** **`0`**
- **Primary `proj02_backup` Schema Integrity:** Untouched (`backup_targets = 3` rows preserved across all restore drills)

---

## 3. Reproducibility

```bash
docker compose up -d --build --wait
bash scripts/generate_test_backup.sh
python tests/run_tests.py
```
