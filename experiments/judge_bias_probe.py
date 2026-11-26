"""Judge calibration probes on real stored traces (run after a benchmark).

Usage: python experiments/judge_bias_probe.py <benchmark_run_id> <judge_provider> [max_traces]

Reports: judge verdict distribution, parse failures, verbosity-bias flip rate, agreement of the
LLM judge with the rule-based completeness metric (NOT a human label), and the human-agreement
status (NOT RUN unless human annotations exist).
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from agent_observability.benchmark import datasets
from agent_observability.context import build_context
from agent_observability.evaluation.calibration import agreement_report, cohen_kappa, verbosity_bias_probe
from agent_observability.evaluation.engine import TraceBundle
from agent_observability.evaluation.judge import PlanQualityJudge
from agent_observability.providers import make_provider


async def main(run_id: str, provider_name: str, max_traces: int) -> dict:
    ctx = build_context()
    run = ctx.store.get_benchmark_run(run_id)
    split = run["split"]
    expected = {s["sample_id"]: s["expected"] for s in datasets.load_samples(split)}
    judge = PlanQualityJudge(make_provider(ctx.settings, provider_name))
    bundles = []
    for rec in run["samples"]:
        if rec["outcome"] == "plan":
            bundles.append((TraceBundle.load(ctx.store, rec["trace_id"]), expected[rec["sample_id"]]))
    bundles = bundles[:max_traces]
    verdicts, rule = [], []
    parse = {}
    for b, exp in bundles:
        r = await judge.evaluate(b, exp)
        parse[r.judge["parse_status"]] = parse.get(r.judge["parse_status"], 0) + 1
        if r.verdict in ("pass", "fail"):
            comp = next((e for e in ctx.store.get_evaluations(b.trace["trace_id"]) if e["metric"] == "completeness"), None)
            if comp and comp["verdict"] in ("pass", "fail"):
                verdicts.append(r.verdict)
                rule.append(comp["verdict"])
    probe = await verbosity_bias_probe(judge, bundles)
    out = {
        "benchmark_run": run_id, "split": split, "judge_provider": provider_name, "judge_model": judge.provider.model,
        "generator_model": run["config"]["model"], "n_traces": len(bundles), "parse_status": parse,
        "judge_vs_rule_completeness": {
            "n": len(verdicts), "agreement": (sum(a == b for a, b in zip(verdicts, rule, strict=True)) / len(verdicts)) if verdicts else None,
            "cohen_kappa": cohen_kappa(verdicts, rule),
            "note": "rule metric is NOT a human label; this only checks consistency between two automatic graders",
        },
        "verbosity_probe": {k: v for k, v in probe.items() if k != "details"},
        "human_agreement": agreement_report(ctx.store, "plan_quality_judge"),
    }
    return out


if __name__ == "__main__":
    rid, prov = sys.argv[1], sys.argv[2]
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 40
    res = asyncio.run(main(rid, prov, n))
    path = Path("experiments") / "runs" / f"judge_probe_{rid}_{prov}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(res, indent=2, default=str), encoding="utf-8", newline="\n")
    print(json.dumps(res, indent=2, default=str))
