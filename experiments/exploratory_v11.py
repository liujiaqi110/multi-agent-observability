"""EXPLORATORY (not pre-registered) decomposition requested by the v1.1 independent review (R2-001/002/004).

Re-runs attribution variants on the STORED traces of a v1.1 run (no new task executions) and reports how
much of semantic_graph's Top-1 survives when signal families that share a source with the fault injection
are removed:
  fact_check  - canonical lookup = the same in-memory data the tools read (R2-001)
  coverage    - reference parser = the mock model's own parser (R2-002)
  hop         - sender output vs payload; by construction only message-transport corruption triggers it (R2-004)
  validators  - code workflow recomputation uses the tool's own reference implementation (R2-004)
Usage: python experiments/exploratory_v11.py <run_id> [--out file.md]
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

from agent_observability.attribution.methods import TraceData, graph_attribution
from agent_observability.attribution.semantic import SemanticConfig, semantic_graph
from agent_observability.benchmark.scoring import score_attribution
from agent_observability.benchmark.stats import mcnemar_exact, paired_bootstrap, wilson_ci
from agent_observability.context import default_context

VARIANTS = {
    "semantic_graph (frozen)": SemanticConfig(),
    "- fact_check": SemanticConfig(fact_check=False),
    "- coverage": SemanticConfig(coverage=False),
    "- hop": SemanticConfig(hop=False),
    "- validators": SemanticConfig(validators=False),
    "- all four (non-shared signals only: grounding + v1 signals + lineage of detector events)":
        SemanticConfig(fact_check=False, coverage=False, hop=False, validators=False),
    "- all four - grounding": SemanticConfig(fact_check=False, coverage=False, hop=False, validators=False,
                                            grounding=False),
}


def main(run_id: str, out: str | None) -> None:
    ctx = default_context()
    row = json.loads((Path(__file__).parent / "runs" / f"{run_id}.json").read_text(encoding="utf-8"))
    recs = row["samples"]
    results: dict[str, list[dict]] = defaultdict(list)
    for r in recs:
        d = TraceData.load(ctx.store, r["trace_id"])
        gt = [g for g in ctx.gt_store.get(r["trace_id"]) if g["fault_type"] != "environment_noise"]
        sa = {s["span_id"]: s["agent_id"] for s in d.spans}
        for name, cfg in VARIANTS.items():
            results[name].append(score_attribution(semantic_graph(d, cfg).as_dict(), gt, sa))
        results["graph (v1.0)"].append(score_attribution(graph_attribution(d).as_dict(), gt, sa))
    pop = [i for i, r in enumerate(recs) if r["manifested"] and r["triggered"]]
    clean = [i for i, r in enumerate(recs) if r["stratum"] == "clean"]
    lines = [f"# EXPLORATORY decomposition on stored traces of `{run_id}` ({row['config']['provider']})", "",
             "Not pre-registered; computed after the v1.1 results were known, in response to the independent review. "
             f"Population: {len(pop)} triggered+manifested faulty tasks, {len(clean)} clean tasks.", "",
             "| variant | Top-1 [95% Wilson CI] | clean FP | diff vs graph (v1.0) [paired bootstrap] | McNemar p |",
             "|---|---|---|---|---|"]
    g = [1.0 if results["graph (v1.0)"][i]["top1"] else 0.0 for i in pop]
    for name in list(VARIANTS) + ["graph (v1.0)"]:
        v = [1.0 if results[name][i]["top1"] else 0.0 for i in pop]
        fp = [1.0 if results[name][i]["false_positive"] else 0.0 for i in clean]
        c, f = wilson_ci(v), wilson_ci(fp)
        pb = paired_bootstrap(g, v, seed=7, n_boot=5000)
        p = mcnemar_exact([x > 0 for x in g], [x > 0 for x in v])["p_value"]
        lines.append(f"| {name} | {100 * c['mean']:.1f}% [{100 * c['lo']:.1f}, {100 * c['hi']:.1f}] | "
                     f"{100 * f['mean']:.1f}% | {pb['mean_diff']:+.3f} [{pb['lo']:+.3f}, {pb['hi']:+.3f}] | {p:.3g} |")
    classes = sorted({c for i in pop for c in recs[i]["fault_classes"]})
    names = ["graph (v1.0)", "semantic_graph (frozen)",
             "- all four (non-shared signals only: grounding + v1 signals + lineage of detector events)"]
    lines += ["", "Top-1 by fault class:", "", "| fault class | n | graph (v1.0) | semantic (frozen) | non-shared signals only |",
              "|---|---|---|---|---|"]
    for cl in classes:
        idx = [i for i in pop if cl in recs[i]["fault_classes"]]
        lines.append(f"| {cl} | {len(idx)} | " + " | ".join(
            f"{100 * sum(results[n][i]['top1'] for i in idx) / len(idx):.1f}%" for n in names) + " |")
    text = "\n".join(lines) + "\n"
    if out:
        Path(out).write_text(text, encoding="utf-8", newline="\n")
    print(text)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[3] if len(sys.argv) > 3 and sys.argv[2] == "--out" else None)
