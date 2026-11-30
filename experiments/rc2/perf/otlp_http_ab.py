"""rc.2 P2: OTLP P50 regression at the HTTP level -- rc.1 source vs current source, same host, same isolated PG.

The in-process ablation (otlp_ablation.py) found only ~1.4 ms of the ~5.8 ms M0->M1 P50 gap in the data path. This
script measures the whole HTTP request: each variant starts ``mao serve`` (one process, development auth, auto
migration on an emptied schema) from the given source tree, sends ``--n`` sequential OTLP batches (frozen payload
``otlp_batch(20)``, keep-alive client, after warm-up) and records client latency plus the server-side handler
histogram. Variants run in ABAB order (``--rounds``) so drift affects both sides.

  rc1            source of tag v2.0-rc.1 (bce6473, extracted with git archive into a temp dir)
  head           current source
  head_nolimit   current source, MAO_MAX_SPANS_PER_TRACE=0 (span-limit lookup off)
  head_noinfl    current source, MAO_API_MAX_INFLIGHT=0 (in-flight middleware off)

    python experiments/rc2/perf/otlp_http_ab.py --out experiments/rc2/perf/runs/otlp-http-ab-<label>.json
"""

from __future__ import annotations

import argparse
import io
import json
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "experiments" / "rc2" / "async" / "p1"))
sys.path.insert(0, str(ROOT / "experiments" / "rc2" / "perf"))
import common as C  # noqa: E402
from otlp_ablation import _loadtest, stats  # noqa: E402

PORT = 18931
BASE = f"http://127.0.0.1:{PORT}"


def rc1_tree() -> Path:
    d = Path(tempfile.mkdtemp(prefix="mao-rc1-src-"))
    tar = subprocess.run(["git", "archive", "bce6473", "src"], cwd=ROOT, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(d, filter="data")
    return d / "src"


def run_variant(name: str, src: Path, extra: dict, n: int, warm: int, lt, logd: Path) -> dict:
    C.reset_db()
    env = {**C.worker_env({"MAO_INPROCESS_WORKER": "0", "MAO_ENV": "development", **extra}), "PYTHONPATH": str(src)}
    p = subprocess.Popen([C.PY, "-m", "agent_observability", "serve", "--host", "127.0.0.1", "--port", str(PORT)],
                         env=env, cwd=src.parent, stdout=open(logd / f"{name}.out", "a"),
                         stderr=open(logd / f"{name}.err", "a"),
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        for _ in range(240):
            try:
                if httpx.get(BASE + "/api/ready", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        lat, codes = [], {}
        with httpx.Client(base_url=BASE, timeout=30) as c:
            for i in range(warm + n):
                body, _ = lt.otlp_batch(20)
                t0 = time.perf_counter()
                r = c.post("/v1/traces", content=body, headers={"content-type": "application/x-protobuf"})
                ms = (time.perf_counter() - t0) * 1000
                codes[r.status_code] = codes.get(r.status_code, 0) + 1
                if i >= warm:
                    lat.append(ms)
            hist = [ln for ln in c.get("/metrics").text.splitlines()
                    if ln.startswith(("mao_http_request_duration_seconds_sum", "mao_http_request_duration_seconds_count"))
                    and "/v1/traces" in ln]
        return {**stats(lat), "codes": codes, "server_hist": hist}
    finally:
        C.graceful_stop(p)
        try:
            p.wait(20)
        except subprocess.TimeoutExpired:
            p.kill()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=400)
    ap.add_argument("--warm", type=int, default=50)
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        raise SystemExit(f"{out} exists (D-064)")
    C.require_pg()
    lt = _loadtest()
    logd = out.parent / (out.stem + "_logs")
    logd.mkdir(parents=True, exist_ok=True)
    rc1 = rc1_tree()
    variants = [("rc1", rc1, {}), ("head", ROOT / "src", {}),
                ("head_nolimit", ROOT / "src", {"MAO_MAX_SPANS_PER_TRACE": "0"}),
                ("head_noinfl", ROOT / "src", {"MAO_API_MAX_INFLIGHT": "0"})]
    res: dict = {"meta": {**C.env_meta(), "n": a.n, "warm": a.warm, "rounds": a.rounds, "rc1_src": "git archive "
                          "bce6473 src"}, "rounds": []}
    for r in range(a.rounds):
        rnd = {}
        for name, src, extra in (variants if r % 2 == 0 else list(reversed(variants))):
            rnd[name] = run_variant(name, src, extra, a.n, a.warm, lt, logd)
            print(r, name, rnd[name]["p50_ms"], rnd[name]["p95_ms"], rnd[name]["codes"], flush=True)
        res["rounds"].append(rnd)
    res["p50_median_over_rounds"] = {v[0]: statistics.median(rd[v[0]]["p50_ms"] for rd in res["rounds"])
                                     for v in variants}
    out.write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    print(json.dumps(res["p50_median_over_rounds"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
