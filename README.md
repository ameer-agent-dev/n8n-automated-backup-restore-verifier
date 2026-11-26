<div align="center">

# Auditor-Grade Offsite Backup Integrity & Clean-Room Restore-Drill Pipeline

**100% Deterministic, $0/Month Self-Hosted n8n Compliance Engine for MinIO Object Lock Verification, Isolated Ephemeral PostgreSQL Restores, 30-Day RTO Drift Detection & OpenSSL-Signed Gotenberg PDF Audit Packets**

<p>
  <img src="https://img.shields.io/badge/n8n-2.49.6_CE-EA4B71?style=for-the-badge&logo=n8n&logoColor=white" alt="n8n" />
  <img src="https://img.shields.io/badge/PostgreSQL-16.8-4169E1?style=for-the-badge&logo=postgresql&logoColor=white" alt="PostgreSQL" />
  <img src="https://img.shields.io/badge/MinIO-Object_Lock-C72E49?style=for-the-badge&logo=minio&logoColor=white" alt="MinIO" />
  <img src="https://img.shields.io/badge/Docker-Clean--Room_Isolation-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker" />
  <img src="https://img.shields.io/badge/OpenSSL-SHA--256_Detached_Sig-721412?style=for-the-badge&logo=openssl&logoColor=white" alt="OpenSSL" />
  <img src="https://img.shields.io/badge/Gotenberg-8.17.3_PDF-1E293B?style=for-the-badge&logo=adobeacrobatreader&logoColor=white" alt="Gotenberg" />
</p>

<p>
  <img src="https://img.shields.io/badge/Monthly_Cost-$0%2Fmonth-15803D?style=flat-square" alt="$0/month" />
  <img src="https://img.shields.io/badge/LLM_Required-None_(100%25_Deterministic)-0F766E?style=flat-square" alt="Zero LLM" />
  <img src="https://img.shields.io/badge/Tests-6%2F6_Live_E2E_Passed-15803D?style=flat-square" alt="6/6 Passed" />
  <img src="https://img.shields.io/badge/Schema-proj02__backup-334155?style=flat-square" alt="Postgres Schema" />
</p>

</div>

---

## 1. Real-World Problem & 2025–2026 Industry Evidence

Green backup job logs and passing SHA-256 checksums **do not prove a database can actually boot from an offsite backup**, nor do they detect when Recovery Time Objective (RTO) silently degrades from 4 minutes to 40 minutes as tables grow. Across production sysadmin communities in 2025–2026, operators repeatedly documented this exact compliance and disaster-recovery blind spot:

- **Offsite Backup Integrity Between Restore Drills:** [r/sysadmin — Evidence of offsite backup integrity between restore drills](https://www.reddit.com/r/sysadmin/comments/1x05hty/evidence_offsite_backup_integrity_between_restore/)
- **Restore Testing Methodology & Verification Gaps:** [r/sysadmin — Backup/restore testing methodology](https://www.reddit.com/r/sysadmin/comments/1qr3nqx/backuprestore_testing_methodology/)
- **DR Plan Validation & Auditor Sign-Off:** [r/sysadmin — Testing backups / DR plan](https://www.reddit.com/r/sysadmin/comments/1p2svy3/testing_backupsdr_plan/)

### Novelty Gap vs. Existing `n8n.io/workflows` Templates

| Existing `n8n.io/workflows` Template | What It Does | Critical Gaps Solved by This Pipeline |
| :--- | :--- | :--- |
| **#9873** | Triggers basic database dumps on a schedule | Zero offsite immutability checks, zero restore testing, zero cryptographic signing |
| **#7419** | Checks backup file existence / file sizes | Easily fooled by truncated or corrupted `pg_dump` files with valid sizes/checksums |
| **#9156** | Copies dumps to cloud storage | No isolated clean-room `pg_restore`, no SQL row-count assertions, no 30-day RTO drift math, no OpenSSL-signed PDF audit packet or HITL sign-off |

This project closes all of those gaps using a **100% deterministic, zero-LLM, $0/month** nested n8n architecture engineered for SOC 2 Type II, ISO 27001, and HIPAA disaster-recovery audits.

---

## 2. Architecture & State Machine

### Nested Workflow & Clean-Room Infrastructure Topology

```mermaid
flowchart TD
    TRIG["Nightly Schedule (02:00 UTC) or POST /webhook/p02/run"] --> P0["Parent: Orchestrate Cleanroom Backup Restore Drill"]
    P0 -->|"Validate + Idempotency CTE"| PG[("PostgreSQL 16.8: proj02_backup Ledger")]
    P0 -->|"1. Execute Sub-WF 1"| S1["Sub-WF 1: Verify Immutability, Canary & SHA-256 Manifest"]
    S1 -->|"S3 HEAD + Object Lock + Canary + SHA-256"| RUN["Clean-Room Runner (:8102): pg_restore 16 + OpenSSL 3.0 + boto3"]
    RUN <-->|"Object Lock GOVERNANCE"| MINIO[("MinIO S3: backups-immutable")]
    S1 -->|"Pre-Check Failed (Skip Restore)"| S3F["Sub-WF 3: Failure PDF + Alert"]
    S1 -->|"Pre-Check Passed"| S2["Sub-WF 2: Execute Cleanroom Restore & SQL Assertions"]
    S2 -->|"Create Throwaway DB, pg_restore, Read-Only SQL, DROP DB"| RUN
    RUN <-->|"Air-Gapped Internal Net: proj02_cleanroom_net"| CRPG[("Isolated Clean-Room PG: proj02-cleanroom-pg")]
    S2 -->|"Compare RTO vs 30-Day AVG (>1.5x => RTO_DRIFT)"| P0
    P0 -->|"3. Execute Sub-WF 3"| S3["Sub-WF 3: Signed Evidence, HITL Sign-Off & Error Cleanup"]
    S3 -->|"HTML to PDF"| GOT["Gotenberg 8.17.3 (:3000)"]
    S3 -->|"openssl dgst -sha256 -sign"| RUN
    S3 -->|"Attach PDF + .sig"| SMTP["Mailpit SMTP (:1025 / :8025)"]
    S3 -->|"Webhook Alert"| SINK["Local Mock Sink (:8091/webhook/p02)"]
    HITL["POST /webhook/p02/signoff or /form/p02/signoff-form"] --> S3
    ERR["n8n Error Trigger"] -->|"POST /cleanroom/cleanup"| RUN
```

### Drill Lifecycle State Machine (`proj02_backup.restore_drills`)

```mermaid
stateDiagram-v2
    [*] --> queued: "Webhook or Schedule Trigger (Idempotent CTE)"
    queued --> precheck_passed: "Sub-WF 1 PASS (Object Lock + Canary + SHA-256)"
    queued --> precheck_failed: "Sub-WF 1 FAIL (Stale or Missing Canary / Hash Mismatch)"
    precheck_passed --> restored: "Sub-WF 2 PASS (pg_restore + SQL Assertions, RTO <= 1.5x)"
    precheck_passed --> rto_drift: "Sub-WF 2 PASS but RTO > 1.5x 30-Day Baseline"
    precheck_passed --> restore_failed: "Sub-WF 2 FAIL (Corrupted Dump / SQL Assertion Fail)"
    restored --> awaiting_signoff: "Sub-WF 3 PDF + OpenSSL .sig + Mailpit Delivered"
    awaiting_signoff --> archived: "HITL Sign-Off (approved / exception_accepted)"
    rto_drift --> archived: "HITL Sign-Off (exception_accepted / approved)"
    awaiting_signoff --> rejected: "HITL Sign-Off (rejected)"
    queued --> error_cleaned: "Error Trigger -> Unconditional /cleanroom/cleanup"
    precheck_passed --> error_cleaned: "Error Trigger -> Unconditional /cleanroom/cleanup"
    precheck_failed --> [*]: "Failure Audit Packet Preserved"
    restore_failed --> [*]: "Failure Audit Packet Preserved"
    archived --> [*]: "Immutable Compliance Record"
```

---

## 3. $0/Month Bill of Materials

| Component | Open-Source Image (Pinned Tag) | Role | Monthly Cost |
| :--- | :--- | :--- | :---: |
| **Workflow Engine** | `docker.n8n.io/n8nio/n8n:2.49.6` | Nested 4-workflow orchestration, Webhook/Form HITL, Error Trigger | `$0.00` |
| **Audit Ledger DB** | `postgres:16.8-alpine` (`shared-postgres`) | Isolated `proj02_backup` schema (`backup_targets`, `restore_drills`, `rto_baselines`, `audit_signoffs`) | `$0.00` |
| **Clean-Room DB** | `postgres:16.8-alpine` (`proj02-cleanroom-pg`) | Air-gapped internal-only target for throwaway `cr_*` restores (zero host port) | `$0.00` |
| **Clean-Room Runner** | `n8n-proj02-cleanroom-runner:1.0.0` (`python:3.12.9-slim-bookworm`) | `pg_restore 16.16`, `psql 16`, `OpenSSL 3.0.22`, `boto3` S3 Object Lock & signing API (`:8102`) | `$0.00` |
| **Immutable Object Store** | `coollabsio/minio:RELEASE.2025-10-15T17-29-55Z` | S3-compatible `backups-immutable` bucket with `GOVERNANCE` Object Lock | `$0.00` |
| **PDF Renderer** | `gotenberg/gotenberg:8.17.3` | Deterministic Chromium HTML-to-PDF rendering for auditor packets | `$0.00` |
| **Off-System Email** | `axllent/mailpit:v1.33.1` | Local SMTP capture + REST API verifying attached PDF + `.sig` delivery | `$0.00` |
| **Alert Webhook Sink** | `n8n-shared-mock-sink:1.0.0` | Local notification sink replacing paid alerting SaaS (`:8091/webhook/p02`) | `$0.00` |
| **LLM / Paid APIs** | **None (Strictly Omitted)** | 100% deterministic compliance evidence | `$0.00` |
| **Total** | | | **`$0.00/mo`** |

---

## 4. Live Published & Exported n8n Workflows (`workflows/`)

All 4 workflows are deployed, linked by real sub-workflow IDs, wired with `errorWorkflow: nJN1Pv51aiaPjy79`, published (`active: true`), and exported verbatim into `workflows/`:

| Export File | Workflow Name | Live n8n ID | Active | Trigger(s) |
| :--- | :--- | :---: | :---: | :--- |
| [`workflows/00_parent_restore_drill_controller.json`](workflows/00_parent_restore_drill_controller.json) | `Orchestrate Cleanroom Backup Restore Drill` | `Nd4WsNFg1bHRM9wB` | `true` | Schedule (`02:00 UTC`) + `POST /webhook/p02/run` |
| [`workflows/01_sub_immutability_canary_manifest_check.json`](workflows/01_sub_immutability_canary_manifest_check.json) | `Verify Immutability Canary and Manifest` | `LwqzJpUE9MBhXbRC` | `true` | Execute Workflow Trigger |
| [`workflows/02_sub_cleanroom_restore_assert.json`](workflows/02_sub_cleanroom_restore_assert.json) | `Execute Cleanroom Restore and SQL Assertions` | `GudithMjTqsF8u9v` | `true` | Execute Workflow Trigger |
| [`workflows/03_sub_signed_evidence_hitl_signoff.json`](workflows/03_sub_signed_evidence_hitl_signoff.json) | `Generate Signed Evidence and HITL Signoff` | `nJN1Pv51aiaPjy79` | `true` | Execute Workflow + `POST /webhook/p02/signoff` + Form (`/form/p02/signoff-form`) + Error Trigger |

---

## 5. 5-Minute Localhost Quickstart

### Prerequisites
- Shared Stage 0 Docker stack running on external bridge network `n8n_shared_infra` (`shared-n8n`, `shared-postgres`, `shared-minio`, `shared-gotenberg`, `shared-mailpit`, `shared-mock-sink`).
- Docker Engine & Docker Compose v2+, Python 3.10+ (100% stdlib — zero `pip install` needed for `tests/run_tests.py`).

### Setup & Run

```bash
# 1. Configure local environment (never commit .env!)
cp .env.example .env

# 2. Apply isolated PostgreSQL schema and seed targets + 30-day RTO baseline samples
docker exec -i shared-postgres psql -U n8n_admin -d n8n_portfolio < sql/schema.sql
docker exec -i shared-postgres psql -U n8n_admin -d n8n_portfolio < sql/seed_test_data.sql

# 3. Boot isolated clean-room Postgres + clean-room runner sidecar (:8102)
docker compose up -d --build --wait

# 4. Generate real pg_dump, fresh canary, SHA-256 manifest, corrupted dump, and 72h stale canary in MinIO
bash scripts/generate_test_backup.sh

# 5. Trigger a live clean-room backup restore drill
curl -X POST http://localhost:5678/webhook/p02/run \
  -H "Content-Type: application/json" \
  -d '{"target_key": "prod-erp-pg"}'

# 6. Run full automated 6-scenario end-to-end verification suite
python tests/run_tests.py
```

### Independent OpenSSL Signature Verification

Download `audit_report.pdf`, `audit_report.pdf.sig`, and `audit_public.pem` from MinIO `backups-immutable/audit-packets/<drill_id>/` (or directly from the Mailpit email attachments at `http://localhost:8025`) and verify offline:

```bash
curl -fsS http://localhost:8102/crypto/public-key -o audit_public.pem
openssl dgst -sha256 -verify audit_public.pem -signature audit_report.pdf.sig audit_report.pdf
# Output: Verified OK
```

---

## 6. Verified Live Test Matrix (`6/6 PASSED`)

Executed end-to-end against live `http://localhost:5678/webhook/p02/*`, real PostgreSQL (`proj02_backup`), real MinIO Object Lock (`backups-immutable`), real Gotenberg (`:3000`), real Mailpit SMTP/API (`:8025`), and real `openssl dgst -sha256 -verify`. Full execution details, durations, and cryptographic proofs are documented in [**`tests/TEST_REPORT.md`**](tests/TEST_REPORT.md).

| ID | Scenario | Status | HTTP | Live n8n Exec ID | Postgres Transition & Proof |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **S1** | Valid MinIO backup clean-room restore + SQL assertions + OpenSSL-signed Gotenberg PDF + Mailpit email | **PASS** | `200` | `58` | `awaiting_signoff`, `GOVERNANCE` lock, RTO `0.211s` vs `1.699s` baseline, Mailpit `2J9ueUyrVoVwhoUwxgmktf` (PDF `131,782B` + `.sig` `256B`), independent `openssl dgst -sha256 -verify` → **`Verified OK`**, `0` orphans |
| **S2** | Corrupted dump (valid checksum) triggers restore failure alert, preserves audit row & guarantees cleanup | **PASS** | `200` | `62` | `restore_failed` preserved (`sha256_ok=True`, `restore_ok=False`, `pg_restore exit=1`), Mailpit + MockSink alerts delivered, `cleaned=True`, `0` orphans |
| **S3** | Simulated slow restore (`4.5s` controlled delay) triggers `RTO_DRIFT` warning (>1.5x 30-day baseline) | **PASS** | `200` | `66` | `rto_drift` (`4.704s` vs `1.487s` baseline = **`3.163x`**), `[Backup Drill RTO_DRIFT]` Mailpit email + `rto_drift_warning` MockSink alert, `0` orphans |
| **S4** | Stale canary (`72h` old) fails Sub-WF 1 pre-check before clean-room restore runs | **PASS** | `200` | `70` | `precheck_failed` (`canary_age=4326.9m > 1440m`), `restore_skipped=True`, `cleanroom_db_name=NULL` (Sub-WF 2 never ran), failure alert delivered |
| **S5** | Stakeholder HITL sign-off via `POST /webhook/p02/signoff` transitions drill to `archived` | **PASS** | `200` | `73` | `restore_drills.status`: `awaiting_signoff` → **`archived`**; immutable row recorded in `proj02_backup.audit_signoffs` (`signoff-drill-prod-erp-pg-58-approved`) |
| **S6** | Idempotency dedup retry + 400/404 validation guards + zero-orphan & schema integrity check | **PASS** | `200` | `74` | `duplicate=True` on retry, `400` on malformed `/run` & `/signoff`, `404` on unknown target, `0` orphan DBs/containers, `backup_targets=3` unmutated |

---

## 7. Future-Proofing & Security Checklist

- [x] **Zero Hardcoded Secrets:** All DB/SMTP credentials bound via n8n encrypted credentials (`cred_shared_postgres_01`, `cred_shared_smtp_01`) and runtime environment variables; `.gitignore` excludes `.env`, `.shared.env`, `*.key`, `*.pem`, `*.sig`, `*.pdf`, and `*.dump`.
- [x] **Ephemeral Signing Key Isolation:** RSA-2048 OpenSSL private key is generated inside a container-only Docker volume (`proj02_signing_keys`, mode `0600`) and never written to the Git workspace.
- [x] **Air-Gapped Clean-Room Network:** `proj02-cleanroom-pg` runs on an `internal: true` Docker network (`proj02_cleanroom_net`) with zero host port exposure; restores NEVER touch `shared-postgres` or `proj02_backup`.
- [x] **Read-Only SQL Assertions & Parameterized Queries:** Every n8n Postgres query uses `$1, $2...` `queryReplacement` arrays; clean-room SQL assertions execute inside PostgreSQL `READ ONLY` transactions with table identifier allow-list regex validation.
- [x] **Unconditional Orphan Cleanup:** `finally:` block inside `proj02-cleanroom-runner` drops throwaway `cr_*` databases and `/tmp/cr_*` directories on both success and failure, backed by a dedicated n8n `Error Trigger` (`nJN1Pv51aiaPjy79`) calling `POST /cleanroom/cleanup`.
- [x] **Idempotency & Immutable Audit Trail:** `ON CONFLICT (idempotency_key) DO NOTHING` prevents duplicate runs; every failed attempt and rerun is preserved permanently in `proj02_backup.restore_drills` and rendered into subsequent PDF audit packets.
- [x] **Pinned Docker Tags Only:** Zero `:latest` tags anywhere in `docker-compose.yml` or `cleanroom-runner/Dockerfile`.
- [x] **Monetary Precision:** All currency columns (`downtime_cost_per_hour_usd`, fixture `total_amount_usd`) strictly use `NUMERIC(12,2)`.
