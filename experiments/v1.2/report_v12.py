"""Pre-registered analysis for v1.2 (written and committed BEFORE eval3 exists; see preregistration.md).

    python experiments/v1.2/report_v12.py --mock <run.json> [--ollama <run.json>] [--deepseek <run.json>] \
        --out docs/v1.2/statistics_v1.2.md

Confirmatory family (Holm, alpha 0.05): H1, H2, H3, H4a, H4b, H5. Everything else is exploratory.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

import yaml

from agent_observability.benchmark.v3.stats import (
    calibration,
    confusion,
    coverage_risk,
    holm,
    paired_cluster_bootstrap,
    pop,
    summarize,
    usable,
)

ROOT = Path(__file__).resolve().parents[2]
THR = yaml.safe_load((ROOT / "configs" / "v1.2" / "evaluation_thresholds.yaml").read_text(encoding="utf-8"))
PRIMARY = ["B0_graph_v1.0", "B2_semantic_v1.1_no_same_source", "B4_earliest_error", "B5_last_error", "B6_random",
           "M_robust_T0", "M_robust_T1"]
TIER_SAME_SOURCE = ["B1_semantic_v1.1"]
LLM = ["B3_llm_deepseek", "B3o_llm_ollama"]
ABLATIONS = ["M_T1_no_recovery", "M_T1_forced", "M_T1_no_gcov", "M_T0_forced", "M_robust_T1+cf", "X_dep_backtrack",
             "X_error_propagation"]
COLS = [("n_faulty_identifiable", "n"), ("top1", "Top-1"), ("top3", "Top-3"), ("mrr", "MRR"),
        ("rc_precision", "RC prec"), ("rc_recall", "RC rec"), ("coverage", "coverage"), ("abstention_rate", "abstain"),
        ("selective_risk", "sel. risk"), ("clean_fpr", "clean FPR"), ("nonfatal_misattribution", "non-fatal misattr"),
        ("nonfatal_localised", "non-fatal localised"), ("env_root_top1", "env-root Top-1"),
        ("class_accuracy", "class acc"), ("unidentifiable_abstain", "unident. abstain")]


def f(x, d=3):
    return "—" if x is None else (f"{x:.{d}f}" if isinstance(x, float) else str(x))


def table(recs, methods):
    present = [m for m in methods if any(m in r["scores"] for r in recs)]
    lines = ["| method | " + " | ".join(c[1] for c in COLS) + " |", "|---" * (len(COLS) + 1) + "|"]
    for m in present:
        s = summarize(recs, m)
        lines.append(f"| {m} | " + " | ".join(f(s[c[0]]) for c in COLS) + " |")
    return "\n".join(lines)


def hit(m):
    return lambda r: float(r["scores"][m]["hit1"])


def wrong_claim(m):
    def g(r):
        sc = r["scores"][m]
        if not sc["claim"]:
            return 0.0
        return float(not sc.get("hit1")) if r["gt"]["task_class"] == "faulty" else 1.0
    return g


def misattr(m):
    return lambda r: float(r["scores"][m]["misattr"])


def persistent_root(r):
    return r["gt"]["task_class"] == "faulty" and any(a["persistent"] for a in r["gt"]["anomalies"]
                                                     if a["id"] in r["gt"]["roots"])


def recovered(g):
    return lambda r: float(bool((r["interventions"] or {}).get(g) and r["interventions"][g]["recovered"]))


def confirmatory(mock, ollama):
    res = {}
    fa = pop(mock, "faulty", True)
    res["H1"] = {"population": "mock eval3, faulty & designed-identifiable", "a": "M_robust_T0", "b": "B0_graph_v1.0",
                 **paired_cluster_bootstrap(fa, hit("M_robust_T0"), hit("B0_graph_v1.0"))}
    if ollama:
        fo = [r for r in pop(ollama, "faulty", True) if r["gt"]["twin_stable"]]
        res["H2"] = {"population": "ollama eval3 subset, faulty & identifiable & twin-stable", "a": "M_robust_T0",
                     "b": "B0_graph_v1.0", **paired_cluster_bootstrap(fo, hit("M_robust_T0"), hit("B0_graph_v1.0"))}
    nf = pop(mock, "nonfatal")
    res["H3"] = {"population": "mock eval3, non-fatal tasks", "a": "M_T1_no_recovery", "b": "M_robust_T1",
                 "metric": "misattribution (a - b > 0 means noise handling reduces it)",
                 **paired_cluster_bootstrap(nf, misattr("M_T1_no_recovery"), misattr("M_robust_T1"))}
    res["H3_noninferiority"] = {"population": "mock faulty identifiable", "a": "M_robust_T1", "b": "M_T1_no_recovery",
                                "margin": -THR["h3_recall_noninferiority_margin"],
                                **paired_cluster_bootstrap(fa, hit("M_robust_T1"), hit("M_T1_no_recovery"))}
    pr = [r for r in mock if persistent_root(r) and r["interventions"]]
    res["H4a"] = {"population": "mock faulty with a persistent root", "a": "A (repair M top-1)", "b": "C (no repair)",
                  **paired_cluster_bootstrap(pr, recovered("A"), recovered("C"))}
    res["H4b"] = {"population": "same", "a": "A", "b": "B (repair downstream symptom)",
                  **paired_cluster_bootstrap(pr, recovered("A"), recovered("B"))}
    res["H4_placebo"] = {"population": "same (secondary)", "a": "A", "b": "D (placebo)",
                         **paired_cluster_bootstrap(pr, recovered("A"), recovered("D"))}
    allr = usable(mock)
    res["H5"] = {"population": "mock eval3, all usable tasks", "a": "M_T1_forced", "b": "M_robust_T1",
                 "metric": "wrong claim rate (a - b > 0 means abstention avoids wrong claims)",
                 **paired_cluster_bootstrap(allr, wrong_claim("M_T1_forced"), wrong_claim("M_robust_T1"))}
    res["H5_coverage_cost"] = {"population": "mock faulty identifiable", "a": "M_robust_T1", "b": "M_T1_forced",
                               "margin": -THR["h5_effective_coverage_margin"],
                               **paired_cluster_bootstrap(fa, hit("M_robust_T1"), hit("M_T1_forced"))}
    fam = {k: v["p_cluster_bootstrap"] for k, v in res.items() if k in ("H1", "H2", "H3", "H4a", "H4b", "H5")}
    adj = holm(fam)
    for k, p in adj.items():
        res[k]["p_holm"] = p
    return res


def verdicts(res, mock):
    v = {}
    h1 = res["H1"]
    v["H1"] = "SUPPORTED" if (h1["p_holm"] < 0.05 and h1["ci95"][0] > 0) else "NOT SUPPORTED"
    v["H1_promotion_+10pp"] = "PASS" if (h1["diff"] >= THR["h1_min_gain"] and h1["ci95"][0] > 0) else "FAIL"
    if "H2" in res:
        h2 = res["H2"]
        v["H2"] = "SUPPORTED" if (h2["p_holm"] < 0.05 and h2["ci95"][0] > 0) else "NOT SUPPORTED"
    else:
        v["H2"] = "NOT RUN"
    s = summarize(mock, "M_robust_T1")
    h3ok = res["H3"]["p_holm"] < 0.05 and res["H3"]["ci95"][0] > 0
    ni = res["H3_noninferiority"]["ci95"][0] > res["H3_noninferiority"]["margin"]
    v["H3"] = "SUPPORTED" if (h3ok and ni) else "NOT SUPPORTED"
    v["noise_misattribution<=5%"] = "PASS" if (s["nonfatal_misattribution"] or 0) <= THR["max_nonfatal_misattribution"] \
        else "FAIL"
    v["clean_fpr<=5%"] = "PASS" if (s["clean_fpr"] or 0) <= THR["max_clean_fpr"] else "FAIL"
    v["coverage_floor"] = "PASS" if (s["coverage"] or 0) >= THR["min_coverage"] else "FAIL"
    v["H4"] = "SUPPORTED" if all(res[k]["p_holm"] < 0.05 and res[k]["ci95"][0] > 0 for k in ("H4a", "H4b")) \
        else "NOT SUPPORTED"
    h5 = res["H5"]
    v["H5"] = "SUPPORTED" if (h5["p_holm"] < 0.05 and h5["ci95"][0] > 0 and
                              res["H5_coverage_cost"]["ci95"][0] > res["H5_coverage_cost"]["margin"]) else "NOT SUPPORTED"
    v["HUMAN_ANNOTATION"] = "NOT RUN"
    measurable = [v["H1"], v["H1_promotion_+10pp"], v["H2"], v["H3"], v["noise_misattribution<=5%"], v["clean_fpr<=5%"],
                  v["coverage_floor"], v["H4"]]
    if any(x in ("FAIL", "NOT SUPPORTED") for x in measurable):
        v["G-ALG"] = "FAIL"
    else:
        v["G-ALG"] = "INCONCLUSIVE (all measurable criteria met; human annotation NOT RUN, required for promotion)"
    return v


def by(recs, key, m):
    groups = defaultdict(list)
    for r in usable(recs):
        groups[key(r)].append(r)
    lines = ["| group | n faulty-id | Top-1 M_T1 | Top-1 M_T0 | Top-1 B0 | Top-1 B2 | non-fatal misattr M_T1 / B0 |",
             "|---|---|---|---|---|---|---|"]
    for g, rs in sorted(groups.items()):
        a, b, c, d = (summarize(rs, x) for x in ("M_robust_T1", "M_robust_T0", "B0_graph_v1.0",
                                                 "B2_semantic_v1.1_no_same_source"))
        lines.append(f"| {g} | {a['n_faulty_identifiable']} | {f(a['top1'])} | {f(b['top1'])} | {f(c['top1'])} | "
                     f"{f(d['top1'])} | {f(a['nonfatal_misattribution'])} / {f(c['nonfatal_misattribution'])} |")
    return "\n".join(lines)


def intervention_table(recs):
    rows = defaultdict(lambda: defaultdict(list))
    for r in recs:
        iv = r.get("interventions")
        if not iv or r["gt"]["task_class"] != "faulty":
            continue
        k = "persistent root" if persistent_root(r) else "transient roots only"
        for g in "ABCDO":
            if iv.get(g) is not None:
                rows[k][g].append(iv[g]["recovered"])
        rows[k]["cost_ms"].append(iv["cost_ms"])
        rows[k]["n_reruns"].append(iv["n_reruns"])
    out = ["| subset | n | A repair M top-1 | B symptom | C none | D placebo | O oracle (upper bound) | mean reruns | mean cost ms |",
           "|---|---|---|---|---|---|---|---|---|"]
    for k, d in sorted(rows.items()):
        def rate(g, d=d):
            xs = d.get(g) or []
            return f"{sum(xs)}/{len(xs)} ({sum(xs) / len(xs):.2f})" if xs else "—"
        out.append(f"| {k} | {len(d['cost_ms'])} | {rate('A')} | {rate('B')} | {rate('C')} | {rate('D')} | {rate('O')} | "
                   f"{sum(d['n_reruns']) / len(d['n_reruns']):.1f} | {sum(d['cost_ms']) / len(d['cost_ms']):.0f} |")
    return "\n".join(out)


def section(title, row, extra_methods=()):
    recs = row["samples"]
    from collections import Counter

    cls = Counter(r["gt"]["task_class"] for r in recs)
    s = [f"## {title}", "", f"run `{row['id']}` · split `{row['split']}` · dataset `{row['dataset_version']}` · "
         f"git `{row['git_sha'][:10]}` · provider `{row['config']['provider']}` / model `{row['config']['model']}` · "
         f"mock={row['config']['mock']} · twin repeats {row['config']['twin_repeats']}", "",
         f"Task classes: {dict(cls)}; designed-unidentifiable faulty: "
         f"{len(pop(recs, 'faulty', False))}; twin-unstable faulty: "
         f"{sum(1 for r in pop(recs, 'faulty') if not r['gt']['twin_stable'])}.", "",
         "### Tier T0 (trace only) and T1 (+ synthetic independent reference)", "", table(recs, PRIMARY), "",
         "### Tier T1-same-source (v1.1 full; reads a copy of the tool data and the mock parser) — not pooled", "",
         table(recs, TIER_SAME_SOURCE), "", "### LLM attribution (subset; see n)", "", table(recs, LLM), "",
         "### Ablations / exploratory", "", table(recs, ABLATIONS + list(extra_methods)), "",
         "### By domain", "", by(recs, lambda r: r["workflow"], None), "",
         "### By generator category", "", by(recs, lambda r: r["category"], None), "",
         "### Interventions (real isolated re-execution)", "", intervention_table(recs), "",
         "### Injected vs environment confusion (M_robust_T1; rows = origin:true class of first root, cols = predicted "
         "class or status)", "", "```", json.dumps(confusion(recs, "M_robust_T1"), indent=1), "```", "",
         "Same for B0_graph_v1.0 (uniform span-derived class):", "", "```",
         json.dumps(confusion(recs, "B0_graph_v1.0"), indent=1), "```", "",
         "### Coverage-risk (M_robust_T1, faulty identifiable, ATTRIBUTED with confidence >= t)", "", "```",
         json.dumps(coverage_risk(recs, "M_robust_T1")), "```", "",
         "### Calibration of the ranking confidence (M_robust_T1) — confidence is NOT a probability", "", "```",
         json.dumps(calibration(recs, "M_robust_T1"), indent=1), "```", ""]
    return "\n".join(s)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", required=True)
    ap.add_argument("--ollama")
    ap.add_argument("--deepseek")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    load = lambda p: json.loads(Path(p).read_text(encoding="utf-8")) if p else None  # noqa: E731
    mock, oll, ds = load(a.mock), load(a.ollama), load(a.deepseek)
    res = confirmatory(mock["samples"], oll["samples"] if oll else None)
    v = verdicts(res, mock["samples"])
    lines = ["# v1.2 statistics (generated by experiments/v1.2/report_v12.py — do not edit by hand)", "",
             "All numbers are automatic scores against injected/environment ground truth "
             "(`evaluation_status=provisional`, `human_approved=false`). Mock and real-LLM runtimes are reported "
             "separately. Benchmark = procedurally isolated SYNTHETIC benchmark; fact reference = synthetic.", "",
             "## Confirmatory tests (paired cluster bootstrap over request templates, 10 000 resamples; Holm over "
             "H1, H2, H3, H4a, H4b, H5)", "", "| test | population | A | B | n tasks | clusters | diff A−B | 95% CI | "
             "p (bootstrap) | p Holm | only A | only B | McNemar p |", "|---" * 13 + "|"]
    for k, r in res.items():
        lines.append(f"| {k} | {r['population']} | {r['a']} | {r['b']} | {r['n_tasks']} | {r['n_clusters']} | "
                     f"{r['diff']:+.3f} | [{r['ci95'][0]:+.3f}, {r['ci95'][1]:+.3f}] | {r['p_cluster_bootstrap']:.4f} | "
                     f"{f(r.get('p_holm'), 4)} | {r['only_a']} | {r['only_b']} | {r['p_mcnemar_exact']:.4g} |")
    lines += ["", "## Pre-registered verdicts", "", "| item | verdict |", "|---|---|"]
    lines += [f"| {k} | {x} |" for k, x in v.items()]
    lines += ["", "p > 0.05 does not mean the methods are equivalent.", ""]
    lines.append(section("Mock runtime (C-M, primary)", mock))
    if oll:
        lines.append(section("Ollama qwen2.5:7b runtime (C-O, real local LLM)", oll))
    if ds:
        lines.append(section("DeepSeek runtime smoke (C-D; tiny, not powered; full run BLOCKED: no paid budget)", ds))
    Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    Path(a.out).with_suffix(".json").write_text(json.dumps({"tests": res, "verdicts": v}, indent=1), encoding="utf-8",
                                                newline="\n")
    print(json.dumps(v, indent=1))


if __name__ == "__main__":
    main()
