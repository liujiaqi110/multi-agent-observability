"""Compare two perf_run.py measurements (same frozen load profile) -> markdown + json.

    python experiments/rc2/perf/compare_runs.py m0-rc1-fresh m1-rc2-async
Writes experiments/rc2/perf/runs/compare_<a>_vs_<b>.{json,md}.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

RUNS = Path(__file__).resolve().parent / "runs"
EPS = ("list_traces", "get_work", "enqueue_work", "otlp_batch")


def mem_mib(s: str) -> float:
    m = re.match(r"([\d.]+)\s*([KMG]i?B)", s)
    if not m:
        return 0.0
    v, u = float(m.group(1)), m.group(2)
    return v * {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "KB": 1 / 1000, "MB": 1, "GB": 1000}.get(u, 1)


def load(label: str) -> dict:
    d = RUNS / label
    lt = json.loads((d / "loadtest.json").read_text(encoding="utf-8"))
    st = json.loads((d / "statements.json").read_text(encoding="utf-8"))
    wa = json.loads((d / "waits.json").read_text(encoding="utf-8"))
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    res: dict = {}
    for r in lt["resources"]:
        c = r["container"].split("-", 2)[-1]
        x = res.setdefault(c, {"cpu": [], "mem": []})
        x["cpu"].append(r["cpu_pct"])
        x["mem"].append(mem_mib(r["mem"]))
    resources = {c: {"cpu_pct_mean": round(sum(v["cpu"]) / len(v["cpu"]), 1), "cpu_pct_max": round(max(v["cpu"]), 1),
                     "mem_mib_max": round(max(v["mem"]), 1)} for c, v in res.items()}
    return {"label": label, "meta": meta, "phases": lt["phases"], "otlp": lt["otlp"], "work": lt["work"],
            "verdicts": lt["verdicts"], "slo_sha": lt["slo_config_sha256"], "drain_after_load_s": lt["drain_after_load_s"],
            "statements_calls": sum(s["calls"] for s in st), "statements_total_ms": round(sum(s["total_ms"] for s in st)),
            "top_statements": [(s["query"][:90], s["calls"], s["total_ms"]) for s in st[:8]],
            "waits": wa["active_backend_seconds_by_wait"], "max_lock_waiters": wa["max_lock_waiters"],
            "resources": resources}


def main(a: str, b: str) -> None:
    A, B = load(a), load(b)
    assert A["slo_sha"] == B["slo_sha"], "different load profiles: not comparable"
    lines = [f"# {a} vs {b}", "", f"SLO/load profile sha256 `{A['slo_sha'][:16]}` (identical in both runs).", "",
             f"| phase | endpoint | {a} p50/p95/p99 ms | {b} p50/p95/p99 ms | {a} 5xx/429/shed | {b} 5xx/429/shed |",
             "|---|---|---|---|---|---|"]
    for ph in A["phases"]:
        for ep in EPS:
            x, y = A["phases"][ph].get(ep), B["phases"][ph].get(ep)
            if not x or not y:
                continue

            def f(z):
                return f"{z['p50_ms']:.1f} / {z['p95_ms']:.1f} / {z['p99_ms']:.1f}"

            def e(z):
                return f"{z['5xx']}/{z['429']}/{z['shed']}"

            lines.append(f"| {ph} | {ep} | {f(x)} | {f(y)} | {e(x)} | {e(y)} |")
    lines += ["", "| metric | " + a + " | " + b + " |", "|---|---|---|"]
    rows = [("verdicts", A["verdicts"], B["verdicts"]), ("trace completeness (OTLP)", A["otlp"], B["otlp"]),
            ("work", A["work"], B["work"]), ("drain after load (s)", round(A["drain_after_load_s"], 2),
                                             round(B["drain_after_load_s"], 2)),
            ("pg_stat_statements calls (sum)", A["statements_calls"], B["statements_calls"]),
            ("pg_stat_statements total ms (sum)", A["statements_total_ms"], B["statements_total_ms"]),
            ("max lock waiters", A["max_lock_waiters"], B["max_lock_waiters"]),
            ("active backend seconds by wait", A["waits"], B["waits"]), ("resources", A["resources"], B["resources"]),
            ("image / commit", f"{A['meta']['image']} {A['meta']['git_head'][:8]}",
             f"{B['meta']['image']} {B['meta']['git_head'][:8]}")]
    for name, x, y in rows:
        lines.append(f"| {name} | `{json.dumps(x)}` | `{json.dumps(y)}` |")
    out = RUNS / f"compare_{a}_vs_{b}"
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    out.with_suffix(".json").write_text(json.dumps({"a": A, "b": B}, indent=1), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
