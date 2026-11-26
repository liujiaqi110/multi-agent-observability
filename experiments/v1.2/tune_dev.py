"""Dev-only tuning of robust thresholds on stored dev3 traces (no re-execution needed).

Objective (declared before running): J = Top-1(faulty, identifiable) - nonfatal misattribution - clean FPR,
computed for M_robust_T1; ties broken by higher coverage, then smaller tau_conf. Output: grid table.

    python experiments/v1.2/tune_dev.py <dev3 run json> <main db url>
"""

from __future__ import annotations

import itertools
import json
import sys

from agent_observability.attribution.methods import TraceData
from agent_observability.attribution.robust import RobustConfig, robust
from agent_observability.benchmark.v3 import generator
from agent_observability.benchmark.v3.scoring import score
from agent_observability.benchmark.v3.stats import summarize
from agent_observability.storage.store import Store
from agent_observability.world.facts import SnapshotFactProvider

GRID = {"tau_conf": [0.3, 0.5, 0.7, 0.9], "tau_margin": [0.0, 0.05, 0.1], "ref_strong_score": [0.95, 0.6, 0.4]}


def main() -> None:
    row = json.loads(open(sys.argv[1], encoding="utf-8").read())
    assert row["split"].startswith("dev"), "tuning is allowed on dev splits only"
    store = Store(sys.argv[2])
    facts = SnapshotFactProvider(generator.split_dir(row["split"]) / "references.jsonl")
    datas = {r["trace_id"]: TraceData.load(store, r["trace_id"]) for r in row["samples"]}
    results = []
    for tc, tm, rs in itertools.product(*GRID.values()):
        recs = []
        for r in row["samples"]:
            if r["gt"]["task_class"] == "unstable":
                continue
            res = robust(datas[r["trace_id"]], facts, RobustConfig(tau_conf=tc, tau_margin=tm, ref_strong_score=rs))
            recs.append({**r, "scores": {"M": score(res.as_dict(), r["gt"])}})
        s = summarize(recs, "M")
        j = (s["top1"] or 0) - (s["nonfatal_misattribution"] or 0) - (s["clean_fpr"] or 0)
        results.append({"tau_conf": tc, "tau_margin": tm, "ref_strong_score": rs, "J": round(j, 4),
                        **{k: s[k] for k in ("top1", "coverage", "nonfatal_misattribution", "clean_fpr")}})
    results.sort(key=lambda x: (-x["J"], -(x["coverage"] or 0), x["tau_conf"]))
    print(json.dumps({"run": row["id"], "objective": "top1 - nonfatal_misattr - clean_fpr (M_robust_T1)",
                      "best": results[0], "grid": results}, indent=1))


if __name__ == "__main__":
    main()
