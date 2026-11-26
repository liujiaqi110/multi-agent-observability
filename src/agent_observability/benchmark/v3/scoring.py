"""Benchmark v3 ground-truth semantics and scoring (benchmark side only; never imported by attributors).

Task classes (D-R04): ``clean`` (no anomaly applied), ``nonfatal`` (anomalies applied, final result equals
the clean twin), ``faulty`` (>= 1 root: an anomaly whose single-anomaly run changes the result; if none is
sufficient alone but the full run changes the result, every anomaly is a root, ``joint=True``).

Scoring (denominators):
  * faulty tasks: hit@1 iff status ATTRIBUTED and candidate 1 is an applied span of a root; top3 iff
    status in {ATTRIBUTED, CANDIDATE_SET} and one of candidates 1..3 hits a root; abstentions are misses.
    Predicted root set P = {candidate 1} (ATTRIBUTED) or the candidate set (CANDIDATE_SET), else empty.
    precision = hits in P / |P| (only tasks with |P| > 0); recall = roots hit by P / number of roots.
  * clean tasks: false positive iff status in {ATTRIBUTED, CANDIDATE_SET}.
  * nonfatal tasks: misattribution iff status in {ATTRIBUTED, CANDIDATE_SET}; "localised" iff any
    candidate (any status) is an applied anomaly span (credit for detection, not for root claim).
"""

from __future__ import annotations

from typing import Any

CLAIMS = {"ATTRIBUTED", "CANDIDATE_SET"}
ENV_ERROR = {"timeout", "rate_limit", "db_reset", "upstream_503", "outage"}


def gt_class(ftype: str, params: dict[str, Any], extraction: set[str], target: str) -> str:
    if ftype.startswith("env_"):
        k = ftype[4:]
        return "environment_error" if k in ENV_ERROR else ("data_error" if k == "stale_cache" else "environment_latency")
    if ftype in ("tool_error", "timeout"):
        return "environment_error"
    if ftype == "wrong_fact":
        return "data_error"
    if ftype == "duplicate_call":
        return "duplicate"
    if ftype == "corrupt_message":
        return "message"
    if ftype == "model_error":
        op = (params or {}).get("operator")
        purpose = target.removeprefix("llm:")
        return "omission" if purpose in extraction and op in ("drop_field", "null_field", "drop_list_item") \
            else "agent_reasoning"
    return "agent"


def score(res: dict[str, Any], gt: dict[str, Any]) -> dict[str, Any]:
    status = res["attribution_status"]
    cands = [c["span_id"] for c in res.get("ranked_candidates") or []]
    claim = status in CLAIMS
    out: dict[str, Any] = {"status": status, "claim": claim, "confidence": res.get("confidence"),
                           "top_class": (res.get("ranked_candidates") or [{}])[0].get("cause_class") if cands else None}
    anom_spans = {sid for a in gt["anomalies"] for sid in a["applied_spans"]}
    if gt["task_class"] == "clean":
        return {**out, "fp": claim}
    if gt["task_class"] == "nonfatal":
        return {**out, "misattr": claim, "localised": any(c in anom_spans for c in cands)}
    roots = [a for a in gt["anomalies"] if a["id"] in gt["roots"]]
    span_root = {sid: a["id"] for a in roots for sid in a["applied_spans"]}
    rank = next((i for i, c in enumerate(cands, 1) if c in span_root), None)
    pred = cands[:1] if status == "ATTRIBUTED" else (res.get("candidate_set") or []) if status == "CANDIDATE_SET" else []
    hit_roots = {span_root[c] for c in pred if c in span_root}
    nonroot_anom = {sid for a in gt["anomalies"] if a["id"] not in gt["roots"] for sid in a["applied_spans"]}
    return {**out, "hit1": status == "ATTRIBUTED" and rank == 1, "top3": claim and rank is not None and rank <= 3,
            "rr": (1.0 / rank) if (claim and rank) else 0.0, "rank_lenient": rank,
            "n_pred": len(pred), "pred_hits": sum(1 for c in pred if c in span_root),
            "recall": len(hit_roots) / len(roots) if roots else 0.0,
            "abstain": not claim, "top_is_nonroot_anomaly": bool(cands and cands[0] in nonroot_anom),
            "gt_top_class": roots[0]["class"] if roots else None,
            "gt_top_origin": roots[0]["origin"] if roots else None}
