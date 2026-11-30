"""WAL archiving + point-in-time recovery drill on an isolated compose project (``mao-pitr``), production profile.

Phases (all times UTC, all numbers measured, nothing assumed):
  1. fresh stack with continuous archiving (deploy/dr/pg-start.sh, archive_timeout from MAO_PG_ARCHIVE_TIMEOUT)
  2. base backup via deploy/dr/base-backup.sh
  3. tenant data through the public API: two tenants, worker-executed runs, OTLP traces, evaluations (audit rows are
     written by the platform); a marker row every second in table ``dr_markers`` (owner role) to measure loss
  4. snapshot S1 (per-tenant counts + content hashes of tasks/traces/spans/evaluations/audit) at time T1
  5. DISASTER A (operator error): ``DELETE`` of tenant B's traces + work items as the owner role
  6. PITR to T1 into a NEW container from the base backup + archive -> verify S1 exactly (both tenants)
  7. DISASTER B (host data loss): the primary's container and data volume are destroyed while markers are written
  8. restore "latest" into a NEW container -> RPO = last marker written - last marker recovered; RTO = restore start
     -> API ready against the restored database
Writes a NEW file experiments/rc2/dr/pitr_drill_<UTC time>.json (D-064).

    PYTHONPATH=src python experiments/rc2/dr/pitr_drill.py
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

ROOT = Path(__file__).resolve().parents[3]
P = "mao-pitr"
PORT = "18007"
OUT = ROOT / "experiments" / "rc2" / "dr"
REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."
ENV = {"MAO_PG_PASSWORD": secrets.token_urlsafe(18), "MAO_APP_DB_PASSWORD": secrets.token_urlsafe(18),
       "MAO_HTTP_PORT": PORT, "MAO_PG_ARCHIVE_TIMEOUT": os.environ.get("MAO_PG_ARCHIVE_TIMEOUT", "60")}
COMPOSE = ["docker", "compose", "-f", str(ROOT / "docker-compose.prod.yml"), "-p", P]
DB = f"{P}-db-1"
ARCHIVE_VOL = f"{P}_pgarchive"
REP: dict = {"archive_timeout_s": int(ENV["MAO_PG_ARCHIVE_TIMEOUT"]), "phases": {}}


def sh(args, check=True, env=None, **kw) -> subprocess.CompletedProcess:
    r = subprocess.run(args, capture_output=True, text=True,
                       env={**os.environ, **ENV, **(env or {}), "MSYS_NO_PATHCONV": "1"}, **kw)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, args[:8]))} -> {r.returncode}: {r.stderr[-2000:]}")
    return r


def psql(container: str, q: str, db: str = "mao") -> str:
    return sh(["docker", "exec", container, "psql", "-U", "mao", "-d", db, "-AXqt", "-c", q]).stdout.strip()


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def wait_ready(url: str, timeout: float = 300) -> float:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            r = httpx.get(url + "/api/ready", timeout=3)
            if r.status_code == 200 and r.json().get("ready"):
                return time.time() - t0
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(0.5)
    raise RuntimeError("not ready")


def wait_pg(container: str, timeout: float = 600) -> float:
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = sh(["docker", "exec", container, "pg_isready", "-U", "mao", "-d", "mao"], check=False)
        if r.returncode == 0:
            ok = sh(["docker", "exec", container, "psql", "-U", "mao", "-d", "mao", "-AXqt", "-c",
                     "SELECT NOT pg_is_in_recovery()"], check=False).stdout.strip()
            if ok == "t":
                return time.time() - t0
        time.sleep(0.5)
    raise RuntimeError(f"{container} not promoted in time: {sh(['docker', 'logs', '--tail', '40', container], check=False).stderr[-2000:]}")


SNAP_SQL = """SET mao.tenant_id='*';
SELECT json_build_object(
 'work_items', (SELECT json_object_agg(t, n) FROM (SELECT tenant_key t, count(*) n FROM work_items GROUP BY 1) x),
 'work_hash', (SELECT md5(string_agg(id||status||coalesce(result::text,''), ',' ORDER BY id)) FROM work_items),
 'traces', (SELECT json_object_agg(t, n) FROM (SELECT tenant_id t, count(*) n FROM traces GROUP BY 1) x),
 'trace_hash', (SELECT md5(string_agg(trace_id||status||tenant_id, ',' ORDER BY trace_id)) FROM traces),
 'spans', (SELECT count(*) FROM spans),
 'span_hash', (SELECT md5(string_agg(span_id||trace_id, ',' ORDER BY span_id)) FROM spans),
 'evaluations', (SELECT count(*) FROM evaluations),
 'eval_hash', (SELECT md5(string_agg(trace_id||metric||coalesce(verdict,''), ',' ORDER BY trace_id, metric, id))
               FROM evaluations),
 'audit', (SELECT count(*) FROM audit_log),
 'audit_hash', (SELECT md5(string_agg(id::text||action||result, ',' ORDER BY id)) FROM audit_log),
 'markers_max', (SELECT max(n) FROM dr_markers))"""


def snapshot(container: str) -> dict:
    return json.loads(psql(container, SNAP_SQL).splitlines()[-1])


def otlp(trace_hex: str, n: int = 5) -> bytes:
    req = ExportTraceServiceRequest()
    ss = req.resource_spans.add().scope_spans.add()
    t = time.time_ns()
    for _ in range(n):
        sp = ss.spans.add()
        sp.trace_id, sp.span_id, sp.name = bytes.fromhex(trace_hex), bytes.fromhex(secrets.token_hex(8)), "ext-step"
        sp.start_time_unix_nano, sp.end_time_unix_nano = t, t + 1000
    return req.SerializeToString()


def provision(c: httpx.Client, A: dict, tenant: str) -> dict:
    assert c.post("/api/admin/tenants", json={"id": tenant}, headers=A).status_code == 200
    out = {}
    for role in ("operator", "evaluator", "service_account"):
        sa = c.post(f"/api/tenants/{tenant}/principals", json={"kind": "service_account", "display_name": role},
                    headers=A).json()
        c.post(f"/api/tenants/{tenant}/members", json={"principal_id": sa["id"], "role": role}, headers=A)
        out[role] = {"authorization": "Bearer " + c.post(f"/api/tenants/{tenant}/tokens", json={
            "principal_id": sa["id"], "ttl_days": 1}, headers=A).json()["token"]}
    return out


def populate(c: httpx.Client, T: dict, runs: int, otlp_traces: int) -> None:
    ids = [c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}},
                  headers=T["operator"]).json()["id"] for _ in range(runs)]
    traces = []
    for i in ids:
        for _ in range(180):
            w = c.get(f"/api/v2/work/{i}", headers=T["operator"]).json()
            if w["status"] in ("succeeded", "failed", "dead_letter"):
                break
            time.sleep(0.5)
        assert w["status"] == "succeeded", w
        traces.append(w["result"]["trace_id"])
    for _ in range(otlp_traces):
        r = c.post("/v1/traces", content=otlp(secrets.token_hex(16)),
                   headers={**T["service_account"], "content-type": "application/x-protobuf"})
        assert r.status_code == 200 and r.headers.get("x-mao-ingested") == "5", r.text
    for tid in traces:
        assert c.post(f"/api/traces/{tid}/evaluate", json={}, headers=T["evaluator"]).status_code == 200


class Markers:
    """One row per second (owner role, plain table) -> exact measurement of how much was lost."""

    def __init__(self, container: str):
        self.container, self.n, self.last_ok = container, 0, None
        self.stop = threading.Event()
        self.th = threading.Thread(target=self.run, daemon=True)

    def run(self) -> None:
        while not self.stop.is_set():
            n = self.n + 1
            r = sh(["docker", "exec", self.container, "psql", "-U", "mao", "-d", "mao", "-AXqt", "-c",
                    f"INSERT INTO dr_markers(n, at) VALUES ({n}, clock_timestamp()) RETURNING at"], check=False)
            if r.returncode == 0 and r.stdout.strip():
                self.n, self.last_ok = n, r.stdout.strip().splitlines()[-1]  # database clock, not the host clock
            self.stop.wait(1.0)


def new_pg_from_backup(name: str, base: str, target: str) -> None:
    """NEW container, empty data dir, base backup + archive replay (deploy/dr/restore-pitr.sh)."""
    sh(["docker", "rm", "-f", name], check=False)
    sh(["docker", "volume", "rm", "-f", f"{name}-data"], check=False)
    sh(["docker", "run", "--rm", "-v", f"{name}-data:/var/lib/postgresql/data", "-v", f"{ARCHIVE_VOL}:/archive:ro",
        "-v", f"{ROOT / 'deploy/dr/restore-pitr.sh'}:/restore.sh:ro", "-e", "PGDATA=/var/lib/postgresql/data",
        "--entrypoint", "sh", "postgres:16-alpine", "/restore.sh", base, target])
    sh(["docker", "run", "-d", "--name", name, "--network", f"{P}_default", "--network-alias", "db-restored",
        "-e", f"POSTGRES_PASSWORD={ENV['MAO_PG_PASSWORD']}", "-v", f"{name}-data:/var/lib/postgresql/data",
        "-v", f"{ARCHIVE_VOL}:/archive:ro", "postgres:16-alpine"])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    sh(COMPOSE + ["down", "-v"], check=False)
    for x in ("mao-pitr-restore-a", "mao-pitr-restore-b"):
        sh(["docker", "rm", "-f", x], check=False)
        sh(["docker", "volume", "rm", "-f", f"{x}-data"], check=False)
    sh(COMPOSE + ["up", "-d", "--build"])
    url = f"http://127.0.0.1:{PORT}"
    wait_ready(url)
    REP["archive_settings"] = psql(DB, "SELECT string_agg(name||'='||setting, ' ') FROM pg_settings WHERE name IN "
                                       "('wal_level','archive_mode','archive_timeout','archive_command')")
    psql(DB, "CREATE TABLE dr_markers (n int PRIMARY KEY, at timestamptz NOT NULL)")
    # ---- 2. base backup
    t0 = time.time()
    base = sh(["docker", "exec", "-u", "postgres", DB, "sh", "/usr/local/bin/mao-base-backup"]).stdout.strip().splitlines()[-1]
    REP["phases"]["base_backup"] = {"path": base, "seconds": round(time.time() - t0, 1),
                                    "size": sh(["docker", "exec", DB, "du", "-sh", base]).stdout.split()[0]}
    # ---- 3. data through the API (after the base backup: everything must come back from WAL replay)
    boot = json.loads(sh(COMPOSE + ["run", "--rm", "--no-deps", "api", "python", "-m", "agent_observability", "admin",
                                    "bootstrap", "--name", "dr-admin", "--ttl-days", "1"]).stdout)
    A = {"authorization": f"Bearer {boot['token']}"}
    markers = Markers(DB)
    markers.th.start()
    with httpx.Client(base_url=url, timeout=120) as c:
        TA, TB = provision(c, A, "dr-a"), provision(c, A, "dr-b")
        populate(c, TA, runs=6, otlp_traces=20)
        populate(c, TB, runs=6, otlp_traces=20)
    time.sleep(2)
    # ---- 4. S1 at T1
    s1 = snapshot(DB)
    t1 = psql(DB, "SELECT clock_timestamp()")  # database clock: recovery targets are evaluated by the server
    REP["phases"]["snapshot_S1"] = {"t1": t1, "snapshot": s1}
    time.sleep(2)
    # ---- 5. disaster A: operator error
    psql(DB, "SET mao.tenant_id='*'; DELETE FROM evaluations WHERE trace_id IN (SELECT trace_id FROM traces WHERE "
             "tenant_id='dr-b'); DELETE FROM spans WHERE trace_id IN (SELECT trace_id FROM traces WHERE tenant_id='dr-b');"
             " DELETE FROM events WHERE trace_id IN (SELECT trace_id FROM traces WHERE tenant_id='dr-b'); "
             "DELETE FROM messages WHERE trace_id IN (SELECT trace_id FROM traces WHERE tenant_id='dr-b'); "
             "DELETE FROM checkpoints WHERE trace_id IN (SELECT trace_id FROM traces WHERE tenant_id='dr-b'); "
             "DELETE FROM traces WHERE tenant_id='dr-b'; DELETE FROM work_item_events WHERE item_id IN (SELECT id FROM "
             "work_items WHERE tenant_key='dr-b'); DELETE FROM work_items WHERE tenant_key='dr-b'")
    after_delete = snapshot(DB)
    REP["phases"]["disaster_A_operator_error"] = {"at": now(), "traces_after": after_delete["traces"],
                                                  "work_items_after": after_delete["work_items"]}
    # make sure the WAL containing T1 and the delete is archived before restoring
    psql(DB, "SELECT pg_switch_wal()")
    time.sleep(3)
    # ---- 6. PITR to T1 into a NEW container
    t0 = time.time()
    new_pg_from_backup("mao-pitr-restore-a", base, t1)
    replay_s = wait_pg("mao-pitr-restore-a")
    s1r = snapshot("mao-pitr-restore-a")
    eq = {k: s1r.get(k) == s1.get(k) for k in s1 if k != "markers_max"}
    REP["phases"]["pitr_to_T1"] = {"restore_and_replay_s": round(time.time() - t0, 1), "promote_wait_s": round(replay_s, 1),
                                   "restored": s1r, "equal_to_S1": eq,
                                   "markers_recovered_max": s1r.get("markers_max"), "markers_at_T1": s1.get("markers_max"),
                                   "pass": all(eq.values())}
    sh(["docker", "rm", "-f", "mao-pitr-restore-a"], check=False)
    # ---- 7. disaster B: destroy the primary's container + data volume while markers keep being written
    time.sleep(5)
    pre = snapshot(DB)
    kill_at = now()
    sh(["docker", "kill", DB])
    markers.stop.set()
    markers.th.join(5)
    last_written, last_written_at = markers.n, markers.last_ok
    sh(COMPOSE + ["rm", "-f", "-s", "db"], check=False)
    # AGENTS.md P3: verify the volume's identity (compose project label) before destroying it; PITR to T1 from
    # the base backup + archive was proven in phase 6 above, so the backup is known to be restorable
    label = sh(["docker", "volume", "inspect", "-f", '{{ index .Labels "com.docker.compose.project" }}',
                f"{P}_pgdata"]).stdout.strip()
    if label != P or not REP["phases"].get("pitr_to_T1", {}).get("pass"):
        raise SystemExit(f"refusing to destroy {P}_pgdata: project label {label!r}, PITR A pass="
                         f"{REP['phases'].get('pitr_to_T1', {}).get('pass')}")
    REP["phases"]["volume_identity_verified"] = {"volume": f"{P}_pgdata", "compose_project": label}
    sh(["docker", "volume", "rm", "-f", f"{P}_pgdata"])
    REP["phases"]["disaster_B_data_loss"] = {"killed_at": kill_at, "last_marker_written": last_written,
                                             "last_marker_written_at": last_written_at, "pre_kill_snapshot": pre}
    # ---- 8. restore latest into a NEW container and point the API at it
    t0 = time.time()
    new_pg_from_backup("mao-pitr-restore-b", base, "latest")
    wait_pg("mao-pitr-restore-b")
    got = psql("mao-pitr-restore-b", "SELECT coalesce(max(n),0)||' '||coalesce(max(at)::text,'') FROM dr_markers").split(" ", 1)
    sb = snapshot("mao-pitr-restore-b")
    db_ready_s = time.time() - t0
    # API + workers against the restored database (connection strings switched, as in the runbook)
    sh(COMPOSE + ["stop", "api", "worker"], check=False)
    url_db = f"postgresql+psycopg://mao_app:{ENV['MAO_APP_DB_PASSWORD']}@db-restored:5432/mao"
    gt_db = f"postgresql+psycopg://mao_app:{ENV['MAO_APP_DB_PASSWORD']}@db-restored:5432/mao_ground_truth"
    sh(["docker", "rm", "-f", "mao-pitr-api-restored"], check=False)
    img = sh(["docker", "inspect", "-f", "{{.Config.Image}}", f"{P}-api-1"]).stdout.strip()
    sh(["docker", "run", "-d", "--name", "mao-pitr-api-restored", "--network", f"{P}_default", "-p", "127.0.0.1:18008:8000",
        "-e", "MAO_ENV=production", "-e", "MAO_AUTO_MIGRATE=0", "-e", "MAO_INPROCESS_WORKER=0", "-e",
        "MAO_ALLOW_FAULT_INJECTION=0", "-e", "MAO_AUTH_MODE=token", "-e", f"MAO_DB_URL={url_db}", "-e",
        f"MAO_GROUND_TRUTH_DB_URL={gt_db}", img])
    wait_ready("http://127.0.0.1:18008")
    rto = time.time() - t0
    with httpx.Client(base_url="http://127.0.0.1:18008", timeout=60) as c:
        api_ok = c.get("/api/whoami", headers=A).status_code
        a_traces = c.get("/api/traces", params={"limit": 200}, headers=TA["evaluator"]).json()["total"]
        b_traces = c.get("/api/traces", params={"limit": 200}, headers=TB["evaluator"]).json()["total"]
    lost = last_written - int(got[0])
    lost_s = None
    if got[1]:
        lost_s = (datetime.fromisoformat(last_written_at.replace(" ", "T"))
                  - datetime.fromisoformat(got[1].replace(" ", "T"))).total_seconds()
    REP["phases"]["restore_latest"] = {
        "db_restore_and_replay_s": round(db_ready_s, 1), "rto_to_api_ready_s": round(rto, 1),
        "last_marker_recovered": int(got[0]), "last_marker_recovered_at": got[1], "markers_lost": lost,
        "rpo_measured_s": lost_s, "restored_snapshot": sb, "api_whoami_admin": api_ok,
        "tenant_a_traces_via_api": a_traces, "tenant_b_traces_via_api": b_traces,
        "note": "tenant B was deleted by disaster A before the data loss; the latest state correctly has no B traces"}
    REP["verdicts"] = {
        "pitr_to_point_in_time_exact": REP["phases"]["pitr_to_T1"]["pass"],
        "rpo_seconds": lost_s, "rpo_target_s": 300, "rpo_pass": lost_s is not None and lost_s <= 300,
        "rto_seconds": round(rto, 1), "rto_target_s": 3600, "rto_pass": rto <= 3600 and api_ok == 200,
    }
    dest = OUT / os.environ.get("MAO_PITR_OUT", f"pitr_drill_{time.strftime('%Y%m%dT%H%M%S')}.json")
    if dest.exists():  # D-064
        dest = dest.with_name(dest.stem + f"_{os.getpid()}.json")
    dest.write_text(json.dumps(REP, indent=1, default=str), encoding="utf-8")
    print("->", dest)
    print(json.dumps(REP["verdicts"], indent=1))
    for x in ("mao-pitr-api-restored", "mao-pitr-restore-b"):
        sh(["docker", "rm", "-f", x], check=False)
    sh(COMPOSE + ["down", "-v"], check=False)
    for x in ("mao-pitr-restore-a", "mao-pitr-restore-b"):
        sh(["docker", "volume", "rm", "-f", f"{x}-data"], check=False)
    return 0 if all(v for k, v in REP["verdicts"].items() if k.endswith(("_pass", "_exact"))) else 1


if __name__ == "__main__":
    raise SystemExit(main())
