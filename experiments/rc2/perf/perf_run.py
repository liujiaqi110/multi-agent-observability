"""One reproducible performance measurement (rc.2).

  1. destroy + recreate the isolated compose project ``mao-perf`` (empty volumes) running image ``--image``
  2. bootstrap an admin, provision tenant ``load`` with an operator service account (same as v1.6)
  3. run the FROZEN load profile (experiments/v1.6/loadtest.py, configs/v1.6/slo.yaml unchanged)
  4. during the load: sample pg_stat_activity wait events / lock waits every second
  5. afterwards: top statements from pg_stat_statements, row counts, container resources
Writes experiments/rc2/perf/runs/<label>/ (loadtest json, waits.json, statements.json, meta.json).

    python experiments/rc2/perf/perf_run.py --image mao:rc2-app --label head-before
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[3]
P = "mao-perf"
PORT = "18006"
COMPOSE: list[str] = []


def set_project(name: str) -> None:
    global P, COMPOSE
    P = name
    COMPOSE = ["docker", "compose", "-f", str(ROOT / "docker-compose.prod.yml"), "-f",
               str(ROOT / "experiments/rc2/perf/compose.perf.yml"), "-p", P]


set_project(P)


def sh(args, env=None, check=True, **kw) -> subprocess.CompletedProcess:
    r = subprocess.run(args, capture_output=True, text=True, env={**os.environ, **(env or {}), "MSYS_NO_PATHCONV": "1"},
                       **kw)
    if check and r.returncode != 0:
        raise RuntimeError(f"{args[:6]} -> {r.returncode}: {r.stderr[-1500:]}")
    return r


def psql(q: str) -> str:
    return sh(["docker", "exec", f"{P}-db-1", "psql", "-U", "mao", "-d", "mao", "-AXqt", "-c", q]).stdout


def sample_waits(stop: threading.Event, out: list) -> None:
    q = ("SELECT coalesce(wait_event_type,'CPU/none')||':'||coalesce(wait_event,'-')||'|'||state FROM pg_stat_activity "
         "WHERE datname='mao' AND pid<>pg_backend_pid() AND state<>'idle'")
    while not stop.is_set():
        try:
            rows = [r for r in psql(q).splitlines() if r]
            locks = psql("SELECT count(*) FROM pg_locks WHERE NOT granted").strip()
            out.append({"t": time.time(), "active": Counter(rows), "lock_waiters": int(locks or 0)})
        except Exception as exc:  # noqa: BLE001 - sampling must not abort the run
            out.append({"t": time.time(), "error": str(exc)[:200]})
        stop.wait(1.0)


def pyspy(out: Path, delay_s: float, duration_s: int) -> None:
    """Sample one worker process and one API child process during step_100 (sidecar sharing the PID namespace)."""
    time.sleep(delay_s)
    targets = {"worker": (f"{P}-worker-1", "1")}
    ps = sh(["docker", "top", f"{P}-api-1", "-o", "pid,ppid,args"], check=False).stdout.splitlines()[1:]
    host_child = next((ln.split()[0] for ln in ps if "multiprocessing" in ln and "resource_tracker" not in ln), None)
    if host_child:  # docker top shows host pids; inside the namespace the first uvicorn child is pid 7..12
        inner = sh(["docker", "run", "--rm", f"--pid=container:{P}-api-1", "--entrypoint", "sh", "mao-pyspy", "-c",
                    r"for d in /proc/[0-9]*; do tr '\0' ' ' < $d/cmdline 2>/dev/null | grep -q 'multiprocessing.spawn' "
                    "&& { echo ${d#/proc/}; break; }; done"],
                   check=False).stdout.strip()
        if inner:
            targets["api"] = (f"{P}-api-1", inner)
    procs = []
    for name, (ctr, pid) in targets.items():
        procs.append(subprocess.Popen(["docker", "run", "--rm", f"--pid=container:{ctr}", "--cap-add", "SYS_PTRACE",
                                       "-v", f"{out}:/out", "mao-pyspy", "record", "--pid", pid, "--duration",
                                       str(duration_s), "--rate", "50", "--format", "raw", "--output",
                                       f"/out/pyspy_{name}.txt", "--nonblocking"],
                                      stdout=subprocess.DEVNULL, stderr=open(out / f"pyspy_{name}.err", "w"),
                                      env={**os.environ, "MSYS_NO_PATHCONV": "1"}))
    for pr in procs:
        pr.wait()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--extra-env", action="append", default=[], help="KEY=VALUE passed to compose (e.g. pool sizes)")
    ap.add_argument("--workers", type=int, default=0,
                    help="worker containers (docker compose --scale worker=N); 0 = compose default (2)")
    ap.add_argument("--soak-minutes", type=float, default=0)
    ap.add_argument("--pyspy", action="store_true", help="sample worker + api with py-spy during step_100")
    ap.add_argument("--project", default="mao-perf", help="compose project (default: isolated mao-perf)")
    ap.add_argument("--keep-data", action="store_true",
                    help="run on the project's EXISTING volumes (no down -v before/after); needs the password files")
    ap.add_argument("--pg-password-file")
    ap.add_argument("--app-password-file")
    args = ap.parse_args()
    out = ROOT / "experiments/rc2/perf/runs" / args.label
    if out.exists():  # D-064: never delete or overwrite earlier evidence
        raise SystemExit(f"{out} exists; pick a new --label")
    out.mkdir(parents=True)
    set_project(args.project)
    if args.keep_data:
        env = {"MAO_PG_PASSWORD": Path(args.pg_password_file).read_text().strip(),
               "MAO_APP_DB_PASSWORD": Path(args.app_password_file).read_text().strip()}
    else:
        env = {"MAO_PG_PASSWORD": secrets.token_urlsafe(18), "MAO_APP_DB_PASSWORD": secrets.token_urlsafe(18)}
    env |= {"MAO_HTTP_PORT": PORT, "MAO_IMAGE": args.image}
    for kv in args.extra_env:
        k, v = kv.split("=", 1)
        env[k] = v
    meta = {"image": args.image, "image_id": sh(["docker", "image", "inspect", "-f", "{{.Id}}", args.image]).stdout.strip(),
            "git_head": sh(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).stdout.strip(),
            "extra_env": args.extra_env, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "project": args.project, "keep_data": args.keep_data, "workers": args.workers or "compose default (2)"}
    sh(COMPOSE + (["down"] if args.keep_data else ["down", "-v"]), env=env, check=False)
    t0 = time.time()
    sh(COMPOSE + ["up", "-d", "--no-build"] + (["--scale", f"worker={args.workers}"] if args.workers else []), env=env)
    url = f"http://127.0.0.1:{PORT}"
    for _ in range(180):
        try:
            if httpx.get(url + "/api/ready", timeout=3).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)
    meta["ready_after_s"] = round(time.time() - t0, 1)
    boot = json.loads(sh(COMPOSE + ["run", "--rm", "--no-deps", "api", "python", "-m", "agent_observability", "admin",
                                    "bootstrap", "--name", "perf-admin", "--ttl-days", "1"]
                            + (["--force"] if args.keep_data else []), env=env).stdout)
    A = {"authorization": f"Bearer {boot['token']}"}
    with httpx.Client(base_url=url, timeout=30) as c:
        assert c.post("/api/admin/tenants", json={"id": "load"}, headers=A).status_code in (200, 409)
        sa = c.post("/api/tenants/load/principals", json={"kind": "service_account", "display_name": "loadgen"},
                    headers=A).json()
        assert c.post("/api/tenants/load/members", json={"principal_id": sa["id"], "role": "operator"},
                      headers=A).status_code == 200
        tok = c.post("/api/tenants/load/tokens", json={"principal_id": sa["id"], "ttl_days": 1}, headers=A).json()["token"]
    psql("CREATE EXTENSION IF NOT EXISTS pg_stat_statements; SELECT pg_stat_statements_reset();")
    waits: list = []
    stop = threading.Event()
    th = threading.Thread(target=sample_waits, args=(stop, waits), daemon=True)
    th.start()
    if args.pyspy:
        threading.Thread(target=pyspy, args=(out, 165, 60), daemon=True).start()
    cmd = [sys.executable, str(ROOT / "experiments/v1.6/loadtest.py")]
    if args.soak_minutes:
        cmd += ["--soak-minutes", str(args.soak_minutes)]
    meta["counts_before"] = {t_: int(psql(f"SET mao.tenant_id='*'; SELECT count(*) FROM {t_}").split()[-1])
                             for t_ in ("traces", "spans", "events", "work_items")}
    # D-059: the load script reads completeness and container resources of MAO_LOAD_PROJECT (it defaulted to
    # mao-prodtest, so the first M0 run measured a stopped stack: completeness 0, no resources)
    lt = sh(cmd, env={"MAO_LOAD_URL": url, "MAO_LOAD_TOKEN": tok, "MAO_LOAD_PROJECT": P,
                      "PYTHONPATH": str(ROOT / "src")}, check=False,
            timeout=7200)
    stop.set()
    th.join(5)
    (out / "loadtest.out").write_text(lt.stdout[-20000:], encoding="utf-8")
    (out / "loadtest.err").write_text(lt.stderr[-20000:], encoding="utf-8")
    produced = sorted((ROOT / "experiments/v1.6/logs").glob("load_*.json"), key=lambda p: p.stat().st_mtime)[-1]
    shutil.move(str(produced), out / "loadtest.json")
    stm = psql("SELECT json_agg(t) FROM (SELECT left(regexp_replace(query, '\\s+', ' ', 'g'), 220) AS query, calls, "
               "round(total_exec_time::numeric, 1) AS total_ms, round(mean_exec_time::numeric, 3) AS mean_ms, rows, "
               "shared_blks_hit, shared_blks_read FROM pg_stat_statements WHERE dbid = (SELECT oid FROM pg_database "
               "WHERE datname='mao') ORDER BY total_exec_time DESC LIMIT 40) t")
    (out / "statements.json").write_text(json.dumps(json.loads(stm or "[]"), indent=1), encoding="utf-8")
    agg = Counter()
    for s in waits:
        for k, v in (s.get("active") or {}).items():
            agg[k] += v
    (out / "waits.json").write_text(json.dumps({"samples": len(waits), "active_backend_seconds_by_wait": agg.most_common(),
                                                "max_lock_waiters": max((s.get("lock_waiters", 0) for s in waits),
                                                                        default=0),
                                                "series": waits[::5]}, indent=1, default=str), encoding="utf-8")
    meta["counts"] = {t: int(psql(f"SET mao.tenant_id='*'; SELECT count(*) FROM {t}").split()[-1])
                      for t in ("traces", "spans", "events", "work_items")}
    meta["work_status"] = psql("SELECT json_object_agg(status, n) FROM (SELECT status, count(*) n FROM work_items "
                               "GROUP BY status) x").strip()
    meta["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    (out / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    sh(COMPOSE + (["down"] if args.keep_data else ["down", "-v"]), env=env, check=False)
    v = json.loads((out / "loadtest.json").read_text(encoding="utf-8"))["verdicts"]
    print(json.dumps({k: x.get("status") for k, x in v.items()}), "->", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
