"""D-076 attribution of the intermittent test failure (analysis only -- the attribution algorithm is NOT changed,
AGENTS.md §8). Hypothesis: under CPU contention a mock tool call exceeds the runtime's default tool timeout (0.25 s),
the span errors (error:timeout), the run retries, and graph_attribution correctly reports an anomaly -> "fault" on a
run the test assumes to be clean.

Runs every fault-free DEV sample ``--rounds`` times (a) on an idle machine and (b) with ``--stress`` busy processes,
records per run: verdict, outcome, error spans by type, retries, max tool-span duration. SQLite in a temp dir.

    python experiments/rc2/d076/d076_repro.py --rounds 5 --stress 0 --out <new json>
    python experiments/rc2/d076/d076_repro.py --rounds 5 --stress 16 --out <new json>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import multiprocessing as mp
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))


def burn(stop):
    while not stop.is_set():
        sum(i * i for i in range(20000))


async def run(rounds: int) -> list[dict]:
    from agent_observability.attribution.methods import TraceData, graph_attribution
    from agent_observability.benchmark import datasets
    from agent_observability.config import Settings
    from agent_observability.context import build_context
    from agent_observability.providers import MockProvider
    from agent_observability.runtime.contracts import TaskInput
    from agent_observability.runtime.runner import RunOptions, run_task

    DEV, PLANS = datasets.load_samples("dev"), datasets.load_fault_plans("dev")  # as in tests/integration/test_runtime.py

    tmp = Path(tempfile.mkdtemp(prefix="d076-"))
    ctx = build_context(Settings(db_url=f"sqlite:///{(tmp / 'a.db').as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(tmp / 'g.db').as_posix()}"))
    out = []
    for r in range(rounds):
        for s in [x for x in DEV if not PLANS[x["sample_id"]]]:
            res = await run_task(ctx.tel, ctx.store, TaskInput(task_id=s["sample_id"], request=s["request"]),
                                 RunOptions(provider=MockProvider(), seed=1))
            await ctx.tel.flush_trace(res.trace_id)
            d = TraceData.load(ctx.store, res.trace_id)
            a = graph_attribution(d)
            errs = Counter(x["error_type"] for x in d.spans if x["status"] == "error")
            tools = [(x["end_ns"] - x["start_ns"]) / 1e6 for x in d.spans if x["span_kind"] == "tool" and x["end_ns"]]
            out.append({"round": r, "sample": s["sample_id"], "verdict": a.verdict, "outcome": res.result.outcome,
                        "error_spans": dict(errs), "max_tool_ms": round(max(tools), 1) if tools else None,
                        "top_signals": a.candidates[0].signals if a.candidates else []})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--stress", type=int, default=0)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        raise SystemExit(f"{out} exists (D-064)")
    stop = mp.Event()
    ps = [mp.Process(target=burn, args=(stop,), daemon=True) for _ in range(a.stress)]
    for p in ps:
        p.start()
    t0 = time.time()
    try:
        from agent_observability.aio_compat import install_event_loop_policy

        install_event_loop_policy()
        runs = asyncio.run(run(a.rounds))
    finally:
        stop.set()
        for p in ps:
            p.join(5)
    summ = {"runs": len(runs), "verdicts": dict(Counter(x["verdict"] for x in runs)),
            "runs_with_error_spans": sum(1 for x in runs if x["error_spans"]),
            "error_types": dict(sum((Counter(x["error_spans"]) for x in runs), Counter())),
            "fault_runs_with_errors": sum(1 for x in runs if x["verdict"] == "fault" and x["error_spans"]),
            "fault_runs_without_errors": sum(1 for x in runs if x["verdict"] == "fault" and not x["error_spans"]),
            "max_tool_ms": max((x["max_tool_ms"] or 0) for x in runs)}
    res = {"stress_processes": a.stress, "cpu_count": mp.cpu_count(), "rounds": a.rounds,
           "elapsed_s": round(time.time() - t0, 1), "summary": summ, "runs": runs}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps(summ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
