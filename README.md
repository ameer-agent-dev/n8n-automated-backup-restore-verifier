<div align="center">

# n8n Automated Backup Restore Verifier

**Automated disaster recovery drills that restore offsite backups into an isolated clean-room container, run SQL checks, and sign PDF compliance reports.**

[![n8n](https://img.shields.io/badge/n8n-2.49.6-EA4B71?style=for-the-badge&logo=n8n&logoColor=white)](https://n8n.io/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16.8-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![MinIO](https://img.shields.io/badge/MinIO-Object%20Lock-C72E49?style=for-the-badge&logo=minio&logoColor=white)](https://min.io/)
[![Gotenberg](https://img.shields.io/badge/Gotenberg-8.17.3-0EA5E9?style=for-the-badge)](https://gotenberg.dev/)
[![Self-Hosted](https://img.shields.io/badge/$0%2Fmo-Self--Hosted-16A34A?style=for-the-badge)](docker-compose.yml)
[![MIT License](https://img.shields.io/badge/License-MIT-0F172A?style=for-the-badge)](LICENSE)

</div>

## The Problem It Solves

An untested backup is just a guess until you try to restore it during an outage. Sysadmins and SRE teams regularly talk about silent dump corruption, expired backup jobs, and audit requests for proof that offsite snapshots actually restore in [r/sysadmin: Evidence of offsite backup integrity between restore drills](https://www.reddit.com/r/sysadmin/comments/1x05hty/evidence_offsite_backup_integrity_between_restore/) and [r/sysadmin: Backup/restore testing methodology](https://www.reddit.com/r/sysadmin/comments/1qr3nqx/backuprestore_testing_methodology/).

This n8n workflow automates the full restore drill on a schedule. It checks S3 Object Lock retention, verifies canary freshness and SHA-256 manifests, restores the dump into a throwaway PostgreSQL container on an internal network, runs read-only row-count and smoke queries, measures restore time against your 30-day RTO baseline, and emails an OpenSSL-signed PDF audit packet.

## How It Works

```mermaid
flowchart TD
    A["Weekly Schedule or Manual Trigger"] --> B["Verify Object Lock, Canary Age, and SHA-256 Manifest"]
    B -->|"Precheck Failed"| F["Render Failure Evidence Packet and Alert"]
    B -->|"Precheck Passed"| C["Restore Dump into Throwaway Clean-Room Postgres"]
    C --> D["Run Read-Only Row Counts, Smoke SQL, and RTO Drift Check"]
    D --> E["Unconditionally Drop Throwaway Database and Temp Files"]
    E --> G["Render PDF via Gotenberg and Sign with OpenSSL RSA"]
    G --> H["Archive Packet to Immutable MinIO and Email Auditors"]
    H --> I["Capture Stakeholder Attestation via Form or Webhook"]
```

- **Pre-restore integrity checks:** Confirms S3 Object Lock governance/compliance retention, checks canary timestamp freshness, and validates SHA-256 checksums before downloading dumps.
- **Isolated clean-room restore:** Runs `pg_restore` into an ephemeral database on an internal-only Docker network with read-only SQL assertions and a 15-second statement timeout, then wipes all temporary state in a `finally` block.
- **RTO drift detection:** Compares restore duration against the rolling 30-day baseline in PostgreSQL and flags regressions above 1.5x automatically.
- **Tamper-evident audit packet:** Renders a compliance PDF via Gotenberg, creates a detached OpenSSL SHA-256 RSA signature, uploads the bundle to MinIO, and supports formal reviewer sign-off.

## Zero-Cost Stack ($0/month)

| Component | Tool / Image | Role |
| :--- | :--- | :--- |
| Workflow Engine | `docker.n8n.io/n8nio/n8n:2.49.6` | Schedules drills, handles sign-offs, and routes failure alerts |
| Audit Ledger | `postgres:16.8-alpine` | Stores drill history, 30-day RTO baselines, and attestations |
| Immutable Storage | `coollabsio/minio:RELEASE.2025-10-15T17-29-55Z` + `minio/mc` | Hosts Object Lock backup buckets and signed audit packets |
| Clean-Room Runner | `./cleanroom-runner` + isolated `postgres:16.8-alpine` | Executes `pg_restore`, read-only SQL checks, and OpenSSL signing |
| PDF & Email | `gotenberg/gotenberg:8.17.3` + `axllent/mailpit:v1.33.1` | Generates audit PDFs and delivers off-system email packets |

## Quickstart (5 Minutes on Localhost)

```bash
git clone https://github.com/ameer-agent-dev/n8n-automated-backup-restore-verifier.git
cd n8n-automated-backup-restore-verifier
cp .env.example .env
docker compose up -d --build
bash scripts/generate_test_backup.sh
```

Open `http://localhost:5678`, create a Personal API Key (`Settings -> n8n API`), set `N8N_API_KEY` in `.env`, and import all four linked workflows:

```bash
python3 scripts/import_and_link.py
```

Bind your `Postgres` and `SMTP` credentials in n8n, then trigger a live drill with `POST http://localhost:5678/webhook/p02/drill`.

## Included Workflows & Client Deployment

| Workflow File | Display Name | Trigger | Purpose |
| :--- | :--- | :--- | :--- |
| [`00_parent_restore_drill_controller.json`](workflows/00_parent_restore_drill_controller.json) | `[Backup Restore Verifier] 1. Restore Drill Controller` | Schedule / `POST /webhook/p02/drill` | Coordinates prechecks, clean-room restore, RTO check, and reporting |
| [`01_sub_immutability_canary_manifest_check.json`](workflows/01_sub_immutability_canary_manifest_check.json) | `[Backup Restore Verifier] 2. Immutability & Canary Precheck` | Sub-workflow | Validates S3 Object Lock, canary freshness, and SHA-256 manifest |
| [`02_sub_cleanroom_restore_assert.json`](workflows/02_sub_cleanroom_restore_assert.json) | `[Backup Restore Verifier] 3. Cleanroom Restore & SQL Assert` | Sub-workflow | Restores backup into throwaway DB and runs SQL assertions |
| [`03_sub_signed_evidence_hitl_signoff.json`](workflows/03_sub_signed_evidence_hitl_signoff.json) | `[Backup Restore Verifier] 4. Signed Audit Packet & Sign-Off` | Sub-workflow / Webhook / Form / Error Trigger | Renders signed PDF reports, emails auditors, and records sign-off |

For client production environments, point `SHARED_MINIO_URL` to AWS S3, Backblaze B2, or Wasabi with Object Lock enabled, set `AUDIT_FROM_EMAIL` and `AUDIT_TO_EMAIL` in `.env`, and bind a real SMTP relay. The clean-room database never shares a network with production hosts.

## Testing & License

Automated end-to-end verification lives in [`tests/run_tests.py`](tests/run_tests.py), with recorded drill outcomes in [`tests/TEST_REPORT.md`](tests/TEST_REPORT.md). Released under the [MIT License](LICENSE).
