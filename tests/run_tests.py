#!/usr/bin/env python3
"""
Project 02: End-to-End Verification Suite (100% Python stdlib — zero pip installs)
Exercises all 5 mandatory scenarios + idempotency/validation/cleanup guards against
LIVE local n8n (http://localhost:5678), real PostgreSQL (proj02_backup), real MinIO
Object Lock, real Gotenberg PDF rendering, real OpenSSL SHA-256 signature verification,
real Mailpit SMTP delivery, and real clean-room isolation (proj02-cleanroom-runner:8102).

Writes verified execution proof to tests/TEST_REPORT.md.
"""

import base64
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
REPORT_PATH = REPO_ROOT / "tests" / "TEST_REPORT.md"

N8N_BASE = os.environ.get("N8N_BASE_URL", "http://localhost:5678").rstrip("/")
RUNNER_BASE = os.environ.get("PROJ02_RUNNER_LOCAL_URL", "http://localhost:8102").rstrip("/")
MAILPIT_BASE = os.environ.get("MAILPIT_API_URL", "http://localhost:8025").rstrip("/")
MOCK_SINK_BASE = os.environ.get("MOCK_SINK_LOCAL_URL", "http://localhost:8091").rstrip("/")


def run_docker(args: list[str], stdin_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    """Runs docker commands natively on Linux/macOS or via WSL2 Ubuntu on Windows."""
    if shutil.which("docker") and sys.platform != "win32":
        cmd = ["docker"] + args
    else:
        cmd = ["wsl", "-d", "Ubuntu", "-u", "root", "--", "docker"] + args
    return subprocess.run(cmd, input=stdin_bytes, capture_output=True, check=False)


def psql_query_json(sql: str, db: str = "n8n_portfolio") -> list[dict[str, Any]]:
    wrapped = f"SELECT COALESCE(json_agg(t), '[]'::json) FROM ({sql.rstrip(';')}) t;"
    proc = run_docker(
        ["exec", "-i", "shared-postgres", "psql", "-U", "n8n_admin", "-d", db, "-t", "-A", "-c", wrapped]
    )
    if proc.returncode != 0:
        raise RuntimeError(f"psql query failed ({proc.returncode}): {proc.stderr.decode('utf-8', 'replace')}")
    raw = proc.stdout.decode("utf-8", "replace").strip()
    if not raw:
        return []
    return json.loads(raw)


def http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: int = 90,
) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return exc.code, raw


def http_bytes(url: str, timeout: int = 30) -> tuple[int, bytes]:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


def verify_openssl_detached_signature(pdf_bytes: bytes, sig_bytes: bytes, pubkey_pem: bytes) -> tuple[bool, str]:
    """Runs REAL `openssl dgst -sha256 -verify` inside proj02-cleanroom-runner on independent bytes."""
    payload = json.dumps({
        "pdf_b64": base64.b64encode(pdf_bytes).decode("ascii"),
        "sig_b64": base64.b64encode(sig_bytes).decode("ascii"),
        "pub_b64": base64.b64encode(pubkey_pem).decode("ascii"),
    }).encode("utf-8")
    py_script = (
        "import base64, json, subprocess, sys, tempfile; from pathlib import Path; "
        "d = json.loads(sys.stdin.read()); "
        "td = tempfile.TemporaryDirectory(); p = Path(td.name); "
        "(p/'r.pdf').write_bytes(base64.b64decode(d['pdf_b64'])); "
        "(p/'r.sig').write_bytes(base64.b64decode(d['sig_b64'])); "
        "(p/'pub.pem').write_bytes(base64.b64decode(d['pub_b64'])); "
        "proc = subprocess.run(['openssl','dgst','-sha256','-verify',str(p/'pub.pem'),'-signature',str(p/'r.sig'),str(p/'r.pdf')], capture_output=True, text=True); "
        "print((proc.stdout or proc.stderr).strip()); sys.exit(proc.returncode)"
    )
    proc = run_docker(
        ["exec", "-i", "proj02-cleanroom-runner", "python3", "-c", py_script],
        stdin_bytes=payload,
    )
    out = proc.stdout.decode("utf-8", "replace").strip() or proc.stderr.decode("utf-8", "replace").strip()
    return (proc.returncode == 0 and "Verified OK" in out), out


def find_mailpit_message(needle: str, timeout_s: int = 10) -> dict[str, Any] | None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        code, body = http_json("GET", f"{MAILPIT_BASE}/api/v1/messages?limit=50")
        if code == 200 and isinstance(body, dict):
            for msg in body.get("messages", []):
                if needle in (msg.get("Subject") or ""):
                    m_id = msg["ID"]
                    _, detail = http_json("GET", f"{MAILPIT_BASE}/api/v1/message/{m_id}")
                    return detail
        time.sleep(0.5)
    return None


def find_mock_sink_event(drill_id: str, event_name: str | None = None) -> dict[str, Any] | None:
    code, body = http_json("GET", f"{MOCK_SINK_BASE}/messages?channel=p02&limit=100")
    if code != 200 or not isinstance(body, dict):
        return None
    for m in reversed(body.get("messages", [])):
        b = m.get("body")
        if isinstance(b, dict) and b.get("drill_id") == drill_id:
            if event_name is None or b.get("event") == event_name:
                return b
    return None


def fetch_n8n_execution(exec_id: str) -> dict[str, Any] | None:
    if not exec_id or not str(exec_id).isdigit():
        return None
    rows = psql_query_json(
        f'SELECT id, "workflowId" AS workflow_id, status, mode, "startedAt" AS started_at, "stoppedAt" AS stopped_at '
        f'FROM public.execution_entity WHERE id = {int(exec_id)}',
        db="n8n_app",
    )
    return rows[0] if rows else None


def main() -> int:
    run_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    results: list[dict[str, Any]] = []
    evidence_notes: list[str] = []

    print(f"=== Project 02 Live End-to-End Test Suite ({run_ts}) ===")

    # Pre-flight health checks
    code_r, runner_health = http_json("GET", f"{RUNNER_BASE}/health")
    assert code_r == 200 and runner_health.get("status") == "ok", f"Runner unhealthy: {runner_health}"
    print(f"[preflight] Clean-room runner healthy: {runner_health.get('pg_restore_version')} | {runner_health.get('openssl_version')}")

    # Clear mock-sink p02 messages & check baseline
    http_json("DELETE", f"{MOCK_SINK_BASE}/messages")

    # ------------------------------------------------------------------
    # SCENARIO 1: Valid MinIO Backup -> Clean-Room Restore -> OpenSSL PDF -> Mailpit
    # ------------------------------------------------------------------
    s1_idem = f"p02-test-s1-{run_ts}"
    print("\n[Scenario 1] Valid MinIO backup restore + SQL assertions + OpenSSL-signed Gotenberg PDF + Mailpit...")
    t0 = time.perf_counter()
    s1_code, s1_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p02/run",
        {"target_key": "prod-erp-pg", "idempotency_key": s1_idem},
    )
    s1_dur = round(time.perf_counter() - t0, 2)
    s1_drill_id = s1_body.get("drill_id", "") if isinstance(s1_body, dict) else ""
    s1_exec_id = str(s1_body.get("execution_id", "")) if isinstance(s1_body, dict) else ""

    s1_pg = psql_query_json(
        f"SELECT drill_id, status, immutability_verified, object_lock_mode, canary_fresh, manifest_sha256_verified, "
        f"cleanroom_db_name, cleanroom_cleaned, restore_success, restore_elapsed_seconds, rto_baseline_seconds, "
        f"rto_drift_ratio, rto_drift_detected, sql_assertions_passed, pdf_object_key, pdf_sha256, sig_object_key, "
        f"signature_verified, email_sent FROM proj02_backup.restore_drills WHERE drill_id = '{s1_drill_id}'"
    )
    s1_row = s1_pg[0] if s1_pg else {}

    # Verify Mailpit delivery + independently verify OpenSSL signature on email attachments!
    s1_mail = find_mailpit_message(s1_drill_id) if s1_drill_id else None
    openssl_independent_ok = False
    openssl_independent_out = "Mailpit message or attachments not found"
    pdf_att_bytes_len = 0
    sig_att_bytes_len = 0
    mail_id = ""
    if s1_mail:
        mail_id = s1_mail.get("ID", "")
        atts = s1_mail.get("Attachments") or []
        pdf_part = next((a for a in atts if str(a.get("FileName", "")).endswith(".pdf")), None)
        sig_part = next((a for a in atts if str(a.get("FileName", "")).endswith(".pdf.sig")), None)
        if pdf_part and sig_part:
            _, pdf_bytes = http_bytes(f"{MAILPIT_BASE}/api/v1/message/{mail_id}/part/{pdf_part['PartID']}")
            _, sig_bytes = http_bytes(f"{MAILPIT_BASE}/api/v1/message/{mail_id}/part/{sig_part['PartID']}")
            _, pub_bytes = http_bytes(f"{RUNNER_BASE}/crypto/public-key")
            pdf_att_bytes_len = len(pdf_bytes)
            sig_att_bytes_len = len(sig_bytes)
            openssl_independent_ok, openssl_independent_out = verify_openssl_detached_signature(
                pdf_bytes, sig_bytes, pub_bytes
            )

    _, cr_status_1 = http_json("GET", f"{RUNNER_BASE}/cleanroom/status")
    s1_n8n_exec = fetch_n8n_execution(s1_exec_id)

    s1_pass = all([
        s1_code == 200,
        isinstance(s1_body, dict),
        s1_body.get("ok") is True,
        s1_body.get("drill_passed") is True,
        s1_row.get("status") == "awaiting_signoff",
        s1_row.get("immutability_verified") is True,
        s1_row.get("object_lock_mode") == "GOVERNANCE",
        s1_row.get("canary_fresh") is True,
        s1_row.get("manifest_sha256_verified") is True,
        s1_row.get("restore_success") is True,
        s1_row.get("sql_assertions_passed") is True,
        s1_row.get("cleanroom_cleaned") is True,
        s1_row.get("rto_drift_detected") is False,
        s1_row.get("signature_verified") is True,
        s1_row.get("email_sent") is True,
        openssl_independent_ok is True,
        cr_status_1.get("count") == 0,
    ])
    results.append({
        "id": "S1",
        "name": "Valid MinIO Backup Clean-Room Restore, Signed PDF & Mailpit Delivery",
        "passed": s1_pass,
        "http_status": s1_code,
        "execution_id": s1_exec_id,
        "n8n_exec_status": (s1_n8n_exec or {}).get("status", "unknown"),
        "drill_id": s1_drill_id,
        "db_state": f"status={s1_row.get('status')}, lock={s1_row.get('object_lock_mode')}, rto={s1_row.get('restore_elapsed_seconds')}s/{s1_row.get('rto_baseline_seconds')}s, cleaned={s1_row.get('cleanroom_cleaned')}",
        "proof": f"Mailpit ID={mail_id} (PDF={pdf_att_bytes_len}B, SIG={sig_att_bytes_len}B); Independent `openssl dgst -sha256 -verify` -> `{openssl_independent_out}`; Orphans={cr_status_1.get('count')}",
        "duration_s": s1_dur,
    })
    print(f"  -> {'PASS' if s1_pass else 'FAIL'} | HTTP {s1_code} | exec={s1_exec_id} | drill={s1_drill_id} | openssl={openssl_independent_out}")

    # ------------------------------------------------------------------
    # SCENARIO 2: Corrupted Dump -> Failure Alert + Preserved Audit Attempt + Cleanup
    # ------------------------------------------------------------------
    print("\n[Scenario 2] Corrupted dump (valid checksum) triggers restore failure, preserves audit row, guarantees cleanup...")
    t0 = time.perf_counter()
    s2_code, s2_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p02/run",
        {"target_key": "corrupted-erp-pg"},
    )
    s2_dur = round(time.perf_counter() - t0, 2)
    s2_drill_id = s2_body.get("drill_id", "") if isinstance(s2_body, dict) else ""
    s2_exec_id = str(s2_body.get("execution_id", "")) if isinstance(s2_body, dict) else ""

    s2_pg = psql_query_json(
        f"SELECT drill_id, status, immutability_verified, manifest_sha256_verified, cleanroom_db_name, "
        f"cleanroom_cleaned, restore_success, sql_assertions_passed, signature_verified, email_sent, error_message "
        f"FROM proj02_backup.restore_drills WHERE drill_id = '{s2_drill_id}'"
    )
    s2_row = s2_pg[0] if s2_pg else {}
    s2_sink = find_mock_sink_event(s2_drill_id, "drill_failure_alert")
    s2_mail = find_mailpit_message(s2_drill_id) if s2_drill_id else None
    _, cr_status_2 = http_json("GET", f"{RUNNER_BASE}/cleanroom/status")
    s2_n8n_exec = fetch_n8n_execution(s2_exec_id)

    s2_pass = all([
        s2_code == 200,
        isinstance(s2_body, dict),
        s2_body.get("ok") is False,
        s2_body.get("drill_passed") is False,
        s2_row.get("status") == "restore_failed",
        s2_row.get("manifest_sha256_verified") is True,
        s2_row.get("restore_success") is False,
        s2_row.get("cleanroom_cleaned") is True,
        "pg_restore failed" in str(s2_row.get("error_message") or ""),
        s2_sink is not None,
        s2_mail is not None,
        cr_status_2.get("count") == 0,
    ])
    results.append({
        "id": "S2",
        "name": "Corrupted Dump Failure Alert, Preserved Audit Row & Guaranteed Cleanup",
        "passed": s2_pass,
        "http_status": s2_code,
        "execution_id": s2_exec_id,
        "n8n_exec_status": (s2_n8n_exec or {}).get("status", "unknown"),
        "drill_id": s2_drill_id,
        "db_state": f"status={s2_row.get('status')}, sha256_ok={s2_row.get('manifest_sha256_verified')}, restore_ok={s2_row.get('restore_success')}, cleaned={s2_row.get('cleanroom_cleaned')}",
        "proof": f"MockSink event={bool(s2_sink)}, Mailpit alert={bool(s2_mail)}, Error=`{str(s2_row.get('error_message', ''))[:75]}`, Orphans={cr_status_2.get('count')}",
        "duration_s": s2_dur,
    })
    print(f"  -> {'PASS' if s2_pass else 'FAIL'} | HTTP {s2_code} | exec={s2_exec_id} | status={s2_row.get('status')} | orphans={cr_status_2.get('count')}")

    # ------------------------------------------------------------------
    # SCENARIO 3: Simulated Slow Restore -> RTO_DRIFT Warning (>1.5x Baseline)
    # ------------------------------------------------------------------
    print("\n[Scenario 3] Simulated slow restore (4.5s delay) triggers RTO_DRIFT warning (>1.5x 30-day rolling baseline)...")
    t0 = time.perf_counter()
    s3_code, s3_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p02/run",
        {"target_key": "prod-erp-pg", "simulated_delay_seconds": 4.5},
    )
    s3_dur = round(time.perf_counter() - t0, 2)
    s3_drill_id = s3_body.get("drill_id", "") if isinstance(s3_body, dict) else ""
    s3_exec_id = str(s3_body.get("execution_id", "")) if isinstance(s3_body, dict) else ""

    s3_pg = psql_query_json(
        f"SELECT drill_id, status, restore_success, sql_assertions_passed, restore_elapsed_seconds, "
        f"rto_baseline_seconds, rto_drift_ratio, rto_drift_detected, cleanroom_cleaned, signature_verified "
        f"FROM proj02_backup.restore_drills WHERE drill_id = '{s3_drill_id}'"
    )
    s3_row = s3_pg[0] if s3_pg else {}
    s3_sink = find_mock_sink_event(s3_drill_id, "rto_drift_warning")
    s3_mail = find_mailpit_message(s3_drill_id) if s3_drill_id else None
    _, cr_status_3 = http_json("GET", f"{RUNNER_BASE}/cleanroom/status")
    s3_n8n_exec = fetch_n8n_execution(s3_exec_id)

    s3_ratio = float(s3_row.get("rto_drift_ratio") or 0)
    s3_pass = all([
        s3_code == 200,
        isinstance(s3_body, dict),
        s3_body.get("rto_drift_detected") is True,
        s3_row.get("status") == "rto_drift",
        s3_row.get("rto_drift_detected") is True,
        s3_ratio > 1.5,
        s3_row.get("restore_success") is True,
        s3_row.get("sql_assertions_passed") is True,
        s3_row.get("cleanroom_cleaned") is True,
        s3_sink is not None,
        s3_mail is not None and "RTO_DRIFT" in (s3_mail.get("Subject") or ""),
        cr_status_3.get("count") == 0,
    ])
    results.append({
        "id": "S3",
        "name": "Simulated Slow Restore Triggers RTO_DRIFT Warning (>1.5x Baseline)",
        "passed": s3_pass,
        "http_status": s3_code,
        "execution_id": s3_exec_id,
        "n8n_exec_status": (s3_n8n_exec or {}).get("status", "unknown"),
        "drill_id": s3_drill_id,
        "db_state": f"status={s3_row.get('status')}, elapsed={s3_row.get('restore_elapsed_seconds')}s vs baseline={s3_row.get('rto_baseline_seconds')}s (ratio={s3_ratio}x)",
        "proof": f"MockSink rto_drift_warning={bool(s3_sink)}, Mailpit Subject=`{(s3_mail or {}).get('Subject', '')[:65]}`, Orphans={cr_status_3.get('count')}",
        "duration_s": s3_dur,
    })
    print(f"  -> {'PASS' if s3_pass else 'FAIL'} | HTTP {s3_code} | exec={s3_exec_id} | ratio={s3_ratio}x | status={s3_row.get('status')}")

    # ------------------------------------------------------------------
    # SCENARIO 4: Stale Canary Fails Sub-WF 1 Pre-Check Before Restore Runs
    # ------------------------------------------------------------------
    print("\n[Scenario 4] Stale canary (72h old) fails Sub-WF 1 pre-check before clean-room restore runs...")
    t0 = time.perf_counter()
    s4_code, s4_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p02/run",
        {"target_key": "stale-canary-pg"},
    )
    s4_dur = round(time.perf_counter() - t0, 2)
    s4_drill_id = s4_body.get("drill_id", "") if isinstance(s4_body, dict) else ""
    s4_exec_id = str(s4_body.get("execution_id", "")) if isinstance(s4_body, dict) else ""

    s4_pg = psql_query_json(
        f"SELECT drill_id, status, canary_fresh, canary_age_minutes, cleanroom_db_name, restore_success, error_message "
        f"FROM proj02_backup.restore_drills WHERE drill_id = '{s4_drill_id}'"
    )
    s4_row = s4_pg[0] if s4_pg else {}
    s4_sink = find_mock_sink_event(s4_drill_id, "drill_failure_alert")
    s4_n8n_exec = fetch_n8n_execution(s4_exec_id)

    s4_pass = all([
        s4_code == 200,
        isinstance(s4_body, dict),
        s4_body.get("ok") is False,
        s4_body.get("stage") == "precheck",
        s4_body.get("restore_skipped") is True,
        s4_row.get("status") == "precheck_failed",
        s4_row.get("canary_fresh") is False,
        float(s4_row.get("canary_age_minutes") or 0) > 1440.0,
        s4_row.get("cleanroom_db_name") is None,
        s4_sink is not None,
    ])
    results.append({
        "id": "S4",
        "name": "Stale Canary Fails Sub-WF 1 Pre-Check (Sub-WF 2 Restore Skipped)",
        "passed": s4_pass,
        "http_status": s4_code,
        "execution_id": s4_exec_id,
        "n8n_exec_status": (s4_n8n_exec or {}).get("status", "unknown"),
        "drill_id": s4_drill_id,
        "db_state": f"status={s4_row.get('status')}, canary_fresh={s4_row.get('canary_fresh')}, age={s4_row.get('canary_age_minutes')}m, cleanroom_db={s4_row.get('cleanroom_db_name')}",
        "proof": f"restore_skipped={s4_body.get('restore_skipped')}, MockSink alert={bool(s4_sink)}, Reason=`{str(s4_row.get('error_message', ''))[:70]}`",
        "duration_s": s4_dur,
    })
    print(f"  -> {'PASS' if s4_pass else 'FAIL'} | HTTP {s4_code} | exec={s4_exec_id} | canary_age={s4_row.get('canary_age_minutes')}m | cleanroom_db={s4_row.get('cleanroom_db_name')}")

    # ------------------------------------------------------------------
    # SCENARIO 5: Stakeholder HITL Sign-Off Transitions Drill to `archived`
    # ------------------------------------------------------------------
    print("\n[Scenario 5] Stakeholder sign-off via /webhook/p02/signoff transitions Scenario 1 drill to archived...")
    t0 = time.perf_counter()
    s5_code, s5_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p02/signoff",
        {
            "drill_id": s1_drill_id,
            "reviewer_name": "Jane Auditor, CISA",
            "reviewer_email": "jane.auditor@local.test",
            "decision": "approved",
            "attestation_notes": "Independently verified OpenSSL SHA-256 signature and SQL row-count assertions for SOC 2 Type II.",
            "signature_verified_by_reviewer": True,
        },
    )
    s5_dur = round(time.perf_counter() - t0, 2)
    s5_exec_id = str(s5_body.get("execution_id", "")) if isinstance(s5_body, dict) else ""

    s5_drill_pg = psql_query_json(
        f"SELECT drill_id, status, completed_at FROM proj02_backup.restore_drills WHERE drill_id = '{s1_drill_id}'"
    )
    s5_signoff_pg = psql_query_json(
        f"SELECT signoff_id, drill_id, reviewer_name, decision, previous_status, new_status, signed_at "
        f"FROM proj02_backup.audit_signoffs WHERE drill_id = '{s1_drill_id}' ORDER BY id DESC LIMIT 1"
    )
    s5_drill_row = s5_drill_pg[0] if s5_drill_pg else {}
    s5_sign_row = s5_signoff_pg[0] if s5_signoff_pg else {}
    s5_sink = find_mock_sink_event(s1_drill_id, "audit_signoff_recorded")
    s5_n8n_exec = fetch_n8n_execution(s5_exec_id)

    s5_pass = all([
        s5_code == 200,
        isinstance(s5_body, dict),
        s5_body.get("ok") is True,
        s5_body.get("previous_status") == "awaiting_signoff",
        s5_body.get("new_status") == "archived",
        s5_drill_row.get("status") == "archived",
        s5_drill_row.get("completed_at") is not None,
        s5_sign_row.get("decision") == "approved",
        s5_sign_row.get("new_status") == "archived",
        s5_sink is not None,
    ])
    results.append({
        "id": "S5",
        "name": "Stakeholder HITL Sign-Off Transitions Drill to `archived`",
        "passed": s5_pass,
        "http_status": s5_code,
        "execution_id": s5_exec_id,
        "n8n_exec_status": (s5_n8n_exec or {}).get("status", "unknown"),
        "drill_id": s1_drill_id,
        "db_state": f"restore_drills.status={s5_drill_row.get('status')}; audit_signoffs={s5_sign_row.get('previous_status')}->{s5_sign_row.get('new_status')} ({s5_sign_row.get('decision')})",
        "proof": f"signoff_id={s5_sign_row.get('signoff_id')}, reviewer={s5_sign_row.get('reviewer_name')}, MockSink={bool(s5_sink)}",
        "duration_s": s5_dur,
    })
    print(f"  -> {'PASS' if s5_pass else 'FAIL'} | HTTP {s5_code} | exec={s5_exec_id} | {s5_sign_row.get('previous_status')} -> {s5_drill_row.get('status')}")

    # ------------------------------------------------------------------
    # SCENARIO 6: Idempotency Deduplication + 400/404 Input Guards + Zero-Orphan Check
    # ------------------------------------------------------------------
    print("\n[Scenario 6] Idempotency dedup retry + 400/404 validation guards + zero-orphan cleanroom check...")
    t0 = time.perf_counter()
    dup_code, dup_body = http_json(
        "POST",
        f"{N8N_BASE}/webhook/p02/run",
        {"target_key": "prod-erp-pg", "idempotency_key": s1_idem},
    )
    bad_run_code, bad_run_body = http_json("POST", f"{N8N_BASE}/webhook/p02/run", {})
    notfound_code, notfound_body = http_json("POST", f"{N8N_BASE}/webhook/p02/run", {"target_key": "nonexistent-target"})
    bad_sign_code, bad_sign_body = http_json("POST", f"{N8N_BASE}/webhook/p02/signoff", {"drill_id": ""})
    _, cr_status_final = http_json("GET", f"{RUNNER_BASE}/cleanroom/status")
    targets_count = psql_query_json("SELECT COUNT(*) AS cnt FROM proj02_backup.backup_targets")[0]["cnt"]
    s6_dur = round(time.perf_counter() - t0, 2)
    s6_exec_id = str(dup_body.get("execution_id", "")) if isinstance(dup_body, dict) else ""

    s6_pass = all([
        dup_code == 200 and isinstance(dup_body, dict) and dup_body.get("duplicate") is True and dup_body.get("drill_id") == s1_drill_id,
        bad_run_code == 400 and isinstance(bad_run_body, dict) and bad_run_body.get("error") == "validation_error",
        notfound_code == 404 and isinstance(notfound_body, dict) and notfound_body.get("error") == "not_found",
        bad_sign_code == 400 and isinstance(bad_sign_body, dict) and bad_sign_body.get("error") == "validation_error",
        cr_status_final.get("count") == 0,
        targets_count == 3,
    ])
    results.append({
        "id": "S6",
        "name": "Idempotency Dedup, 400/404 Validation Guards & Schema Integrity",
        "passed": s6_pass,
        "http_status": dup_code,
        "execution_id": s6_exec_id,
        "n8n_exec_status": (fetch_n8n_execution(s6_exec_id) or {}).get("status", "unknown"),
        "drill_id": s1_drill_id,
        "db_state": f"backup_targets={targets_count} (unmutated), orphan_cleanroom_dbs={cr_status_final.get('count')}",
        "proof": f"dedup={dup_body.get('duplicate')}, bad_run={bad_run_code}, unknown_target={notfound_code}, bad_signoff={bad_sign_code}",
        "duration_s": s6_dur,
    })
    print(f"  -> {'PASS' if s6_pass else 'FAIL'} | dedup={dup_body.get('duplicate')} | 400={bad_run_code}/{bad_sign_code} | 404={notfound_code} | orphans={cr_status_final.get('count')}")

    # Final container & orphan audit
    ps_proc = run_docker(["ps", "-a", "--format", "{{.Names}} ({{.Status}})"], None)
    all_containers = [line.strip() for line in ps_proc.stdout.decode("utf-8", "replace").splitlines() if line.strip()]
    orphan_cr_containers = [c for c in all_containers if "cr_" in c.lower() or "ephemeral" in c.lower()]

    passed_count = sum(1 for r in results if r["passed"])
    total_count = len(results)

    # Render tests/TEST_REPORT.md
    lines = [
        "# Project 02 — End-to-End Verification Test Report",
        "",
        f"**Executed At (UTC):** `{run_ts}`  ",
        f"**Target Environment:** Live local n8n (`{N8N_BASE}`), PostgreSQL (`proj02_backup`), MinIO Object Lock (`backups-immutable`), Gotenberg (`:3000`), Mailpit (`:8025`), Clean-Room Runner (`:8102`)  ",
        f"**Overall Result:** **`{passed_count}/{total_count} PASSED`** (`{'ALL GREEN' if passed_count == total_count else 'FAILURES DETECTED'}`)",
        "",
        "---",
        "",
        "## 1. Live Scenario Results Matrix",
        "",
        "| ID | Test Scenario | Result | HTTP | n8n Exec ID | Drill ID | Postgres State Transition | Cryptographic / Service Proof | Duration |",
        "| :--- | :--- | :---: | :---: | :---: | :--- | :--- | :--- | :---: |",
    ]
    for r in results:
        badge = "**PASS**" if r["passed"] else "**FAIL**"
        lines.append(
            f"| {r['id']} | {r['name']} | {badge} | `{r['http_status']}` | `{r['execution_id']}` ({r['n8n_exec_status']}) | `{r['drill_id']}` | {r['db_state']} | {r['proof']} | {r['duration_s']}s |"
        )

    lines.extend([
        "",
        "---",
        "",
        "## 2. Cryptographic & Clean-Room Hygiene Proofs",
        "",
        f"- **Independent OpenSSL Verification (`S1` email attachments downloaded from Mailpit API):** `openssl dgst -sha256 -verify audit_public.pem -signature audit.pdf.sig audit.pdf` → **`{openssl_independent_out}`** (`PDF={pdf_att_bytes_len} bytes`, `SIG={sig_att_bytes_len} bytes`)",
        f"- **OpenSSL & PostgreSQL Client Versions:** `{runner_health.get('openssl_version')}` | `{runner_health.get('pg_restore_version')}`",
        f"- **Active Ephemeral Clean-Room Databases Remaining (`GET /cleanroom/status`):** **`{cr_status_final.get('count')}`** (`{cr_status_final.get('active_cleanroom_dbs')}`)",
        f"- **Orphan Ephemeral Docker Containers Remaining:** **`{len(orphan_cr_containers)}`**",
        f"- **Primary `proj02_backup` Schema Integrity:** Untouched (`backup_targets = {targets_count}` rows preserved across all restore drills)",
        "",
        "---",
        "",
        "## 3. Reproducibility",
        "",
        "```bash",
        "docker compose up -d --build --wait",
        "bash scripts/generate_test_backup.sh",
        "python tests/run_tests.py",
        "```",
        "",
    ])

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n=== Summary: {passed_count}/{total_count} PASSED | Report written to {REPORT_PATH} ===")
    return 0 if passed_count == total_count else 1


if __name__ == "__main__":
    sys.exit(main())
