"""Scoring of attribution outputs against injected ground truth (benchmark side only)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any


def triggered(gt_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in gt_rows if r.get("injected_span_ids")]


def score_attribution(att: dict[str, Any], gt_rows: list[dict[str, Any]], span_agent: dict[str, str | None]) -> dict[str, Any]:
    """Per-trace attribution score.

    A candidate is relevant if its span id is one of the spans where a (triggered) fault
    was injected. For multi-root traces Top-k means "any root found in top-k"; recall@3 is
    also reported. Traces without triggered faults measure false positives.
    """
    faults = triggered(gt_rows)
    cands = att.get("candidates") or []
    verdict = att.get("verdict")
    if not faults:
        return {"has_fault": False, "verdict": verdict, "false_positive": verdict == "fault",
                "unknown": verdict == "unknown"}
    fault_of: dict[str, str] = {}
    for f in faults:
        for sid in f["injected_span_ids"]:
            fault_of[sid] = f["fault_id"]
    strict = verdict == "fault"  # IR-012: a ranking only counts when the method actually claims a fault
    rank = None
    found_by_k: dict[int, set[str]] = defaultdict(set)
    for i, c in enumerate(cands, start=1):
        fid = fault_of.get(c["span_id"])
        if fid:
            if rank is None:
                rank = i
            for k in (1, 3, 5):
                if i <= k:
                    found_by_k[k].add(fid)
    root_agents = {span_agent.get(f["root_span_id"]) for f in faults}
    top_agent = span_agent.get(cands[0]["span_id"]) if cands else None
    return {
        "has_fault": True,
        "n_roots": len(faults),
        "fault_types": sorted({f["fault_type"] for f in faults}),
        "verdict": verdict,
        "rank": rank if strict else None,
        "rank_lenient": rank,
        "top1": strict and rank == 1,
        "top3": strict and rank is not None and rank <= 3,
        "rr": (1.0 / rank) if (rank and strict) else 0.0,
        "recall_at_3": (len(found_by_k[3]) / len(faults)) if strict else 0.0,
        "agent_top1": bool(strict and top_agent and top_agent in root_agents),
        "unknown": verdict == "unknown",
        "missed_as_no_fault": verdict == "no_fault",
    }


def aggregate(scores: list[dict[str, Any]]) -> dict[str, Any]:
    faulty = [s for s in scores if s["has_fault"]]
    clean = [s for s in scores if not s["has_fault"]]

    def mean(xs):
        xs = list(xs)
        return (sum(xs) / len(xs)) if xs else None

    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in faulty:
        key = "multi_root" if s["n_roots"] > 1 else s["fault_types"][0]
        by_type[key].append(s)
    return {
        "n_traces": len(scores),
        "n_faulty": len(faulty),
        "n_clean": len(clean),
        "top1": mean(s["top1"] for s in faulty),
        "top3": mean(s["top3"] for s in faulty),
        "mrr": mean(s["rr"] for s in faulty),
        "recall_at_3": mean(s["recall_at_3"] for s in faulty),
        "agent_top1": mean(s["agent_top1"] for s in faulty),
        "unknown_rate_faulty": mean(s["unknown"] for s in faulty),
        "missed_as_no_fault_rate": mean(s["missed_as_no_fault"] for s in faulty),
        "false_positive_rate_clean": mean(s["false_positive"] for s in clean),
        "unknown_rate_clean": mean(s["unknown"] for s in clean),
        "by_fault_type": {k: {"n": len(v), "top1": mean(x["top1"] for x in v), "top3": mean(x["top3"] for x in v),
                              "mrr": mean(x["rr"] for x in v)} for k, v in sorted(by_type.items())},
    }
