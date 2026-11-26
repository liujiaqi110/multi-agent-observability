"""Code-rollback drill on the isolated stack (project mao-prodtest): run an OLDER release image against the CURRENT
database (schema at the current head) and check that it serves: readiness, token auth, trace query, enqueue,
and that a current-version worker still executes what the old API enqueued. Then restore the current API.

    MAO_DRILL_TOKEN=<operator token> MAO_APP_DB_PASSWORD=... python experiments/v1.6/rollback_drill.py <ref> [<ref> ...]

Each <ref> is a git commit; its tree is exported with `git archive` into the scratch dir given by MAO_DRILL_TMP and
built as image mao-rollback:<ref>. Writes experiments/v1.6/logs/rollback_drill.json.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
P = "mao-prodtest"
TOKEN = os.environ["MAO_DRILL_TOKEN"]
APP_PW = os.environ["MAO_APP_DB_PASSWORD"]
TMP = Path(os.environ.get("MAO_DRILL_TMP") or tempfile.mkdtemp(prefix="mao-rollback-"))
PORT = 18003
REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."


def sh(*a, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(list(a), capture_output=True, text=True, env={**os.environ, "MSYS_NO_PATHCONV": "1"}, **kw)


def build(ref: str) -> str:
    src = TMP / ref
    if not src.exists():
        arc = TMP / f"{ref}.tar"
        r = sh("git", "-C", str(ROOT), "archive", "-o", str(arc), ref)
        assert r.returncode == 0, r.stderr
        src.mkdir(parents=True)
        with tarfile.open(arc) as t:
            t.extractall(src, filter="data")
    tag = f"mao-rollback:{ref}"
    r = sh("docker", "build", "-t", tag, str(src))
    if r.returncode != 0 and "target" not in r.stderr:
        raise RuntimeError(r.stderr[-2000:])
    return tag


def run_old_api(tag: str) -> str:
    name = f"mao-rollback-api-{tag.split(':')[1]}"
    sh("docker", "rm", "-f", name)
    url = f"postgresql+psycopg://mao_app:{APP_PW}@db:5432/mao"
    gt = f"postgresql+psycopg://mao_app:{APP_PW}@db:5432/mao_ground_truth"
    r = sh("docker", "run", "-d", "--name", name, "--network", f"{P}_default", "-p", f"127.0.0.1:{PORT}:8000",
           "-e", "MAO_ENV=production", "-e", "MAO_AUTO_MIGRATE=0", "-e", "MAO_INPROCESS_WORKER=0",
           "-e", "MAO_ALLOW_FAULT_INJECTION=0", "-e", "MAO_AUTH_MODE=token", "-e", f"MAO_DB_URL={url}",
           "-e", f"MAO_GROUND_TRUTH_DB_URL={gt}", "-e", "MAO_MODEL_PROVIDER=mock", tag)
    assert r.returncode == 0, r.stderr
    return name


def probe(name: str) -> dict:
    out: dict = {}
    h = {"authorization": f"Bearer {TOKEN}"}
    with httpx.Client(base_url=f"http://127.0.0.1:{PORT}", timeout=30) as c:
        t0 = time.time()
        while time.time() - t0 < 120:
            try:
                r = c.get("/api/ready")
                out["ready_status"], out["ready"] = r.status_code, r.json()
                if r.status_code == 200:
                    break
            except Exception as exc:  # noqa: BLE001 - container still starting
                out["ready_error"] = type(exc).__name__
            time.sleep(2)
        out["ready_after_s"] = round(time.time() - t0, 1)
        out["whoami"] = c.get("/api/whoami", headers=h).status_code
        out["list_traces"] = c.get("/api/traces", params={"limit": 5}, headers=h).status_code
        r = c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}}, headers=h)
        out["enqueue"] = r.status_code
        item = r.json().get("id") if r.status_code == 200 else None
    out["logs_tail"] = sh("docker", "logs", "--tail", "5", name).stderr[-600:]
    # the item enqueued by the OLD api is executed by the CURRENT workers (mixed-version window during a rollback)
    if item:
        with httpx.Client(base_url="http://127.0.0.1:18001", timeout=30) as c:
            for _ in range(90):
                st = c.get(f"/api/v2/work/{item}", headers=h).json().get("status")
                if st in ("succeeded", "failed", "dead_letter"):
                    break
                time.sleep(1)
        out["old_api_item_status_by_current_worker"] = st
    sh("docker", "rm", "-f", name)
    return out


def main() -> int:
    rep = {"schema": sh("docker", "exec", f"{P}-db-1", "psql", "-U", "mao", "-d", "mao", "-Atc",
                        "SELECT max(version) FROM schema_migrations").stdout.strip(), "refs": {}}
    for ref in sys.argv[1:]:
        t0 = time.time()
        tag = build(ref)
        res = probe(run_old_api(tag))
        res["build_and_probe_s"] = round(time.time() - t0, 1)
        res["pass"] = (res.get("ready_status") == 200 and res["whoami"] == 200 and res["list_traces"] == 200
                       and res["enqueue"] == 200 and res.get("old_api_item_status_by_current_worker") == "succeeded")
        rep["refs"][ref] = res
        print(ref, json.dumps(res, default=str)[:600], flush=True)
    out = ROOT / "experiments" / "v1.6" / "logs" / "rollback_drill.json"
    out.write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    return 0 if all(r["pass"] for r in rep["refs"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
