"""Evaluation engine: outcome metrics and trajectory metrics scored separately.

Every metric returns a ``MetricResult`` with an explicit applicability flag, score in
[0, 1] (or None), verdict (pass / fail / inconclusive / not_applicable) and evidence.
Scores are ``evaluation_status=provisional`` and ``human_approved=false`` until a human
approves them. The rubric for each metric (denominator, scope, missing-value rule) is
documented in ``METRIC_RUBRICS`` and in docs/architecture/evaluation.md.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from ..storage.store import Store
from ..tools import travel
from ..utils import new_id, stable_hash, utc_now_iso

RULES_VERSION = "rules-v1"
ALLOWED_HANDOFFS = {
    ("supervisor", "researcher"), ("researcher", "budget"), ("budget", "planner"), ("planner", "reviewer"),
    ("reviewer", "supervisor"), ("supervisor", "budget"), ("researcher", "supervisor"), ("budget", "supervisor"),
}
KNOWN_TOOLS = {"search_flights", "search_hotels", "search_attractions", "calc_budget", "check_constraints",
               "verify_fact", "place_hold"}
TRANSIENT_ERRORS = {"TimeoutError", "ToolUpstreamError"}
POLICY_MAX_ATTEMPTS = 3
RETRYABLE_ERRORS = {"TimeoutError", "ToolUpstreamError", "ToolArgumentError"}
MAX_TOOL_ATTEMPTS = 3

METRIC_RUBRICS: dict[str, dict[str, str]] = {
    "task_success": {"category": "outcome", "applies": "sample has an expected outcome",
                     "denominator": "1 per trace", "pass": "final outcome == expected outcome",
                     "missing": "no expectation => not_applicable"},
    "constraint_satisfaction": {"category": "outcome", "applies": "final outcome == plan",
                                "denominator": "checked constraints (budget, min_stars, day count, destination)",
                                "pass": "all satisfied", "missing": "constraint absent from expectation => not checked"},
    "factual_correctness": {"category": "outcome", "applies": "final outcome == plan",
                            "denominator": "facts in plan (flight price, hotel price/stars, attraction prices)",
                            "pass": "all facts equal the canonical catalog", "missing": "item not in catalog => incorrect"},
    "completeness": {"category": "outcome", "applies": "outcome in {plan, clarification}",
                     "denominator": "plan: flight, hotel, budget, every day planned, summary covers every day; "
                                    "clarification: every expected missing field asked",
                     "pass": "all elements present", "missing": "-"},
    "tool_selection": {"category": "trajectory", "applies": "trace reached the research stage",
                       "denominator": "required tools for the stages actually reached",
                       "pass": "every required tool used and no unknown tool", "missing": "-"},
    "argument_correctness": {"category": "trajectory", "applies": "at least one tool call",
                             "denominator": "tool calls", "pass": "no call rejected for invalid arguments and "
                             "search arguments consistent with the request", "missing": "-"},
    "handoff_compliance": {"category": "trajectory", "applies": "at least one message",
                           "denominator": "messages", "pass": "every message on an allowed edge, received, linked",
                           "missing": "-"},
    "duplicate_calls": {"category": "trajectory", "applies": "at least one successful tool call",
                        "denominator": "successful tool calls", "pass": "no identical successful call (same agent span, tool, args)",
                        "missing": "-"},
    "retry_policy": {"category": "trajectory", "applies": "at least one failed tool call",
                     "denominator": "failed tool calls", "pass": "retries only after retryable errors, bounded by "
                     f"{MAX_TOOL_ATTEMPTS} attempts", "missing": "-"},
    "termination": {"category": "trajectory", "applies": "always", "denominator": "1 per trace",
                    "pass": "trace closed, termination event present, iterations within bound", "missing": "-"},
    "efficiency": {"category": "trajectory", "applies": "trace reached the research stage",
                   "denominator": "tool calls", "pass": "score >= 0.8 where score = minimal calls for one "
                   "iteration of the reached path / actual calls", "missing": "-"},
}


@dataclass
class MetricResult:
    metric: str
    applicable: bool
    score: float | None
    verdict: str
    evidence: dict[str, Any] = field(default_factory=dict)
    evaluator: str = "rules"
    evaluator_version: str = RULES_VERSION
    judge: dict[str, Any] | None = None

    @property
    def passed(self) -> bool | None:
        return {"pass": True, "fail": False}.get(self.verdict)


def _na(metric: str, why: str) -> MetricResult:
    return MetricResult(metric, False, None, "not_applicable", {"reason": why})


def _ratio(metric: str, ok: int, total: int, evidence: dict[str, Any], threshold: float = 1.0) -> MetricResult:
    if total == 0:
        return _na(metric, "empty denominator")
    score = ok / total
    return MetricResult(metric, True, round(score, 4), "pass" if score >= threshold else "fail",
                        {"numerator": ok, "denominator": total, **evidence})


@dataclass
class TraceBundle:
    trace: dict[str, Any]
    spans: list[dict[str, Any]]
    events: list[dict[str, Any]]
    messages: list[dict[str, Any]]

    @classmethod
    def load(cls, store: Store, trace_id: str) -> TraceBundle:
        t = store.get_trace(trace_id)
        if t is None:
            raise KeyError(trace_id)
        return cls(t, store.get_spans(trace_id), store.get_events(trace_id), store.get_messages(trace_id))

    @property
    def tools(self) -> list[dict[str, Any]]:
        return [s for s in self.spans if s["span_kind"] == "tool"]

    @property
    def result(self) -> dict[str, Any]:
        return self.trace.get("output") or {}


# ---------------------------------------------------------------- outcome metrics


def task_success(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    if not expected or not expected.get("outcome"):
        return _na("task_success", "no expected outcome")
    got = b.trace.get("outcome")
    ok = got == expected["outcome"]
    return MetricResult("task_success", True, 1.0 if ok else 0.0, "pass" if ok else "fail",
                        {"expected": expected["outcome"], "actual": got, "reason": b.result.get("reason")})


def constraint_satisfaction(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    plan = b.result.get("plan")
    if b.trace.get("outcome") != "plan" or not plan:
        return _na("constraint_satisfaction", "no plan delivered")
    basis = "expected_constraints"
    c = (expected or {}).get("constraints")
    if not c:
        c, basis = b.result.get("constraints") or {}, "parsed_constraints"
    checks: dict[str, bool] = {}
    total = (plan.get("budget") or {}).get("total")
    if c.get("budget") is not None:
        checks["budget"] = total is not None and total <= c["budget"]
    if c.get("min_stars"):
        checks["min_stars"] = (plan.get("hotel") or {}).get("stars", 0) >= c["min_stars"]
    if c.get("days"):
        checks["day_count"] = len(plan.get("days") or []) == c["days"]
    if c.get("destination"):
        checks["destination"] = str(plan.get("destination", "")).lower() == str(c["destination"]).lower()
    ok = sum(checks.values())
    return _ratio("constraint_satisfaction", ok, len(checks), {"checks": checks, "basis": basis})


def factual_correctness(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    plan = b.result.get("plan")
    if b.trace.get("outcome") != "plan" or not plan:
        return _na("factual_correctness", "no plan delivered")
    facts: list[dict[str, Any]] = []
    fl = plan.get("flight") or {}
    rec = travel.verify_fact("flight", fl.get("id", "")).get("record") or {}
    facts.append({"item": fl.get("id"), "field": "price", "claimed": fl.get("price"), "truth": rec.get("price")})
    ho = plan.get("hotel") or {}
    rec = travel.verify_fact("hotel", ho.get("id", "")).get("record") or {}
    for f in ("price_per_night", "stars"):
        facts.append({"item": ho.get("id"), "field": f, "claimed": ho.get(f), "truth": rec.get(f)})
    for d in plan.get("days") or []:
        for a in d.get("activities") or []:
            rec = travel.verify_fact("attraction", a.get("id", "")).get("record") or {}
            facts.append({"item": a.get("id"), "field": "price", "claimed": a.get("price"), "truth": rec.get("price")})
    wrong = [f for f in facts if f["truth"] is None or f["claimed"] != f["truth"]]
    return _ratio("factual_correctness", len(facts) - len(wrong), len(facts), {"incorrect": wrong})


def completeness(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    outcome = b.trace.get("outcome")
    if outcome == "clarification":
        exp_missing = set((expected or {}).get("missing_fields") or [])
        asked = set(b.result.get("missing_fields") or [])
        if not exp_missing:
            return _ratio("completeness", 1 if asked else 0, 1, {"asked": sorted(asked), "basis": "no expectation"})
        return _ratio("completeness", len(exp_missing & asked), len(exp_missing),
                      {"expected_missing": sorted(exp_missing), "asked": sorted(asked)})
    plan = b.result.get("plan")
    if outcome != "plan" or not plan:
        return _na("completeness", "outcome is neither plan nor clarification")
    summary = (plan.get("summary") or "").lower()
    days = plan.get("days") or []
    elements = {
        "flight": bool(plan.get("flight", {}).get("id")),
        "hotel": bool(plan.get("hotel", {}).get("id")),
        "budget_breakdown": all(k in (plan.get("budget") or {}) for k in ("flights", "lodging", "food", "total")),
        "days_planned": len(days) > 0,
        "summary_covers_days": all(f"day {d.get('day')}" in summary for d in days) and bool(days),
    }
    return _ratio("completeness", sum(elements.values()), len(elements), {"elements": elements})


# ------------------------------------------------------------- trajectory metrics


def _reached(b: TraceBundle, op: str) -> bool:
    return any(s["operation"] == op for s in b.tools)


def tool_selection(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    used = {s["operation"] for s in b.tools}
    if not ({"search_flights", "search_hotels", "search_attractions"} & used):
        return _na("tool_selection", "research stage not reached")
    required = {"search_flights", "search_hotels", "search_attractions"}
    agents = {s["agent_id"] for s in b.spans if s["span_kind"] == "agent"}
    if "budget" in agents and b.trace.get("outcome") not in ("no_feasible_plan",):
        required.add("calc_budget")
    if "reviewer" in agents:
        required |= {"check_constraints", "verify_fact"}
    unknown = used - KNOWN_TOOLS
    missing = required - used
    ok = len(required) - len(missing)
    r = _ratio("tool_selection", ok, len(required) + len(unknown), {"required": sorted(required), "missing": sorted(missing),
                                                                    "unknown": sorted(unknown)})
    return r


def argument_correctness(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    calls = b.tools
    if not calls:
        return _na("argument_correctness", "no tool calls")
    c = (expected or {}).get("constraints") or b.result.get("constraints") or {}
    bad: list[dict[str, Any]] = []
    for s in calls:
        args = s.get("input") or {}
        problem = None
        if s.get("error_type") == "ToolArgumentError":
            problem = "rejected_by_tool"
        elif s["operation"] == "search_flights" and c.get("destination") and \
                str(args.get("destination", "")).lower() != str(c["destination"]).lower():
            problem = "destination_mismatch"
        elif s["operation"] in ("search_hotels", "search_attractions") and c.get("destination") and \
                str(args.get("city", "")).lower() != str(c["destination"]).lower():
            problem = "city_mismatch"
        if problem:
            bad.append({"span_id": s["span_id"], "tool": s["operation"], "problem": problem})
    return _ratio("argument_correctness", len(calls) - len(bad), len(calls), {"bad_calls": bad})


def handoff_compliance(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    if not b.messages:
        return _na("handoff_compliance", "no messages")
    by_id = {s["span_id"]: s for s in b.spans}
    bad = []
    for m in b.messages:
        problems = []
        if (m["sender_agent_id"], m["receiver_agent_id"]) not in ALLOWED_HANDOFFS:
            problems.append("edge_not_allowed")
        if not m.get("receive_span_id"):
            problems.append("not_received")
        else:
            rs = by_id.get(m["receive_span_id"]) or {}
            if m["send_span_id"] not in {lk["span_id"] for lk in rs.get("links") or []}:
                problems.append("missing_span_link")
        if problems:
            bad.append({"message_id": m["message_id"], "problems": problems})
    return _ratio("handoff_compliance", len(b.messages) - len(bad), len(b.messages), {"violations": bad})


def duplicate_calls(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    ok_calls = [s for s in b.tools if s["status"] == "ok"]
    if not ok_calls:
        return _na("duplicate_calls", "no successful tool calls")
    seen: Counter = Counter()
    dups = []
    for s in ok_calls:
        key = (s["parent_span_id"], s["operation"], stable_hash(s.get("input")))
        if seen[key]:
            dups.append({"span_id": s["span_id"], "tool": s["operation"]})
        seen[key] += 1
    return _ratio("duplicate_calls", len(ok_calls) - len(dups), len(ok_calls), {"duplicates": dups})


def retry_policy(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    failed = [s for s in b.tools if s["status"] == "error"]
    if not failed:
        return _na("retry_policy", "no failed tool calls")
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for s in b.tools:
        groups[(s["parent_span_id"], s["operation"])].append(s)
    bad = []
    # Policy (defined here, independently of the runtime): transient errors (timeout / upstream) should be
    # retried at most POLICY_MAX_ATTEMPTS times in total; after an argument error a retry is acceptable only
    # with DIFFERENT arguments (blindly repeating a rejected call is a violation).
    for s in failed:
        siblings = sorted(groups[(s["parent_span_id"], s["operation"])], key=lambda x: x["start_ns"])
        later = [x for x in siblings if x["start_ns"] > s["start_ns"]]
        nxt = later[0] if later else None
        run_len = 1 + sum(1 for x in siblings if x["start_ns"] < s["start_ns"])
        if s["error_type"] in TRANSIENT_ERRORS:
            if run_len > POLICY_MAX_ATTEMPTS:
                bad.append({"span_id": s["span_id"], "problem": "exceeded_max_attempts"})
            elif run_len < POLICY_MAX_ATTEMPTS and nxt is None and b.trace.get("status") != "cancelled":
                bad.append({"span_id": s["span_id"], "problem": "transient_error_not_retried"})
        elif s["error_type"] in ("ToolArgumentError", "UnsafeExpression") and nxt is not None:
            if stable_hash(nxt.get("input")) == stable_hash(s.get("input")):
                bad.append({"span_id": s["span_id"], "problem": "retried_rejected_arguments_unchanged"})
    return _ratio("retry_policy", len(failed) - len(bad), len(failed), {"violations": bad})


def termination(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    term = [e for e in b.events if e["event_type"] == "termination"]
    cfg = ((b.trace.get("attributes") or {}).get("runtime_config") or {})
    max_iter = cfg.get("max_iterations", 3)
    checks = {
        "trace_closed": b.trace.get("status") in ("completed", "failed", "cancelled") and b.trace.get("ended_at") is not None,
        "termination_event": len(term) == 1,
        # observed from checkpoint events, not from the self-reported result (IR-003)
        "iterations_bounded": max([int((e.get("attributes") or {}).get("iteration") or 0) for e in b.events
                                   if e["event_type"] == "checkpoint"] + [0]) <= max_iter,
        "all_spans_closed": all(s["end_ns"] is not None for s in b.spans),
    }
    return _ratio("termination", sum(checks.values()), len(checks), {"checks": checks})


def efficiency(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    calls = b.tools
    if not _reached(b, "search_flights") and not _reached(b, "search_hotels"):
        return _na("efficiency", "research stage not reached")
    agents = {s["agent_id"] for s in b.spans if s["span_kind"] == "agent"}
    minimal = 3
    if "budget" in agents:
        minimal += 1
    if "reviewer" in agents:
        minimal += 3
    if any(s["operation"] == "place_hold" for s in calls):
        minimal += 1
    score = min(1.0, minimal / max(len(calls), 1))
    return MetricResult("efficiency", True, round(score, 4), "pass" if score >= 0.8 else "fail",
                        {"minimal_calls": minimal, "actual_calls": len(calls)})


OUTCOME_METRICS = [task_success, constraint_satisfaction, factual_correctness, completeness]
TRAJECTORY_METRICS = [tool_selection, argument_correctness, handoff_compliance, duplicate_calls, retry_policy,
                      termination, efficiency]


def _spec(b: TraceBundle):
    from ..scenarios import get

    return get(b.trace.get("workflow") or "travel")


def generic_task_success(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    if not expected or not expected.get("outcome"):
        return _na("task_success", "no expected outcome")
    spec = _spec(b)
    got = b.trace.get("outcome")
    ok = got == expected["outcome"]
    art_ok = None
    if ok and got in spec.outcomes_ok:
        art_ok = bool(spec.artifact_ok(b.result, expected))
        ok = art_ok
    return MetricResult("task_success", True, 1.0 if ok else 0.0, "pass" if ok else "fail",
                        {"expected": expected["outcome"], "actual": got, "artifact_ok": art_ok,
                         "reason": b.result.get("reason")})


def generic_handoff(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    if not b.messages:
        return _na("handoff_compliance", "no messages")
    edges = _spec(b).allowed_edges
    by_id = {s["span_id"]: s for s in b.spans}
    bad = []
    for m in b.messages:
        problems = []
        if (m["sender_agent_id"], m["receiver_agent_id"]) not in edges:
            problems.append("edge_not_allowed")
        if not m.get("receive_span_id"):
            problems.append("not_received")
        elif m["send_span_id"] not in {lk["span_id"] for lk in (by_id.get(m["receive_span_id"]) or {}).get("links") or []}:
            problems.append("missing_span_link")
        if problems:
            bad.append({"message_id": m["message_id"], "problems": problems})
    return _ratio("handoff_compliance", len(b.messages) - len(bad), len(b.messages), {"violations": bad})


def generic_tool_selection(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    spec = _spec(b)
    if b.trace.get("outcome") not in spec.outcomes_ok:
        return _na("tool_selection", "not a successful terminal outcome")
    used = {s["operation"] for s in b.tools}
    missing = spec.required_tools - used
    return _ratio("tool_selection", len(spec.required_tools) - len(missing), len(spec.required_tools),
                  {"missing": sorted(missing)})


def generic_arguments(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    calls = b.tools
    if not calls:
        return _na("argument_correctness", "no tool calls")
    bad = [{"span_id": s["span_id"], "tool": s["operation"]} for s in calls if s.get("error_type") in
           ("ToolArgumentError", "UnsafeExpression")]
    return _ratio("argument_correctness", len(calls) - len(bad), len(calls), {"bad_calls": bad})


def external_error_free(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    """External (OTLP-ingested) traces: no unrecovered error spans. A failed attempt followed by a successful span
    of the same agent+operation is counted as recovered."""
    spans = [s for s in b.spans if s["span_kind"] not in ("run",)]
    if not spans:
        return _na("error_free_execution", "no spans")
    errs = [s for s in spans if s["status"] == "error"]
    unrecovered = [s for s in errs if not any(t["status"] == "ok" and t["agent_id"] == s["agent_id"] and
                                              t["operation"] == s["operation"] and t["start_ns"] > s["start_ns"]
                                              for t in spans)]
    ok = not unrecovered
    return MetricResult("error_free_execution", True, 1.0 if ok else 0.0, "pass" if ok else "fail",
                        {"error_spans": len(errs), "unrecovered": [{"span_id": s["span_id"], "agent": s["agent_id"],
                                                                    "operation": s["operation"],
                                                                    "error_type": s["error_type"]} for s in unrecovered]})


def external_handoffs(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    if not b.messages:
        return _na("handoff_completeness", "no explicit message edges in the trace")
    by_id = {s["span_id"]: s for s in b.spans}
    bad = [m["message_id"] for m in b.messages if not m.get("receive_span_id") or m["send_span_id"] not in
           {lk["span_id"] for lk in (by_id.get(m["receive_span_id"]) or {}).get("links") or []}]
    return _ratio("handoff_completeness", len(b.messages) - len(bad), len(b.messages), {"undelivered_or_unlinked": bad})


def external_usage_reported(b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
    llms = [s for s in b.spans if s["span_kind"] == "llm"]
    if not llms:
        return _na("llm_usage_reported", "no llm spans")
    known = [s for s in llms if s["input_tokens"] is not None and s["output_tokens"] is not None]
    return _ratio("llm_usage_reported", len(known), len(llms), {"note": "missing usage stays NULL (never 0)"})


EXTERNAL_OUTCOME = [generic_task_success]
EXTERNAL_TRAJECTORY = [external_error_free, external_handoffs, duplicate_calls, external_usage_reported]
GENERIC_OUTCOME = [generic_task_success]
GENERIC_TRAJECTORY = [generic_tool_selection, generic_arguments, generic_handoff, duplicate_calls, retry_policy, termination]


def evaluate_bundle(b: TraceBundle, expected: dict[str, Any] | None, judges: list[Any] = ()) -> list[tuple[str, MetricResult]]:
    out: list[tuple[str, MetricResult]] = []
    if b.trace.get("scenario_id") == "external":  # OTLP-ingested trace of an external agent framework (v1.5)
        return [("outcome", fn(b, expected)) for fn in EXTERNAL_OUTCOME] + \
            [("trajectory", fn(b, expected)) for fn in EXTERNAL_TRAJECTORY]
    if (b.trace.get("workflow") or "travel") != "travel":
        return [("outcome", fn(b, expected)) for fn in GENERIC_OUTCOME] +                [("trajectory", fn(b, expected)) for fn in GENERIC_TRAJECTORY]
    for fn in OUTCOME_METRICS:
        out.append(("outcome", fn(b, expected)))
    for fn in TRAJECTORY_METRICS:
        out.append(("trajectory", fn(b, expected)))
    return out


async def evaluate_trace(store: Store, trace_id: str, expected: dict[str, Any] | None, *, judges: list[Any] = (),
                         persist: bool = True) -> dict[str, Any]:
    import asyncio

    b = await asyncio.to_thread(TraceBundle.load, store, trace_id)  # ADR-003: never on the event loop
    results = evaluate_bundle(b, expected)
    for j in judges:
        results.append(("outcome", await j.evaluate(b, expected)))
    run_id = new_id()
    rows = []
    for category, r in results:
        rows.append({
            "trace_id": trace_id, "evaluation_run_id": run_id, "category": category, "metric": r.metric,
            "evaluator": r.evaluator, "evaluator_version": r.evaluator_version, "applicable": r.applicable,
            "score": r.score, "passed": r.passed, "verdict": r.verdict,
            "evidence": json.loads(json.dumps({**r.evidence, "expected_supplied": expected is not None}, default=str)),
            "judge": r.judge, "evaluation_status": "provisional", "human_approved": False, "created_at": utc_now_iso(),
        })
    if persist:
        await asyncio.to_thread(store.insert_evaluations, rows)  # ADR-003
    return {"trace_id": trace_id, "evaluation_run_id": run_id, "results": rows}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_cat: dict[str, dict[str, Any]] = {"outcome": {}, "trajectory": {}}
    for r in rows:
        by_cat[r["category"]][r["metric"]] = {"verdict": r["verdict"], "score": r["score"]}
    return by_cat
