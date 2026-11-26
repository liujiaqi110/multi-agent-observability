"""Generate docs/reports/statistics_v1.1.md from pre-registered v1.1 runs (experiments/runs/<id>.json).

Usage: python experiments/report_v11.py --c0 <id> [--c1 <id>] [--c2 <id>] [--out docs/reports/statistics_v1.1.md]
Unit of analysis: independent task (one record per task). No number in the output is typed by hand.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from agent_observability.benchmark.stats import (
    bootstrap_ci,
    mcnemar_exact,
    paired_bootstrap,
    percentile,
    wilson_ci,
)

RUNS = Path(__file__).parent / "runs"
BASELINES = ["earliest_error", "last_error", "dep_backtrack", "error_propagation", "graph"]
ABLATIONS = ["semantic_graph-no_deps", "semantic_graph-no_lineage", "semantic_graph-no_semantic",
             "semantic_graph-no_suppression"]
MAIN = "semantic_graph"


def load(rid: str) -> dict:
    return json.loads((RUNS / f"{rid}.json").read_text(encoding="utf-8"))


def pct(x):
    return "—" if x is None else f"{100 * x:.1f}%"


def ci(c):
    return "—" if c["mean"] is None else f"{100 * c['mean']:.1f}% [{100 * c['lo']:.1f}, {100 * c['hi']:.1f}]"


def holm(ps: list[float]) -> list[float]:
    order = sorted(range(len(ps)), key=lambda i: ps[i])
    adj = [0.0] * len(ps)
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(ps) - rank) * ps[i]))
        adj[i] = running
    return adj


def _pop(r: dict) -> bool:
    """Primary attribution population: at least one injected fault triggered AND the run differs from its twin."""
    return bool(r["manifested"]) and bool(r["triggered"])


def method_table(recs: list[dict], methods: list[str]) -> list[str]:
    faulty = [r for r in recs if _pop(r)]
    clean = [r for r in recs if r["stratum"] == "clean"]
    untrig = [r for r in recs if r["stratum"] != "clean" and not r["triggered"]]
    out = [f"Population: {len(faulty)} triggered+manifested faulty tasks, {len(clean)} clean tasks, "
           f"{sum(1 for r in recs if r['manifested'] is False and r['triggered'])} triggered-but-not-manifested, "
           f"{len(untrig)} with no triggered fault (excluded).", "",
           "| method | Top-1 [95% Wilson CI] | Top-3 | MRR [95% bootstrap CI] | missed (no_fault) | unknown | coverage | "
           "clean FP [95% Wilson CI] | latency mean / p95 (ms) |",
           "|---|---|---|---|---|---|---|---|---|"]
    for m in methods:
        a = [r["attribution"][m] for r in faulty if m in r["attribution"]]
        if not a:
            continue
        c = [r["attribution"][m] for r in clean if m in r["attribution"]]
        lat = [x["latency_ms"] for x in a + c if x.get("latency_ms") is not None]
        mrr = bootstrap_ci([x["rr"] for x in a], seed=3)
        out.append(
            f"| {m} | {ci(wilson_ci([1.0 if x['top1'] else 0.0 for x in a]))} | "
            f"{pct(sum(x['top3'] for x in a) / len(a))} | {mrr['mean']:.3f} [{mrr['lo']:.3f}, {mrr['hi']:.3f}] | "
            f"{pct(sum(x['verdict'] == 'no_fault' for x in a) / len(a))} | {pct(sum(x['verdict'] == 'unknown' for x in a) / len(a))} | "
            f"{pct(sum(x['verdict'] == 'fault' and x.get('n_candidates', 0) > 0 for x in a) / len(a))} | "
            f"{ci(wilson_ci([1.0 if x['false_positive'] else 0.0 for x in c]))} | "
            f"{(sum(lat) / len(lat)) if lat else 0:.1f} / {percentile(lat, 0.95) or 0:.1f} |")
    return out


def paired(recs: list[dict], a: str, b: str) -> dict:
    rows = [r for r in recs if _pop(r) and a in r["attribution"] and b in r["attribution"]]
    x = [1.0 if r["attribution"][a]["top1"] else 0.0 for r in rows]
    y = [1.0 if r["attribution"][b]["top1"] else 0.0 for r in rows]
    pb = paired_bootstrap(y, x, seed=7, n_boot=5000)  # diff = a - b
    mc = mcnemar_exact([v > 0 for v in y], [v > 0 for v in x])
    return {"n": len(rows), "diff": pb, "p": mc["p_value"], "a_only": mc["improved"], "b_only": mc["regressed"]}


def comparison_table(recs: list[dict], pairs: list[tuple[str, str]], family: str) -> list[str]:
    res = [paired(recs, a, b) for a, b in pairs]
    adj = holm([r["p"] for r in res])
    out = [f"| comparison ({family}) | n | Top-1 diff [95% paired bootstrap CI] | McNemar p | Holm-adjusted p | "
           f"{'first'}-only hits | second-only hits | supported? |", "|---|---|---|---|---|---|---|---|"]
    for (a, b), r, p_adj in zip(pairs, res, adj, strict=True):
        d = r["diff"]
        ok = d["lo"] > 0 and p_adj < 0.05
        out.append(f"| {a} − {b} | {r['n']} | {d['mean_diff']:+.3f} [{d['lo']:+.3f}, {d['hi']:+.3f}] | {r['p']:.3g} | "
                   f"{p_adj:.3g} | {r['a_only']} | {r['b_only']} | {'YES' if ok else 'no'} |")
    return out


def stratified(recs: list[dict], key, methods: list[str], title: str) -> list[str]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in recs:
        if _pop(r):
            for k in key(r):
                groups[k].append(r)
    out = [f"| {title} | n | " + " | ".join(methods) + " |", "|---|---|" + "---|" * len(methods)]
    for k in sorted(groups):
        g = groups[k]
        out.append(f"| {k} | {len(g)} | " + " | ".join(
            pct(sum(r["attribution"][m]["top1"] for r in g if m in r["attribution"]) /
                max(1, sum(1 for r in g if m in r["attribution"]))) for m in methods) + " |")
    return out


def outcome_section(recs: list[dict]) -> list[str]:
    by: dict[tuple, list[int]] = defaultdict(list)
    for r in recs:
        by[(r["workflow"], r["stratum"])].append(1 if r["metrics"].get("task_success") == "pass" else 0)
    out = ["| workflow | stratum | n | task_success [95% Wilson CI] |", "|---|---|---|---|"]
    for k in sorted(by):
        out.append(f"| {k[0]} | {k[1]} | {len(by[k])} | {ci(wilson_ci(by[k]))} |")
    return out


def run_section(rid: str, title: str, with_hyp: bool) -> list[str]:
    row = load(rid)
    recs = row["samples"]
    methods = [m for m in BASELINES + ["llm", MAIN] + ABLATIONS + ["semantic_graph+cf"] if m in recs[0]["attribution"]]
    c = row["config"]
    out = [f"## {title}", "",
           f"- run `{rid}`, dataset `{row['dataset_version']}`, git `{row['git_sha']}`, provider `{c['provider']}` / "
           f"`{c['model']}` (mock={c['mock']}), seed {c['seeds']}, noise {c.get('noise_rate', 0)}, freeze "
           f"`{(c.get('frozen') or {}).get('freeze_commit', '')[:10]}`",
           f"- LLM attribution baseline: {json.dumps(c.get('llm_attribution'))}" if c.get("llm_attribution") else
           "- LLM attribution baseline: not run on this run", ""]
    out += method_table(recs, methods) + [""]
    if "llm" in methods:
        toks = [r["attribution"]["llm"].get("input_tokens") or 0 for r in recs]
        outs = [r["attribution"]["llm"].get("output_tokens") or 0 for r in recs]
        errs = sum(1 for r in recs if r["attribution"]["llm"].get("error"))
        ps = defaultdict(int)
        for r in recs:
            ps[str(r["attribution"]["llm"].get("parse_status"))] += 1
        out += [f"LLM baseline usage: input tokens {sum(toks)}, output tokens {sum(outs)}, provider errors {errs}, "
                f"parse status {dict(ps)}; cost: null (no pricing configured).", ""]
    if with_hyp:
        out += ["### Pre-registered hypotheses (task-level paired tests)", ""]
        out += comparison_table(recs, [(MAIN, "graph")], "H1") + [""]
        clean = [r for r in recs if r["stratum"] == "clean"]
        fp = wilson_ci([1.0 if r["attribution"][MAIN]["false_positive"] else 0.0 for r in clean])
        out += [f"H2: clean false-positive rate of {MAIN} = {ci(fp)} (threshold ≤ 5.0%): "
                f"{'SUPPORTED' if fp['mean'] is not None and fp['mean'] <= 0.05 else 'NOT supported'}", ""]
        out += comparison_table(recs, [(MAIN, b) for b in BASELINES], "H3, Holm over 5") + [""]
        if "llm" in methods:
            out += comparison_table(recs, [(MAIN, "llm")], "H4") + [""]
        else:
            out += ["H4: NOT RUN (LLM baseline missing on this run)", ""]
        abl = [(MAIN, a) for a in ABLATIONS] + ([("semantic_graph+cf", MAIN)] if "semantic_graph+cf" in methods else [])
        out += comparison_table(recs, abl, "H5 component contributions, Holm over all") + [""]
    out += ["### Stratified Top-1 (manifested faulty tasks)", ""]
    show = [m for m in ["earliest_error", "dep_backtrack", "graph", "llm", MAIN] if m in methods]
    out += stratified(recs, lambda r: [r["workflow"]], show, "workflow") + [""]
    out += stratified(recs, lambda r: sorted(set(r["fault_classes"])), show, "fault class") + [""]
    out += stratified(recs, lambda r: ["multi-root" if r["stratum"] == "multi" else "single-root"], show, "roots") + [""]
    nm = [r for r in recs if r["manifested"] is False and r["triggered"]]
    if nm:
        out += [f"Faulty but NOT manifested ({len(nm)} tasks; output and trajectory identical to the clean twin): "
                + ", ".join(f"{m} flags fault in {pct(sum(r['attribution'][m]['verdict'] == 'fault' for r in nm) / len(nm))}"
                            for m in show), ""]
    if (c.get("noise_rate") or 0) > 0:
        clean = [r for r in recs if r["stratum"] == "clean"]
        noisy = [r for r in clean if r.get("noise_fired")]
        out += [f"Noise: {sum(r.get('noise_fired', 0) for r in recs)} noise events in {sum(1 for r in recs if r.get('noise_fired'))} "
                f"tasks; {len(noisy)}/{len(clean)} clean tasks received noise. Share of clean false positives whose top "
                f"candidate is a noise span: " + ", ".join(
                    f"{m} {pct(sum(r['attribution'][m]['top_is_noise'] for r in clean if r['attribution'][m]['false_positive']) / max(1, sum(r['attribution'][m]['false_positive'] for r in clean)))}"
                    for m in show if m != "llm"), ""]
    out += ["### Task outcome (evaluation, label = expected outcome/artifact)", ""] + outcome_section(recs) + [""]
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--c0", required=True)
    ap.add_argument("--c1")
    ap.add_argument("--c2")
    ap.add_argument("--out", default=str(Path(__file__).parents[1] / "docs" / "reports" / "statistics_v1.1.md"))
    a = ap.parse_args()
    lines = ["# v1.1 Statistics report (generated by experiments/report_v11.py)", "",
             "Unit = independent task; one record per task (seed 1). Proportions: Wilson 95% CI. Differences: paired "
             "bootstrap (5000 resamples) + exact McNemar; Holm correction within each pre-registered family. Top-k is "
             "strict (counts only when the method's verdict is `fault`). `evaluation_status=provisional`, "
             "`human_approved=false`.", ""]
    lines += run_section(a.c0, "C0 — primary: mock runtime, no noise (pre-registered)", True)
    if a.c1:
        lines += run_section(a.c1, "C1 — robustness: mock runtime, environment noise 0.05", False)
    if a.c2:
        lines += run_section(a.c2, "C2 — real model runtime: DeepSeek, 100 tasks (20 per workflow)", False)
    Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
