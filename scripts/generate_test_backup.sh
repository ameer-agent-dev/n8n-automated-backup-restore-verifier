#!/usr/bin/env bash
# ==============================================================================
# Project 02: Generate Real PostgreSQL Backup Fixtures in MinIO Object Lock
# Creates:
#   1. targets/prod-erp-pg/{latest.dump, canary.json, manifest.json}       (valid)
#   2. targets/corrupted-erp-pg/{corrupted.dump, canary.json, manifest.json} (corrupted dump, valid checksum)
#   3. targets/stale-canary-pg/{latest.dump, canary.json, manifest.json}   (72h stale canary)
# Zero secrets hardcoded; executes inside proj02-cleanroom-runner container.
# ==============================================================================
set -euo pipefail

RUNNER_CONTAINER="${PROJ02_RUNNER_CONTAINER:-proj02-cleanroom-runner}"
BUCKET="${MINIO_BACKUP_BUCKET:-backups-immutable}"

echo "[p02-fixtures] Generating real pg_dump + canary + manifest + corrupted fixtures in MinIO bucket '${BUCKET}'..."

docker exec -i -e FIXTURE_BUCKET="${BUCKET}" "${RUNNER_CONTAINER}" python3 - <<'PYEOF'
import datetime as dt
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

import boto3
import psycopg2
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

bucket = os.environ.get("FIXTURE_BUCKET", "backups-immutable")
pg_host = os.environ["CLEANROOM_PG_HOST"]
pg_port = int(os.environ.get("CLEANROOM_PG_PORT", "5432"))
pg_user = os.environ["CLEANROOM_PG_USER"]
pg_pass = os.environ["CLEANROOM_PG_PASSWORD"]
minio_url = os.environ["MINIO_ENDPOINT_URL"]
minio_user = os.environ["MINIO_ROOT_USER"]
minio_pass = os.environ["MINIO_ROOT_PASSWORD"]

src_db = "fixture_erp_src"

def pg_connect(db="postgres"):
    return psycopg2.connect(
        host=pg_host, port=pg_port, user=pg_user, password=pg_pass, dbname=db, connect_timeout=10
    )

s3 = boto3.client(
    "s3",
    endpoint_url=minio_url,
    aws_access_key_id=minio_user,
    aws_secret_access_key=minio_pass,
    region_name="us-east-1",
    config=BotoConfig(s3={"addressing_style": "path"}),
)

# Verify bucket exists (auto-create with Object Lock if missing)
try:
    lock_cfg = s3.get_object_lock_configuration(Bucket=bucket)
except ClientError as exc:
    err_code = exc.response.get("Error", {}).get("Code", "")
    if err_code in ("NoSuchBucket", "404", "NotFound"):
        print(f"[p02-fixtures] Bucket '{bucket}' missing; creating with ObjectLockEnabledForBucket=True...")
        s3.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
        lock_cfg = s3.get_object_lock_configuration(Bucket=bucket)
    else:
        raise
print(f"[p02-fixtures] MinIO bucket '{bucket}' ObjectLockConfiguration: {lock_cfg.get('ObjectLockConfiguration')}")

# 1. Create throwaway source DB, populate realistic schema & rows, dump with pg_dump -Fc, then drop
admin_conn = pg_connect("postgres")
admin_conn.autocommit = True
try:
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid();",
            (src_db,),
        )
        cur.execute(f'DROP DATABASE IF EXISTS "{src_db}";')
        cur.execute(f'CREATE DATABASE "{src_db}";')
finally:
    admin_conn.close()

try:
    src_conn = pg_connect(src_db)
    try:
        with src_conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE public.app_customers (
                    customer_id SERIAL PRIMARY KEY,
                    account_code TEXT NOT NULL UNIQUE,
                    company_name TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE public.app_orders (
                    order_id SERIAL PRIMARY KEY,
                    customer_id INT NOT NULL REFERENCES public.app_customers(customer_id),
                    order_ref TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    total_amount_usd NUMERIC(12,2) NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE public.app_audit_ledger (
                    entry_id SERIAL PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    amount_delta_usd NUMERIC(12,2) NOT NULL DEFAULT 0.00,
                    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
            """)
            customers = [
                ("ACME-001", "Acme Industrial Systems", "enterprise"),
                ("GLOB-002", "Globex Logistics Corp", "enterprise"),
                ("INITE-003", "Initech Financial Services", "midmarket"),
                ("SOYL-004", "Soylent Supply Chain LLC", "enterprise"),
                ("UMBR-005", "Umbrella BioLabs", "enterprise"),
                ("STARK-006", "Stark Grid Analytics", "enterprise"),
                ("WAYNE-007", "Wayne Harbor Freight", "midmarket"),
                ("HOOLI-008", "Hooli Cloud Infrastructure", "startup"),
            ]
            cur.executemany(
                "INSERT INTO public.app_customers (account_code, company_name, tier) VALUES (%s, %s, %s);",
                customers,
            )
            orders = [
                (1, "ORD-2026-1001", "SETTLED", "14500.00"),
                (2, "ORD-2026-1002", "SETTLED", "8250.50"),
                (3, "ORD-2026-1003", "SETTLED", "3900.00"),
                (4, "ORD-2026-1004", "SETTLED", "22100.75"),
                (5, "ORD-2026-1005", "PENDING", "4750.00"),
                (6, "ORD-2026-1006", "SETTLED", "19800.00"),
                (7, "ORD-2026-1007", "SETTLED", "6125.25"),
                (8, "ORD-2026-1008", "SETTLED", "1299.99"),
                (1, "ORD-2026-1009", "SETTLED", "9400.00"),
                (2, "ORD-2026-1010", "CANCELLED", "1500.00"),
                (3, "ORD-2026-1011", "SETTLED", "7340.00"),
                (4, "ORD-2026-1012", "SETTLED", "15600.40"),
                (5, "ORD-2026-1013", "SETTLED", "11200.00"),
                (6, "ORD-2026-1014", "PENDING", "3200.00"),
                (7, "ORD-2026-1015", "SETTLED", "5480.10"),
            ]
            cur.executemany(
                "INSERT INTO public.app_orders (customer_id, order_ref, status, total_amount_usd) VALUES (%s, %s, %s, %s);",
                orders,
            )
            ledger = [
                ("SETTLEMENT", "billing-engine", "14500.00"),
                ("SETTLEMENT", "billing-engine", "8250.50"),
                ("SETTLEMENT", "billing-engine", "3900.00"),
                ("SETTLEMENT", "billing-engine", "22100.75"),
                ("SETTLEMENT", "billing-engine", "19800.00"),
                ("SETTLEMENT", "billing-engine", "6125.25"),
                ("SETTLEMENT", "billing-engine", "1299.99"),
                ("SETTLEMENT", "billing-engine", "9400.00"),
                ("RECONCILIATION", "treasury-bot", "0.00"),
                ("AUDIT_SNAPSHOT", "compliance-cron", "0.00"),
            ]
            cur.executemany(
                "INSERT INTO public.app_audit_ledger (event_type, actor, amount_delta_usd) VALUES (%s, %s, %s);",
                ledger,
            )
        src_conn.commit()
    finally:
        src_conn.close()

    with tempfile.TemporaryDirectory(prefix="p02_gen_") as tdir:
        valid_dump_path = Path(tdir) / "latest.dump"
        pg_env = os.environ.copy()
        pg_env["PGPASSWORD"] = pg_pass
        subprocess.run(
            [
                "pg_dump",
                "-Fc",
                "--no-owner",
                "--no-acl",
                "-h", pg_host,
                "-p", str(pg_port),
                "-U", pg_user,
                "-d", src_db,
                "-f", str(valid_dump_path),
            ],
            env=pg_env,
            check=True,
            capture_output=True,
            text=True,
        )
        valid_bytes = valid_dump_path.read_bytes()
        valid_sha = hashlib.sha256(valid_bytes).hexdigest()

        # Construct genuinely corrupted PGDMP file (truncated header + garbled TOC/data stream)
        corrupted_bytes = valid_bytes[:96] + b"\xde\xad\xbe\xef" * 128 + b"CORRUPTED_TOC_STREAM_TRUNCATED"
        corrupted_sha = hashlib.sha256(corrupted_bytes).hexdigest()

        now_utc = dt.datetime.now(dt.timezone.utc)
        stale_utc = now_utc - dt.timedelta(hours=72)
        retain_until = now_utc + dt.timedelta(days=2)

        def put_locked(key: str, body: bytes, ctype: str):
            s3.put_object(
                Bucket=bucket,
                Key=key,
                Body=body,
                ContentType=ctype,
                ObjectLockMode="GOVERNANCE",
                ObjectLockRetainUntilDate=retain_until,
            )

        # Fixture 1: prod-erp-pg (valid dump + fresh canary + matching SHA-256 manifest)
        put_locked("targets/prod-erp-pg/latest.dump", valid_bytes, "application/octet-stream")
        put_locked(
            "targets/prod-erp-pg/canary.json",
            json.dumps({
                "target_key": "prod-erp-pg",
                "generated_at": now_utc.isoformat(),
                "source_db": "prod_erp",
                "status": "fresh",
            }, indent=2).encode("utf-8"),
            "application/json",
        )
        put_locked(
            "targets/prod-erp-pg/manifest.json",
            json.dumps({
                "target_key": "prod-erp-pg",
                "generated_at": now_utc.isoformat(),
                "objects": [
                    {
                        "key": "targets/prod-erp-pg/latest.dump",
                        "sha256": valid_sha,
                        "size_bytes": len(valid_bytes),
                    }
                ],
            }, indent=2).encode("utf-8"),
            "application/json",
        )

        # Fixture 2: corrupted-erp-pg (corrupted dump WITH matching manifest SHA-256 & fresh canary)
        put_locked("targets/corrupted-erp-pg/corrupted.dump", corrupted_bytes, "application/octet-stream")
        put_locked(
            "targets/corrupted-erp-pg/canary.json",
            json.dumps({
                "target_key": "corrupted-erp-pg",
                "generated_at": now_utc.isoformat(),
                "source_db": "prod_erp_corrupted_fixture",
                "status": "fresh",
            }, indent=2).encode("utf-8"),
            "application/json",
        )
        put_locked(
            "targets/corrupted-erp-pg/manifest.json",
            json.dumps({
                "target_key": "corrupted-erp-pg",
                "generated_at": now_utc.isoformat(),
                "objects": [
                    {
                        "key": "targets/corrupted-erp-pg/corrupted.dump",
                        "sha256": corrupted_sha,
                        "size_bytes": len(corrupted_bytes),
                    }
                ],
            }, indent=2).encode("utf-8"),
            "application/json",
        )

        # Fixture 3: stale-canary-pg (valid dump + manifest, 72h stale canary)
        put_locked("targets/stale-canary-pg/latest.dump", valid_bytes, "application/octet-stream")
        put_locked(
            "targets/stale-canary-pg/canary.json",
            json.dumps({
                "target_key": "stale-canary-pg",
                "generated_at": stale_utc.isoformat(),
                "source_db": "stale_canary_fixture",
                "status": "stale_72h",
            }, indent=2).encode("utf-8"),
            "application/json",
        )
        put_locked(
            "targets/stale-canary-pg/manifest.json",
            json.dumps({
                "target_key": "stale-canary-pg",
                "generated_at": now_utc.isoformat(),
                "objects": [
                    {
                        "key": "targets/stale-canary-pg/latest.dump",
                        "sha256": valid_sha,
                        "size_bytes": len(valid_bytes),
                    }
                ],
            }, indent=2).encode("utf-8"),
            "application/json",
        )

        head = s3.head_object(Bucket=bucket, Key="targets/prod-erp-pg/latest.dump")
        print(f"[p02-fixtures] prod-erp-pg/latest.dump     : {len(valid_bytes)} bytes, sha256={valid_sha[:16]}..., Lock={head.get('ObjectLockMode')}, RetainUntil={head.get('ObjectLockRetainUntilDate')}")
        print(f"[p02-fixtures] corrupted-erp-pg/corrupted  : {len(corrupted_bytes)} bytes, sha256={corrupted_sha[:16]}...")
        print(f"[p02-fixtures] stale-canary-pg/canary.json : generated_at={stale_utc.isoformat()} (72h old)")
finally:
    admin_conn = pg_connect("postgres")
    admin_conn.autocommit = True
    try:
        with admin_conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid();",
                (src_db,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{src_db}";')
    finally:
        admin_conn.close()

print("[p02-fixtures] Source fixture DB dropped cleanly. All MinIO fixtures ready.")
PYEOF
