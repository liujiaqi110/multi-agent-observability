"""Backup / restore drill: pg_dump the running stack, restore into a FRESH isolated PostgreSQL container, verify
row counts, RLS policies and application-role reads. Measures dump, restore and verification time (RTO evidence).

    MAO_DRILL_PROJECT=mao-prodtest MAO_APP_DB_PASSWORD=... python experiments/v1.6/backup_restore_drill.py
Writes experiments/v1.6/logs/backup_restore.json. The dump files stay under experiments/v1.6/backups/ (gitignored).
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = os.environ.get("MAO_DRILL_PROJECT", "mao-prodtest")
SRC = f"{PROJECT}-db-1"
DST = "mao-restore-test"
TABLES = ["tenants", "principals", "role_bindings", "api_tokens", "traces", "spans", "events", "messages",
          "work_items", "work_item_events", "evaluations", "audit_log", "schema_migrations", "model_budgets"]
OUT = ROOT / "experiments" / "v1.6"


def sh(args, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, **kw)


def counts(container: str, db: str = "mao") -> dict[str, int]:
    out = {}
    for t in TABLES:
        r = sh(["docker", "exec", container, "psql", "-U", "mao", "-d", db, "-Atc",
                f"SET mao.tenant_id='*'; SELECT count(*) FROM {t}"])
        out[t] = int(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else -1
    return out


def main() -> None:
    rep: dict = {"source": SRC}
    (OUT / "backups").mkdir(parents=True, exist_ok=True)
    rep["source_counts"] = counts(SRC)
    t0 = time.perf_counter()
    for db in ("mao", "mao_ground_truth"):
        r = sh(["docker", "exec", SRC, "pg_dump", "-U", "mao", "-Fc", "-d", db, "-f", f"/tmp/{db}.dump"])
        assert r.returncode == 0, r.stderr
        sh(["docker", "cp", f"{SRC}:/tmp/{db}.dump", str(OUT / "backups" / f"{db}.dump")])
    rep["dump_s"] = time.perf_counter() - t0
    rep["dump_bytes"] = {db: (OUT / "backups" / f"{db}.dump").stat().st_size for db in ("mao", "mao_ground_truth")}
    sh(["docker", "rm", "-f", DST])
    pw = secrets.token_hex(12)
    t1 = time.perf_counter()
    r = sh(["docker", "run", "-d", "--name", DST, "--label", "mao.purpose=v1.6-restore-drill", "-e", "POSTGRES_USER=mao",
            "-e", f"POSTGRES_PASSWORD={pw}", "-e", "POSTGRES_DB=mao", "--tmpfs", "/var/lib/postgresql/data",
            "postgres:16-alpine"], env={**os.environ, "MSYS_NO_PATHCONV": "1"})
    assert r.returncode == 0, r.stderr
    for _ in range(60):
        if sh(["docker", "exec", DST, "pg_isready", "-U", "mao", "-d", "mao"]).returncode == 0:
            break
        time.sleep(1)
    time.sleep(2)
    app_pw = os.environ.get("MAO_APP_DB_PASSWORD") or secrets.token_hex(12)
    # D-049: CREATE DATABASE cannot run inside the implicit transaction of a multi-statement `psql -c`; the first
    # drill run sent both statements at once, nothing was created and the unchecked failure hid it -> one statement
    # per call, every step checked
    for stmt in (f"CREATE ROLE mao_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD '{app_pw}'",
                 "CREATE DATABASE mao_ground_truth OWNER mao"):
        r = sh(["docker", "exec", DST, "psql", "-v", "ON_ERROR_STOP=1", "-U", "mao", "-d", "mao", "-c", stmt])
        assert r.returncode == 0, r.stderr
    for db in ("mao", "mao_ground_truth"):
        sh(["docker", "cp", str(OUT / "backups" / f"{db}.dump"), f"{DST}:/tmp/{db}.dump"])
        r = sh(["docker", "exec", DST, "pg_restore", "-U", "mao", "-d", db, "--exit-on-error", f"/tmp/{db}.dump"])
        rep[f"restore_{db}_rc"] = r.returncode
        rep[f"restore_{db}_stderr"] = r.stderr[-400:]
    rep["restore_ok"] = all(rep[f"restore_{db}_rc"] == 0 for db in ("mao", "mao_ground_truth"))
    rep["restore_s"] = time.perf_counter() - t1
    t2 = time.perf_counter()
    rep["restored_counts"] = counts(DST)
    rep["counts_equal"] = rep["restored_counts"] == rep["source_counts"]
    pol = sh(["docker", "exec", DST, "psql", "-U", "mao", "-d", "mao", "-Atc",
              "SELECT count(*) FROM pg_policies WHERE policyname LIKE 'mao_%'"]).stdout.strip()
    rep["rls_policies_restored"] = int(pol or 0)
    # application role on the restored database: RLS active, tenant-scoped reads work, audit rows are read-only
    q = ("SET mao.tenant_id='load'; SELECT count(*) FROM traces; SET mao.tenant_id='nope'; SELECT count(*) FROM traces;")
    r = sh(["docker", "exec", "-e", f"PGPASSWORD={app_pw}", DST, "psql", "-h", "127.0.0.1", "-U", "mao_app", "-d", "mao",
            "-Atc", q])
    rep["app_role_reads"] = r.stdout.strip().splitlines()
    r = sh(["docker", "exec", "-e", f"PGPASSWORD={app_pw}", DST, "psql", "-h", "127.0.0.1", "-U", "mao_app", "-d", "mao",
            "-Atc", "SET mao.tenant_id='*'; DELETE FROM audit_log"])
    rep["app_role_audit_delete_refused"] = r.returncode != 0 and "permission denied" in r.stderr
    rep["verify_s"] = time.perf_counter() - t2
    rep["rto_measured_s"] = rep["dump_s"] + rep["restore_s"] + rep["verify_s"]
    rep["rpo_note"] = ("logical pg_dump only: RPO = interval between dumps (no WAL archiving / PITR configured); "
                       "the 5-minute RPO target requires continuous WAL archiving -> not met by this profile")
    sh(["docker", "rm", "-f", DST])
    (OUT / "logs").mkdir(parents=True, exist_ok=True)
    (OUT / "logs" / "backup_restore.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
