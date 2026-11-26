"""Data-analysis scenario over a synthetic sales table.

Roles: supervisor, planner (LLM: question -> query spec), loader (load_rows), analyst (aggregate),
reporter (LLM: one-sentence report), checker (recompute + report grounding).
Outcomes: reported | clarification | no_data | failed.
"""

from __future__ import annotations

import json
import random
import re
from functools import lru_cache
from typing import Any

from ..runtime.contracts import FinalResult, TaskInput
from ..runtime.orchestrator import WorkflowFailure
from ..tools.travel import ToolArgumentError
from .base import ScenarioRun, ScenarioSpec, find_numbers

REGIONS = ["North", "South", "East", "West", "Central", "Coastal"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
PRODUCTS = ["Aurora Lamp", "Basalt Kettle", "Cedar Desk", "Delta Drone", "Ember Heater", "Fjord Jacket",
            "Glacier Bottle", "Harbor Chair", "Iris Speaker", "Jade Blender", "Krona Watch", "Lumen Router",
            "Mesa Backpack", "Nimbus Pillow", "Onyx Keyboard", "Pine Shelf", "Quartz Clock", "Ridge Boots"]
TABLE_VERSION = "sales-v1"


@lru_cache(maxsize=1)
def table() -> dict[str, dict[str, Any]]:
    rng = random.Random(777)
    rows = {}
    for p in PRODUCTS:
        base = rng.randint(20, 400)
        price = round(rng.uniform(9, 240), 2)
        for r in REGIONS:
            for m in range(1, 13):
                units = max(1, int(base * rng.uniform(0.6, 1.4)))
                rid = f"row-{len(rows) + 1:05d}"
                rows[rid] = {"id": rid, "product": p, "region": r, "month": m, "units": units,
                             "revenue": round(units * price, 2)}
    return rows


def months_of(period: str | None) -> list[int]:
    if not period:
        return list(range(1, 13))
    p = period.lower()
    m = re.fullmatch(r"q([1-4])", p)
    if m:
        q = int(m.group(1))
        return [3 * q - 2, 3 * q - 1, 3 * q]
    m = re.fullmatch(r"h([12])", p)
    if m:
        return list(range(1, 7)) if m.group(1) == "1" else list(range(7, 13))
    if p in MONTHS:
        return [MONTHS.index(p) + 1]
    return list(range(1, 13))


# ------------------------------------------------------------------------------- tools
def load_rows(product: str, region: str | None = None, months: list[int] | None = None) -> dict[str, Any]:
    if not isinstance(product, str) or not product:
        raise ToolArgumentError("product required")
    months = months or list(range(1, 13))
    if any(not isinstance(m, int) or not 1 <= m <= 12 for m in months):
        raise ToolArgumentError("months must be integers 1..12")
    rows = [dict(r) for r in table().values() if r["product"].lower() == product.lower()
            and (region is None or r["region"].lower() == str(region).lower()) and r["month"] in months]
    return {"rows": sorted(rows, key=lambda r: r["id"])}


def _agg(rows: list[dict[str, Any]], metric: str, agg: str) -> float:
    if metric not in ("units", "revenue") or agg not in ("sum", "avg_per_month"):
        raise ToolArgumentError("metric must be units|revenue and agg sum|avg_per_month")
    total = sum(r[metric] for r in rows)
    if agg == "sum":
        return round(total, 2)
    months = {r["month"] for r in rows}
    return round(total / len(months), 2) if months else 0.0


def aggregate(rows: list[dict[str, Any]], metric: str, agg: str) -> dict[str, Any]:
    return {"value": _agg(rows, metric, agg), "n_rows": len(rows), "metric": metric, "agg": agg}


def recompute(product: str, region: str | None, months: list[int], metric: str, agg: str) -> dict[str, Any]:
    return {"value": _agg(load_rows(product, region, months)["rows"], metric, agg)}


def lookup(item_id: str) -> dict[str, Any] | None:
    return table().get(item_id)


# ----------------------------------------------------------------------- mock "model"
def parse_question(q: str) -> dict[str, Any]:
    low = q.lower()
    product = next((p for p in PRODUCTS if p.lower() in low), None)
    if product is None:
        m = re.search(r"(?:of|for) (?:the )?([A-Z][a-z]+ [A-Z][a-z]+)", q)
        product = m.group(1) if m else None
    region = next((r for r in REGIONS if re.search(rf"\b{r.lower()}\b", low)), None)
    period = None
    m = re.search(r"\b(q[1-4]|h[12])\b", low)
    if m:
        period = m.group(1).upper()
    else:
        period = next((mo.title() for mo in MONTHS if mo in low), None)
    metric = "revenue" if any(w in low for w in ("revenue", "sales value", "earn", "income")) else "units"
    agg = "avg_per_month" if any(w in low for w in ("average", "avg", "per month", "mean")) else "sum"
    return {"product": product, "region": region, "period": period, "metric": metric, "agg": agg}


def mock_plan(data: Any) -> str:
    return json.dumps(parse_question((data or {}).get("question", "")))


def mock_report(data: Any) -> str:
    d = data or {}
    scope = d.get("region") or "all regions"
    return (f"{d.get('product')} {d.get('metric')} ({d.get('agg')}) in {scope} for {d.get('period') or 'the year'}: "
            f"{d.get('value')}.")


PROMPTS = {
    "data_plan": {"version": "data-plan-v1", "instruction": "Turn this question into a query.",
                  "system": "Reply ONLY JSON {\"product\": str|null, \"region\": one of North/South/East/West/Central/"
                            "Coastal or null for all regions, \"period\": \"Q1\"-\"Q4\" | \"H1\"/\"H2\" | month name | null "
                            "for the full year, \"metric\": \"units\"|\"revenue\", \"agg\": \"sum\"|\"avg_per_month\"}."},
    "data_report": {"version": "data-report-v1", "instruction": "Write the one-sentence report.",
                    "system": "Write one sentence reporting the computed value exactly as given (do not round or change "
                              "it), mentioning the product, region scope and period."},
}


# ------------------------------------------------------------------------ orchestration
async def run(sr: ScenarioRun, task: TaskInput) -> FinalResult:
    with sr.agent("supervisor", "coordinate", {"question": task.request}) as sup:
        try:
            return await _run(sr, sup, task)
        except WorkflowFailure as wf:
            return FinalResult(outcome="failed", reason=wf.reason, iterations=wf.iterations)


async def _run(sr: ScenarioRun, sup, task: TaskInput) -> FinalResult:
    env = sr.send(sup, "planner", "question", {"question": task.request}, f"{task.task_id}:plan")
    with sr.agent("planner", "plan_query") as pl:
        payload, recv = sr.receive(pl, env)
        plan, _ = await sr.llm_json(pl, "data_plan", {"question": payload["question"]}, deps=[recv])
        query = {"product": plan.get("product"), "region": plan.get("region"), "period": plan.get("period"),
                 "metric": plan.get("metric") if plan.get("metric") in ("units", "revenue") else "units",
                 "agg": plan.get("agg") if plan.get("agg") in ("sum", "avg_per_month") else "sum"}
        query["months"] = months_of(query["period"])
        pl.set_output(query)
        nxt = sr.send(pl, "supervisor" if not query["product"] else "loader",
                      "plan_result" if not query["product"] else "load_request", query, f"{task.task_id}:plan")
    if nxt.receiver == "supervisor":
        sr.receive(sup, nxt)
        return FinalResult(outcome="clarification", reason="product_missing", artifact=query)
    back = nxt
    for iteration in range(1, sr.cfg.max_iterations + 1):
        corr = f"{task.task_id}:iter{iteration}"
        with sr.agent("loader", "load") as ld:
            q, recv = sr.receive(ld, back)
            sr.require(ld, q, ["product", "months", "metric", "agg"], "LoadRequest")
            res = await sr.tool(ld, "load_rows", {"product": q["product"], "region": q.get("region"),
                                                  "months": q["months"]}, deps=[recv])
            out = {**q, "rows": res.value["rows"]}
            ld.set_output(out)
            if not out["rows"]:
                a_env = sr.send(ld, "supervisor", "load_result", out, corr, deps=[res.span_id])
            else:
                a_env = sr.send(ld, "analyst", "dataset", out, corr, deps=[recv, res.span_id])
        if a_env.receiver == "supervisor":
            sr.receive(sup, a_env)
            return FinalResult(outcome="no_data", reason="no_rows", iterations=iteration)
        with sr.agent("analyst", "analyse") as an:
            ds, recv = sr.receive(an, a_env)
            agg = await sr.tool(an, "aggregate", {"rows": ds["rows"], "metric": ds["metric"], "agg": ds["agg"]},
                                deps=[recv])
            result = {k: ds.get(k) for k in ("product", "region", "period", "months", "metric", "agg")}
            result.update(value=agg.value["value"], n_rows=agg.value["n_rows"])
            an.set_output(result)
            r_env = sr.send(an, "reporter", "result", result, corr, deps=[recv, agg.span_id])
        with sr.agent("reporter", "report") as rp:
            res_in, recv = sr.receive(rp, r_env)
            text, llm_sid = await sr.llm_text(rp, "data_report", res_in, deps=[recv])
            report = {**res_in, "report": text}
            rp.set_output(report)
            c_env = sr.send(rp, "checker", "report", report, corr, deps=[recv, llm_sid])
        with sr.agent("checker", "check") as ck:
            rep, recv = sr.receive(ck, c_env)
            truth = await sr.tool(ck, "recompute", {"product": q["product"], "region": q.get("region"),
                                                    "months": q["months"], "metric": q["metric"], "agg": q["agg"]},
                                  deps=[recv])
            problems = []
            if abs(float(rep.get("value", 0)) - truth.value["value"]) > 0.01:
                problems.append("value_mismatch")
                ck.event("fact.mismatch", kind="aggregate", item_id=None, field="value", claimed=rep.get("value"),
                         verified=truth.value["value"], verify_span_id=truth.span_id, evidence_span_id=recv)
            if not any(abs(n - truth.value["value"]) <= 0.01 for n in find_numbers(rep.get("report", ""))):
                problems.append("report_value_missing_or_wrong")
            if problems:
                ck.event("validation.failed", contract="ReportChecks", codes=problems)
            review = {"approved": not problems, "problems": problems}
            ck.set_output(review)
            s_env = sr.send(ck, "supervisor", "review", review, corr, deps=[recv, truth.span_id])
        review, _ = sr.receive(sup, s_env)
        sr.checkpoint(sup, "review", iteration, {"review": review})
        if review["approved"]:
            return FinalResult(outcome="reported", iterations=iteration,
                               artifact={"value": rep["value"], "report": rep["report"]})
        sup.event("decision", decision="revise", iteration=iteration, problems=problems)
        back = sr.send(sup, "loader", "load_request", q, corr)
    raise WorkflowFailure("max_iterations_exceeded", iterations=sr.cfg.max_iterations)


# ---------------------------------------------------------------- semantic + evaluation
def coverage(request: str, parsed: dict[str, Any]) -> list[str]:
    ref = parse_question(request)
    missing = []
    for k in ("product", "region", "period"):
        if ref[k] and str(parsed.get(k) or "").lower() != str(ref[k]).lower():
            missing.append(k)
    return missing


def artifact_ok(result: dict[str, Any], expected: dict[str, Any]) -> bool:
    art = result.get("artifact") or {}
    v = expected.get("value")
    return v is not None and art.get("value") is not None and abs(float(art["value"]) - v) <= 0.01 and \
        any(abs(n - v) <= 0.01 for n in find_numbers(art.get("report", "")))


SPEC = ScenarioSpec(
    name="data", roles=["supervisor", "planner", "loader", "analyst", "reporter", "checker"],
    tools={"load_rows": load_rows, "aggregate": aggregate, "recompute": recompute}, prompts=PROMPTS,
    mock={"data_plan": mock_plan, "data_report": mock_report}, run=run, lookup=lookup,
    allowed_edges={("supervisor", "planner"), ("planner", "loader"), ("planner", "supervisor"), ("loader", "analyst"),
                   ("loader", "supervisor"), ("analyst", "reporter"), ("reporter", "checker"), ("checker", "supervisor"),
                   ("supervisor", "loader")},
    required_tools={"load_rows", "aggregate", "recompute"}, extraction_purposes={"data_plan"}, coverage=coverage,
    artifact_ok=artifact_ok, outcomes_ok={"reported"},
)
