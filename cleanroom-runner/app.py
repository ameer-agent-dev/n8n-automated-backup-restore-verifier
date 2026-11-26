import base64
import datetime as dt
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import boto3
import psycopg2
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

MINIO_ENDPOINT_URL = os.environ.get("MINIO_ENDPOINT_URL", "http://minio:9000")
MINIO_ACCESS_KEY = os.environ.get("MINIO_ROOT_USER", "minioadmin")
MINIO_SECRET_KEY = os.environ.get("MINIO_ROOT_PASSWORD", "")
MINIO_BACKUP_BUCKET = os.environ.get("MINIO_BACKUP_BUCKET", "backups-immutable")
CLEANROOM_PG_HOST = os.environ.get("CLEANROOM_PG_HOST", "proj02-cleanroom-pg")
CLEANROOM_PG_PORT = int(os.environ.get("CLEANROOM_PG_PORT", "5432"))
CLEANROOM_PG_USER = os.environ.get("CLEANROOM_PG_USER", "cleanroom_admin")
CLEANROOM_PG_PASSWORD = os.environ.get("CLEANROOM_PG_PASSWORD", "")
AUDIT_KEY_DIR = Path(os.environ.get("AUDIT_KEY_DIR", "/var/lib/proj02-keys"))
PRIVATE_KEY_PATH = AUDIT_KEY_DIR / "audit_private.pem"
PUBLIC_KEY_PATH = AUDIT_KEY_DIR / "audit_public.pem"

SAFE_TABLE_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*(\.[a-zA-Z_][a-zA-Z0-9_]*)?$")
SAFE_DB_RE = re.compile(r"^cr_[a-z0-9_]{6,45}$")
FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY)\b",
    re.IGNORECASE,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_signing_keypair()
    yield


app = FastAPI(
    title="Clean-Room Backup Restore & OpenSSL Audit Runner",
    version="1.0.0",
    lifespan=lifespan,
)


def _s3_client():
    return boto3.client(
        "s3",
        endpoint_url=MINIO_ENDPOINT_URL,
        aws_access_key_id=MINIO_ACCESS_KEY,
        aws_secret_access_key=MINIO_SECRET_KEY,
        region_name="us-east-1",
        config=BotoConfig(s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
    )


def _pg_connect(dbname: str = "postgres", readonly: bool = False):
    kwargs: dict[str, Any] = {
        "host": CLEANROOM_PG_HOST,
        "port": CLEANROOM_PG_PORT,
        "user": CLEANROOM_PG_USER,
        "password": CLEANROOM_PG_PASSWORD,
        "dbname": dbname,
        "connect_timeout": 10,
    }
    if readonly:
        kwargs["options"] = "-c statement_timeout=15000"
    conn = psycopg2.connect(**kwargs)
    if readonly:
        conn.set_session(readonly=True, autocommit=False)
    return conn


def ensure_signing_keypair() -> tuple[Path, Path, str]:
    AUDIT_KEY_DIR.mkdir(parents=True, exist_ok=True)
    if not PRIVATE_KEY_PATH.exists() or not PUBLIC_KEY_PATH.exists():
        subprocess.run(
            [
                "openssl",
                "genpkey",
                "-algorithm",
                "RSA",
                "-pkeyopt",
                "rsa_keygen_bits:2048",
                "-out",
                str(PRIVATE_KEY_PATH),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        os.chmod(PRIVATE_KEY_PATH, 0o600)
        subprocess.run(
            [
                "openssl",
                "pkey",
                "-in",
                str(PRIVATE_KEY_PATH),
                "-pubout",
                "-out",
                str(PUBLIC_KEY_PATH),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    pub_bytes = PUBLIC_KEY_PATH.read_bytes()
    fingerprint = hashlib.sha256(pub_bytes).hexdigest()
    return PRIVATE_KEY_PATH, PUBLIC_KEY_PATH, fingerprint


def _list_cleanroom_dbs() -> list[str]:
    conn = _pg_connect("postgres")
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                "SELECT datname FROM pg_database WHERE datname LIKE 'cr_%' ORDER BY datname;"
            )
            return [row[0] for row in cur.fetchall()]
    finally:
        conn.close()


def _drop_cleanroom_db(db_name: str) -> bool:
    if not SAFE_DB_RE.match(db_name):
        raise ValueError(f"Refusing to drop non-cleanroom database name: {db_name}")
    conn = _pg_connect("postgres")
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid();",
                (db_name,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{db_name}";')
        return True
    finally:
        conn.close()


class PrecheckRequest(BaseModel):
    bucket: str = MINIO_BACKUP_BUCKET
    object_key: str
    canary_key: str
    manifest_key: str
    max_canary_age_hours: float = 24.0
    required_lock_mode: str = "GOVERNANCE"


class CleanroomRestoreRequest(BaseModel):
    drill_id: str
    bucket: str = MINIO_BACKUP_BUCKET
    object_key: str
    expected_tables: dict[str, dict[str, int]] | str = Field(default_factory=dict)
    smoke_query: str = "SELECT 1 AS ok"
    simulated_delay_seconds: float = 0.0


@app.get("/health")
def health() -> dict[str, Any]:
    _, _, fingerprint = ensure_signing_keypair()
    openssl_ver = subprocess.run(
        ["openssl", "version"], check=True, capture_output=True, text=True
    ).stdout.strip()
    pg_restore_ver = subprocess.run(
        ["pg_restore", "--version"], check=True, capture_output=True, text=True
    ).stdout.strip()
    active_dbs = _list_cleanroom_dbs()
    minio_ok = False
    try:
        _s3_client().head_bucket(Bucket=MINIO_BACKUP_BUCKET)
        minio_ok = True
    except Exception:
        minio_ok = False
    return {
        "status": "ok",
        "service": "proj02-cleanroom-runner",
        "port": 8102,
        "cleanroom_pg": "healthy",
        "minio_backups_bucket": "reachable" if minio_ok else "unreachable",
        "minio_bucket_name": MINIO_BACKUP_BUCKET,
        "openssl_version": openssl_ver,
        "pg_restore_version": pg_restore_ver,
        "public_key_sha256": fingerprint,
        "active_cleanroom_dbs": len(active_dbs),
    }


@app.get("/crypto/public-key", response_class=PlainTextResponse)
def get_public_key() -> str:
    _, pub_path, _ = ensure_signing_keypair()
    return pub_path.read_text(encoding="utf-8")


@app.get("/cleanroom/status")
def cleanroom_status() -> dict[str, Any]:
    dbs = _list_cleanroom_dbs()
    tmp_dirs = sorted(glob.glob("/tmp/cr_*"))
    return {
        "active_cleanroom_dbs": dbs,
        "count": len(dbs),
        "temp_dirs": tmp_dirs,
    }


@app.post("/cleanroom/cleanup")
def cleanroom_cleanup() -> dict[str, Any]:
    dbs = _list_cleanroom_dbs()
    cleaned_dbs: list[str] = []
    for db in dbs:
        if SAFE_DB_RE.match(db):
            _drop_cleanroom_db(db)
            cleaned_dbs.append(db)
    cleaned_dirs: list[str] = []
    for path in glob.glob("/tmp/cr_*"):
        shutil.rmtree(path, ignore_errors=True)
        cleaned_dirs.append(path)
    remaining = _list_cleanroom_dbs()
    return {
        "ok": True,
        "cleaned_dbs": cleaned_dbs,
        "cleaned_dirs": cleaned_dirs,
        "remaining_cleanroom_dbs": len(remaining),
    }


@app.post("/verify/precheck")
def verify_precheck(req: PrecheckRequest) -> dict[str, Any]:
    s3 = _s3_client()
    failure_reasons: list[str] = []

    # 1. S3 HEAD + Object Lock / Retention Verification
    immutability_verified = False
    object_lock_mode: str | None = None
    retain_until_iso: str = ""
    version_id: str | None = None
    content_length: int = 0
    bucket_lock_enabled = False
    object_exists = False

    try:
        lock_cfg = s3.get_object_lock_configuration(Bucket=req.bucket)
        bucket_lock_enabled = (
            lock_cfg.get("ObjectLockConfiguration", {}).get("ObjectLockEnabled") == "Enabled"
        )
    except ClientError as exc:
        failure_reasons.append(f"Bucket Object Lock check failed: {exc.response['Error'].get('Code')}")

    try:
        head = s3.head_object(Bucket=req.bucket, Key=req.object_key)
        object_exists = True
        object_lock_mode = head.get("ObjectLockMode")
        retain_dt = head.get("ObjectLockRetainUntilDate")
        version_id = head.get("VersionId")
        content_length = int(head.get("ContentLength", 0))
        if retain_dt is not None:
            if retain_dt.tzinfo is None:
                retain_dt = retain_dt.replace(tzinfo=dt.timezone.utc)
            retain_until_iso = retain_dt.astimezone(dt.timezone.utc).isoformat()
            retention_in_future = retain_dt > dt.datetime.now(dt.timezone.utc)
        else:
            retention_in_future = False

        mode_matches = (
            object_lock_mode in ("GOVERNANCE", "COMPLIANCE")
            and (not req.required_lock_mode or object_lock_mode == req.required_lock_mode)
        )
        immutability_verified = bool(
            bucket_lock_enabled and mode_matches and retention_in_future
        )
        if not immutability_verified:
            failure_reasons.append(
                f"Object Lock immutability failed (bucket_lock={bucket_lock_enabled}, "
                f"mode={object_lock_mode}, required={req.required_lock_mode}, "
                f"retain_until={retain_until_iso or 'missing'})"
            )
    except ClientError as exc:
        code = exc.response["Error"].get("Code", "Unknown")
        failure_reasons.append(f"Backup object HEAD failed ({req.object_key}): {code}")

    # 2. Canary File Freshness Check
    canary_exists = False
    canary_fresh = False
    canary_age_minutes: float | None = None
    canary_generated_at: str | None = None

    try:
        canary_obj = s3.get_object(Bucket=req.bucket, Key=req.canary_key)
        canary_exists = True
        canary_data = json.loads(canary_obj["Body"].read().decode("utf-8"))
        ts_str = canary_data.get("generated_at")
        if ts_str:
            gen_dt = dt.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        else:
            gen_dt = canary_obj["LastModified"]
        if gen_dt.tzinfo is None:
            gen_dt = gen_dt.replace(tzinfo=dt.timezone.utc)
        canary_generated_at = gen_dt.astimezone(dt.timezone.utc).isoformat()
        age_sec = (dt.datetime.now(dt.timezone.utc) - gen_dt).total_seconds()
        canary_age_minutes = round(max(age_sec, 0.0) / 60.0, 2)
        max_minutes = float(req.max_canary_age_hours) * 60.0
        canary_fresh = canary_age_minutes <= max_minutes
        if not canary_fresh:
            failure_reasons.append(
                f"Canary stale: age {canary_age_minutes} min exceeds max {max_minutes:.1f} min "
                f"(generated_at={canary_generated_at})"
            )
    except ClientError as exc:
        code = exc.response["Error"].get("Code", "Unknown")
        failure_reasons.append(f"Canary object missing/unreadable ({req.canary_key}): {code}")
    except Exception as exc:
        failure_reasons.append(f"Canary parse error ({req.canary_key}): {exc}")

    # 3. SHA-256 Manifest Verification on Sampled Backup Object
    manifest_exists = False
    manifest_sha256_verified = False
    expected_sha256: str | None = None
    computed_sha256: str | None = None
    checked_objects: list[dict[str, Any]] = []

    try:
        manifest_obj = s3.get_object(Bucket=req.bucket, Key=req.manifest_key)
        manifest_exists = True
        manifest_data = json.loads(manifest_obj["Body"].read().decode("utf-8"))
        manifest_entries = manifest_data.get("objects", [])
        if not manifest_entries:
            failure_reasons.append("Manifest contains no object entries")
        else:
            all_match = True
            for entry in manifest_entries:
                key = entry.get("key")
                exp_hash = (entry.get("sha256") or "").lower().strip()
                obj = s3.get_object(Bucket=req.bucket, Key=key)
                h = hashlib.sha256()
                body = obj["Body"]
                while True:
                    chunk = body.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
                actual_hash = h.hexdigest()
                matched = actual_hash == exp_hash
                if key == req.object_key:
                    expected_sha256 = exp_hash
                    computed_sha256 = actual_hash
                checked_objects.append(
                    {
                        "key": key,
                        "expected_sha256": exp_hash,
                        "computed_sha256": actual_hash,
                        "matched": matched,
                    }
                )
                if not matched:
                    all_match = False
                    failure_reasons.append(
                        f"SHA-256 mismatch on {key}: expected {exp_hash[:12]}..., got {actual_hash[:12]}..."
                    )
            manifest_sha256_verified = all_match
    except ClientError as exc:
        code = exc.response["Error"].get("Code", "Unknown")
        failure_reasons.append(f"Manifest object missing/unreadable ({req.manifest_key}): {code}")
    except Exception as exc:
        failure_reasons.append(f"Manifest verification error: {exc}")

    precheck_passed = bool(
        object_exists and immutability_verified and canary_fresh and manifest_sha256_verified
    )
    return {
        "precheck_passed": precheck_passed,
        "bucket": req.bucket,
        "object_key": req.object_key,
        "object_exists": object_exists,
        "bucket_lock_enabled": bucket_lock_enabled,
        "immutability_verified": immutability_verified,
        "object_lock_mode": object_lock_mode or "",
        "retain_until": retain_until_iso,
        "version_id": version_id or "",
        "content_length": content_length,
        "canary_exists": canary_exists,
        "canary_fresh": canary_fresh,
        "canary_age_minutes": canary_age_minutes if canary_age_minutes is not None else -1.0,
        "canary_generated_at": canary_generated_at or "",
        "manifest_exists": manifest_exists,
        "manifest_sha256_verified": manifest_sha256_verified,
        "expected_sha256": expected_sha256 or "",
        "computed_sha256": computed_sha256 or "",
        "checked_objects": checked_objects,
        "failure_reasons": failure_reasons,
        "error_message": "; ".join(failure_reasons),
    }


@app.post("/cleanroom/restore")
def cleanroom_restore(req: CleanroomRestoreRequest) -> dict[str, Any]:
    if isinstance(req.expected_tables, str):
        try:
            expected_tables = json.loads(req.expected_tables) if req.expected_tables.strip() else {}
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid expected_tables JSON: {exc}")
    else:
        expected_tables = req.expected_tables

    delay = max(0.0, min(float(req.simulated_delay_seconds or 0.0), 30.0))
    slug = re.sub(r"[^a-z0-9]+", "_", req.drill_id.lower()).strip("_")[:18] or "drill"
    cleanroom_db_name = f"cr_{slug}_{uuid.uuid4().hex[:8]}"
    tmp_dir = Path(f"/tmp/{cleanroom_db_name}")
    dump_path = tmp_dir / "backup.dump"

    restore_success = False
    sql_assertions_passed = False
    restore_elapsed_seconds = 0.0
    error_message = ""
    table_results: list[dict[str, Any]] = []
    smoke_result: dict[str, Any] = {"executed": False, "passed": False}
    restore_tool = "pg_restore"
    stderr_tail = ""
    cleanroom_cleaned = False
    orphan_dbs_remaining = -1

    try:
        tmp_dir.mkdir(parents=True, exist_ok=True)

        # 1. Create throwaway cleanroom database inside isolated proj02-cleanroom-pg
        admin_conn = _pg_connect("postgres")
        try:
            admin_conn.autocommit = True
            with admin_conn.cursor() as cur:
                cur.execute(f'CREATE DATABASE "{cleanroom_db_name}";')
        finally:
            admin_conn.close()

        # 2. Download backup dump from MinIO
        s3 = _s3_client()
        s3.download_file(req.bucket, req.object_key, str(dump_path))

        # 3. Detect dump format & run real pg_restore or psql
        magic = dump_path.read_bytes()[:5]
        pg_env = os.environ.copy()
        pg_env["PGPASSWORD"] = CLEANROOM_PG_PASSWORD

        t0 = time.perf_counter()
        if magic == b"PGDMP":
            restore_tool = "pg_restore"
            cmd = [
                "pg_restore",
                "--no-owner",
                "--no-acl",
                "--exit-on-error",
                "-h",
                CLEANROOM_PG_HOST,
                "-p",
                str(CLEANROOM_PG_PORT),
                "-U",
                CLEANROOM_PG_USER,
                "-d",
                cleanroom_db_name,
                str(dump_path),
            ]
        else:
            restore_tool = "psql"
            cmd = [
                "psql",
                "-v",
                "ON_ERROR_STOP=1",
                "-h",
                CLEANROOM_PG_HOST,
                "-p",
                str(CLEANROOM_PG_PORT),
                "-U",
                CLEANROOM_PG_USER,
                "-d",
                cleanroom_db_name,
                "-f",
                str(dump_path),
            ]

        proc = subprocess.run(
            cmd,
            env=pg_env,
            capture_output=True,
            text=True,
            timeout=120,
        )

        # Controlled deterministic test delay inside RTO measurement window (Scenario 3)
        if proc.returncode == 0 and delay > 0:
            time.sleep(delay)

        restore_elapsed_seconds = round(time.perf_counter() - t0, 3)

        if proc.returncode != 0:
            stderr_tail = (proc.stderr or proc.stdout or "").strip()[-800:]
            error_message = f"{restore_tool} failed (exit={proc.returncode}): {stderr_tail}"
            restore_success = False
        else:
            restore_success = True
            # 4. Run live read-only SQL row-count range checks & smoke query
            cr_conn = _pg_connect(cleanroom_db_name, readonly=True)
            try:
                all_tables_ok = True
                with cr_conn.cursor() as cur:
                    for table_name, bounds in expected_tables.items():
                        if not SAFE_TABLE_RE.match(table_name):
                            all_tables_ok = False
                            table_results.append(
                                {
                                    "table": table_name,
                                    "passed": False,
                                    "error": "Invalid table identifier",
                                }
                            )
                            continue
                        min_rows = int(bounds.get("min_rows", 0))
                        max_rows = int(bounds.get("max_rows", 10_000_000))
                        try:
                            cur.execute(f"SELECT COUNT(*) FROM {table_name};")
                            row_count = int(cur.fetchone()[0])
                            passed = min_rows <= row_count <= max_rows
                            if not passed:
                                all_tables_ok = False
                            table_results.append(
                                {
                                    "table": table_name,
                                    "row_count": row_count,
                                    "min_rows": min_rows,
                                    "max_rows": max_rows,
                                    "passed": passed,
                                }
                            )
                        except Exception as tbl_exc:
                            all_tables_ok = False
                            cr_conn.rollback()
                            table_results.append(
                                {
                                    "table": table_name,
                                    "passed": False,
                                    "error": str(tbl_exc),
                                }
                            )

                    # 5. Live read-only smoke query
                    smoke_sql = (req.smoke_query or "SELECT 1 AS ok").strip()
                    if FORBIDDEN_SQL_RE.search(smoke_sql):
                        smoke_result = {
                            "executed": False,
                            "passed": False,
                            "error": "Smoke query rejected: non-read-only keyword detected",
                        }
                    else:
                        try:
                            cur.execute(smoke_sql)
                            cols = [desc[0] for desc in (cur.description or [])]
                            rows = cur.fetchall()
                            serialized_rows = [
                                {cols[i]: (str(val) if not isinstance(val, (int, float, bool, type(None))) else val) for i, val in enumerate(r)}
                                for r in rows[:5]
                            ]
                            smoke_ok = len(rows) > 0
                            smoke_result = {
                                "executed": True,
                                "passed": smoke_ok,
                                "row_count": len(rows),
                                "sample_rows": serialized_rows,
                            }
                        except Exception as sq_exc:
                            cr_conn.rollback()
                            smoke_result = {
                                "executed": True,
                                "passed": False,
                                "error": str(sq_exc),
                            }

                sql_assertions_passed = bool(all_tables_ok and smoke_result.get("passed", False))
                if not sql_assertions_passed and not error_message:
                    error_message = "SQL row-count or smoke query assertion failed"
            finally:
                cr_conn.close()
    except Exception as exc:
        restore_success = False
        sql_assertions_passed = False
        error_message = f"Clean-room restore exception: {exc}"
    finally:
        # UNCONDITIONAL CLEANUP: zero orphan databases or temp dumps ever left behind
        try:
            _drop_cleanroom_db(cleanroom_db_name)
        except Exception as cleanup_exc:
            error_message = f"{error_message}; cleanup_warning={cleanup_exc}".strip("; ")
        shutil.rmtree(tmp_dir, ignore_errors=True)
        try:
            orphan_dbs_remaining = len(_list_cleanroom_dbs())
            cleanroom_cleaned = orphan_dbs_remaining == 0
        except Exception:
            cleanroom_cleaned = False

    return {
        "drill_id": req.drill_id,
        "cleanroom_db_name": cleanroom_db_name,
        "cleanroom_cleaned": cleanroom_cleaned,
        "orphan_dbs_remaining": orphan_dbs_remaining,
        "restore_tool": restore_tool,
        "restore_success": restore_success,
        "restore_elapsed_seconds": restore_elapsed_seconds,
        "simulated_delay_seconds": delay,
        "sql_assertions_passed": sql_assertions_passed,
        "sql_assertion_details": {
            "tables": table_results,
            "smoke_query": smoke_result,
            "restore_tool": restore_tool,
            "stderr_tail": stderr_tail,
        },
        "error_message": error_message,
    }


def _sign_and_upload_pdf_bytes(
    pdf_bytes: bytes, drill_id: str, bucket_name: str, target_key: str
) -> dict[str, Any]:
    priv_path, pub_path, pub_fingerprint = ensure_signing_keypair()
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="Uploaded payload is not a valid PDF document")

    pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    safe_drill = re.sub(r"[^a-zA-Z0-9._-]+", "_", drill_id)

    with tempfile.TemporaryDirectory(prefix="p02_sign_") as tdir:
        pdf_path = Path(tdir) / f"{safe_drill}.pdf"
        sig_path = Path(tdir) / f"{safe_drill}.pdf.sig"
        pdf_path.write_bytes(pdf_bytes)

        # Generate detached SHA-256 RSA signature using OpenSSL CLI
        subprocess.run(
            [
                "openssl",
                "dgst",
                "-sha256",
                "-sign",
                str(priv_path),
                "-out",
                str(sig_path),
                str(pdf_path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

        # Immediately verify detached signature using OpenSSL CLI
        verify_proc = subprocess.run(
            [
                "openssl",
                "dgst",
                "-sha256",
                "-verify",
                str(pub_path),
                "-signature",
                str(sig_path),
                str(pdf_path),
            ],
            capture_output=True,
            text=True,
        )
        verify_output = (verify_proc.stdout or verify_proc.stderr or "").strip()
        sig_verified = verify_proc.returncode == 0 and "Verified OK" in verify_output

        sig_bytes = sig_path.read_bytes()
        pub_bytes = pub_path.read_bytes()

    # Upload PDF, detached .sig, and public key to immutable MinIO bucket
    pdf_object_key = f"audit-packets/{safe_drill}/audit_report.pdf"
    sig_object_key = f"audit-packets/{safe_drill}/audit_report.pdf.sig"
    pubkey_object_key = f"audit-packets/{safe_drill}/audit_public.pem"

    s3 = _s3_client()
    s3.put_object(
        Bucket=bucket_name,
        Key=pdf_object_key,
        Body=pdf_bytes,
        ContentType="application/pdf",
        Metadata={"drill-id": safe_drill, "target-key": target_key, "sha256": pdf_sha256},
    )
    s3.put_object(
        Bucket=bucket_name,
        Key=sig_object_key,
        Body=sig_bytes,
        ContentType="application/octet-stream",
        Metadata={"drill-id": safe_drill, "pdf-sha256": pdf_sha256},
    )
    s3.put_object(
        Bucket=bucket_name,
        Key=pubkey_object_key,
        Body=pub_bytes,
        ContentType="application/x-pem-file",
        Metadata={"fingerprint-sha256": pub_fingerprint},
    )

    sig_b64 = base64.b64encode(sig_bytes).decode("ascii")
    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")

    return {
        "ok": True,
        "drill_id": drill_id,
        "bucket_name": bucket_name,
        "pdf_object_key": pdf_object_key,
        "sig_object_key": sig_object_key,
        "pubkey_object_key": pubkey_object_key,
        "pdf_sha256": pdf_sha256,
        "pdf_size_bytes": len(pdf_bytes),
        "signature_b64": sig_b64,
        "sig_b64": sig_b64,
        "pdf_b64": pdf_b64,
        "signature_verified": sig_verified,
        "openssl_verify_output": verify_output,
        "public_key_sha256": pub_fingerprint,
    }


@app.post("/crypto/sign-upload")
async def crypto_sign_upload(
    file: UploadFile = File(...),
    drill_id: str = Form(...),
    bucket_name: str = Form("backups-immutable"),
    target_key: str = Form("unknown"),
) -> dict[str, Any]:
    pdf_bytes = await file.read()
    return _sign_and_upload_pdf_bytes(pdf_bytes, drill_id, bucket_name, target_key)


@app.post("/crypto/sign-upload-raw")
async def crypto_sign_upload_raw(
    request: Request,
    drill_id: str = Query(...),
    bucket_name: str = Query("backups-immutable"),
    target_key: str = Query("unknown"),
) -> dict[str, Any]:
    pdf_bytes = await request.body()
    return _sign_and_upload_pdf_bytes(pdf_bytes, drill_id, bucket_name, target_key)


@app.post("/crypto/verify")
async def crypto_verify(
    pdf_file: UploadFile = File(...),
    sig_file: UploadFile = File(...),
) -> dict[str, Any]:
    _, pub_path, pub_fingerprint = ensure_signing_keypair()
    pdf_bytes = await pdf_file.read()
    sig_bytes = await sig_file.read()
    with tempfile.TemporaryDirectory(prefix="p02_ver_") as tdir:
        pdf_path = Path(tdir) / "report.pdf"
        sig_path = Path(tdir) / "report.pdf.sig"
        pdf_path.write_bytes(pdf_bytes)
        sig_path.write_bytes(sig_bytes)
        proc = subprocess.run(
            [
                "openssl",
                "dgst",
                "-sha256",
                "-verify",
                str(pub_path),
                "-signature",
                str(sig_path),
                str(pdf_path),
            ],
            capture_output=True,
            text=True,
        )
        output = (proc.stdout or proc.stderr or "").strip()
    return {
        "verified": proc.returncode == 0 and "Verified OK" in output,
        "openssl_output": output,
        "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "public_key_sha256": pub_fingerprint,
    }
