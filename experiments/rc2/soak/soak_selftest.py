"""rc.2 P5: self-test of soak_runner.py against a REAL stack (isolated compose project ``mao-perf``, empty volumes,
fresh random passwords, torn down afterwards). NOT a soak result: it only shows that the runner drives the frozen
load, records segments, reconciles OTLP completeness and stops/resumes safely.

  run 1: --hours 0.05 --segment-minutes 1   (about 3 one-minute segments)
  run 2: same --out, a STOP file is created after ~70 s -> the current segment finishes, exit 0, stopped_reason
         "stop_file"; the gap since run 1 is recorded as an interruption (never reported as continuous)

    python experiments/rc2/soak/soak_selftest.py --image mao:rc2-d073 --out experiments/rc2/soak/runs/selftest-<label>
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "experiments" / "rc2" / "perf"))
import perf_run as PR  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        raise SystemExit(f"{out} exists (D-064)")
    PR.set_project("mao-perf")
    env = {"MAO_PG_PASSWORD": secrets.token_urlsafe(18), "MAO_APP_DB_PASSWORD": secrets.token_urlsafe(18),
           "MAO_HTTP_PORT": PR.PORT, "MAO_IMAGE": a.image, "MAO_PG_ARCHIVE": "0"}
    res: dict = {"image": a.image, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "runs": []}
    try:
        PR.sh(PR.COMPOSE + ["down", "-v"], env=env, check=False)
        PR.sh(PR.COMPOSE + ["up", "-d", "--no-build"], env=env)
        url = f"http://127.0.0.1:{PR.PORT}"
        for _ in range(180):
            try:
                if httpx.get(url + "/api/ready", timeout=3).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        boot = json.loads(PR.sh(PR.COMPOSE + ["run", "--rm", "--no-deps", "api", "python", "-m", "agent_observability",
                                              "admin", "bootstrap", "--name", "soak-admin", "--ttl-days", "1"],
                                env=env).stdout)
        A = {"authorization": f"Bearer {boot['token']}"}
        with httpx.Client(base_url=url, timeout=30) as c:
            assert c.post("/api/admin/tenants", json={"id": "load"}, headers=A).status_code in (200, 409)
            sa = c.post("/api/tenants/load/principals", json={"kind": "service_account", "display_name": "soak"},
                        headers=A).json()
            assert c.post("/api/tenants/load/members", json={"principal_id": sa["id"], "role": "operator"},
                          headers=A).status_code == 200
            tok = c.post("/api/tenants/load/tokens", json={"principal_id": sa["id"], "ttl_days": 1},
                         headers=A).json()["token"]
        renv = {**os.environ, "MAO_LOAD_URL": url, "MAO_LOAD_TOKEN": tok, "MAO_LOAD_PROJECT": PR.P,
                "PYTHONPATH": str(ROOT / "src")}
        cmd = [sys.executable, str(ROOT / "experiments/rc2/soak/soak_runner.py"), "--out", str(out), "--hours", "0.05",
               "--segment-minutes", "1", "--min-free-gb", "20"]
        t0 = time.time()
        r1 = subprocess.run(cmd, env=renv, capture_output=True, text=True, encoding="utf-8", errors="replace")
        res["runs"].append({"run": 1, "exit": r1.returncode, "seconds": round(time.time() - t0, 1),
                            "stderr_tail": r1.stderr[-800:]})
        time.sleep(20)  # a gap -> must be recorded as an interruption on resume
        stopper = threading.Timer(70, lambda: (out / "STOP").write_text("", encoding="utf-8"))
        stopper.start()
        t0 = time.time()
        r2 = subprocess.run(cmd[:-6] + ["--hours", "0.1", "--segment-minutes", "1", "--min-free-gb", "20"], env=renv,
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        stopper.cancel()
        res["runs"].append({"run": 2, "exit": r2.returncode, "seconds": round(time.time() - t0, 1),
                            "stderr_tail": r2.stderr[-800:]})
        st = json.loads((out / "state.json").read_text(encoding="utf-8"))
        segs = [json.loads(x) for x in (out / "segments.ndjson").read_text(encoding="utf-8").splitlines()]
        res["state"] = st
        res["segments"] = [{k: s.get(k) for k in ("segment", "seconds", "requests_sent", "5xx", "otlp_spans_accepted",
                                                  "otlp_spans_stored", "completeness", "work_enqueued",
                                                  "disk_free_gb")} for s in segs]
        res["checks"] = {
            "run1_completed": r1.returncode == 0 and len(segs) >= 3,
            "all_segments_complete": all((s.get("completeness") or 0) >= 0.999 for s in segs),
            "no_5xx": all(s.get("5xx", 1) == 0 for s in segs),
            "stop_file_honoured": r2.returncode == 0 and st.get("stopped_reason") == "stop_file",
            "gap_recorded_as_interruption": bool(st.get("interruptions")) and st.get("continuous") is False,
        }
        res["pass"] = all(res["checks"].values())
    finally:
        PR.sh(PR.COMPOSE + ["down", "-v"], env=env, check=False)
        out.mkdir(parents=True, exist_ok=True)
        (out / "selftest.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    print(json.dumps(res.get("checks"), indent=1), "pass=", res.get("pass"))
    return 0 if res.get("pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())
