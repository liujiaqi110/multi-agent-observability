"""Generate markdown tables for docs/reports/benchmark.md from stored benchmark run JSON files.

Usage: python experiments/make_report_tables.py <run_id> [<run_id> ...]
Numbers in the report are produced by this script from experiments/runs/*.json -- never typed by hand.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from agent_observability.benchmark.stats import mcnemar_exact, paired_bootstrap

RUNS = Path(__file__).parent / "runs"


def pct(x):
    return "—" if x is None else f"{x * 100:.1f}%"


def ci(c):
    return "—" if not c or c["mean"] is None else f"{c['mean']:.3f} [{c['lo']:.3f}, {c['hi']:.3f}]"


def table_run(rid: str) -> str:
    r = json.loads((RUNS / f"{rid}.json").read_text(encoding="utf-8"))
    s = r["summary"]
    c = r["config"]
    out = [f"### {r['name']} (`{rid}`)", "",
           f"- split / dataset: `{r['dataset_version']}`; samples {s['n_samples']} × seeds {s['seeds']} = {s['n_records']} records",
           f"- provider / model: `{c['provider']}` / `{c['model']}` (mock={c['mock']}); git `{r['git_sha']}`; gates sha256 `{(c.get('gates_sha256') or '')[:12]}`",
           f"- latency p50 {s['latency_ms']['p50']:.0f} ms, p95 {s['latency_ms']['p95']:.0f} ms; "
           f"input tokens {s['tokens']['input_total']}; cost {s['cost']['total']} (null = no pricing configured)",
           f"- evaluation_status=provisional, human_approved=false", "",
           "| metric | category | pass rate [95% bootstrap CI] | n applicable | n/a | inconclusive |",
           "|---|---|---|---|---|---|"]
    for m, v in s["metrics"].items():
        out.append(f"| {m} | {v['category']} | {ci(v['pass_rate'])} | {v['n_applicable']} | {v['n_not_applicable']} | {v['n_inconclusive']} |")
    out += ["", "| method | Top-1 [95% CI] | Top-3 | MRR | recall@3 | agent Top-1 | missed (said no_fault) | clean FP | unknown | n faulty / clean |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for m, a in s["attribution"].items():
        out.append(f"| {m} | {ci(a['top1_ci'])} | {pct(a['top3'])} | {a['mrr']:.3f} | {pct(a['recall_at_3'])} | "
                   f"{pct(a['agent_top1'])} | {pct(a['missed_as_no_fault_rate'])} | {pct(a['false_positive_rate_clean'])} | "
                   f"{pct(a['unknown_rate_faulty'])} | {a['n_faulty']} / {a['n_clean']} |")
    types = sorted({t for a in s["attribution"].values() for t in a["by_fault_type"]})
    methods = list(s["attribution"])
    out += ["", "Top-1 by fault type (layered error analysis):", "",
            "| fault type | n | " + " | ".join(methods) + " |", "|---|---|" + "---|" * len(methods)]
    for t in types:
        n = next(a["by_fault_type"][t]["n"] for a in s["attribution"].values() if t in a["by_fault_type"])
        out.append(f"| {t} | {n} | " + " | ".join(pct(s["attribution"][m]["by_fault_type"].get(t, {}).get("top1"))
                                                   for m in methods) + " |")
    # paired comparison graph vs baselines on the same faulty records
    faulty = [x for x in r["samples"] if x["attribution"]["graph"]["has_fault"]]
    out += ["", "Paired comparison on identical faulty records (graph vs baseline, Top-1):", "",
            "| comparison | n | mean diff [95% CI] | McNemar exact p | graph-only hits | baseline-only hits |", "|---|---|---|---|---|---|"]
    first_seed = min(s["seeds"])
    subsets = [("all seeds (records are NOT independent across seeds)", faulty),
               (f"seed {first_seed} only (one record per sample)", [x for x in faulty if x["seed"] == first_seed])]
    for label, rows in subsets:
        for base in ("earliest_error", "last_error"):
            a = [1.0 if x["attribution"][base]["top1"] else 0.0 for x in rows]
            b = [1.0 if x["attribution"]["graph"]["top1"] else 0.0 for x in rows]
            pb = paired_bootstrap(a, b, seed=5)
            mc = mcnemar_exact([v > 0 for v in a], [v > 0 for v in b])
            out.append(f"| graph - {base}, {label} | {len(rows)} | {pb['mean_diff']:.3f} [{pb['lo']:.3f}, {pb['hi']:.3f}] | "
                       f"{mc['p_value']:.3g} | {mc['improved']} | {mc['regressed']} |")
    out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    print("\n".join(table_run(rid) for rid in sys.argv[1:]))
