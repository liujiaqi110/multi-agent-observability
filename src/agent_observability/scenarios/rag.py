"""Multi-agent RAG over a synthetic company knowledge base.

Roles: supervisor, planner (LLM: question -> company + attributes), retriever (search_docs),
synthesizer (LLM: answer record from documents), verifier (kb_lookup per attribute).
Outcomes: answered | clarification | not_found | failed.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from functools import lru_cache
from typing import Any

from ..runtime.contracts import FinalResult, TaskInput
from ..runtime.orchestrator import WorkflowFailure
from ..tools.travel import ToolArgumentError
from .base import Finding, ScenarioRun, ScenarioSpec

ATTRS = ["founded", "hq", "employees", "revenue", "ceo", "sector"]
ATTR_WORDS = {
    "founded": ["founded", "established", "founding year", "year of founding"],
    "hq": ["headquarter", "headquartered", "based", "head office"],
    "employees": ["employees", "staff", "headcount", "workforce"],
    "revenue": ["revenue", "turnover", "sales"],
    "ceo": ["ceo", "chief executive", "who leads", "run by"],
    "sector": ["sector", "industry"],
}
CITIES = ["Oslo", "Lyon", "Austin", "Osaka", "Porto", "Graz", "Leeds", "Turin", "Busan", "Perth", "Quito", "Malmo"]
SECTORS = ["logistics", "biotech", "fintech", "energy", "retail", "robotics", "media", "agritech"]
PEOPLE = ["Ana Ruiz", "Ben Okafor", "Chen Wei", "Dara Novak", "Eli Haddad", "Fay Lund", "Gus Moreau", "Hana Sato",
          "Ivo Petrov", "Jia Lim", "Kai Berg", "Lea Costa"]
PREFIX = ["Nor", "Vel", "Arc", "Qua", "Lum", "Tes", "Bri", "Cor", "Zen", "Hal", "Mar", "Ost", "Pyr", "Sol", "Ver", "Kal"]
STEM = ["vale", "tron", "ion", "ex", "ora", "ix", "dyne", "nova", "grid", "stone"]
SUFFIX = ["Systems", "Labs", "Holdings", "Works", "Analytics", "Group"]
KB_VERSION = "rag-kb-v1"


@lru_cache(maxsize=1)
def kb() -> dict[str, Any]:
    rng = random.Random(4242)
    names: set[str] = set()
    companies, docs = {}, {}
    while len(companies) < 90:
        name = f"{rng.choice(PREFIX)}{rng.choice(STEM)} {rng.choice(SUFFIX)}"
        if name in names:
            continue
        names.add(name)
        cid = f"co-{len(companies) + 1:03d}"
        c = {"id": cid, "name": name, "founded": rng.randint(1951, 2019), "hq": rng.choice(CITIES),
             "employees": rng.randint(40, 48000), "revenue": round(rng.uniform(3, 9000), 1),
             "ceo": rng.choice(PEOPLE), "sector": rng.choice(SECTORS)}
        companies[cid] = c
        docs[f"doc-{cid}-p"] = {"id": f"doc-{cid}-p", "company_id": cid, "company": name, "kind": "profile",
                                "founded": c["founded"], "hq": c["hq"], "ceo": c["ceo"], "sector": c["sector"]}
        docs[f"doc-{cid}-f"] = {"id": f"doc-{cid}-f", "company_id": cid, "company": name, "kind": "financials",
                                "employees": c["employees"], "revenue": c["revenue"]}
    return {"version": KB_VERSION, "companies": companies, "docs": docs}


def company_ids() -> list[str]:
    return sorted(kb()["companies"])


# ------------------------------------------------------------------------------- tools
def search_docs(company: str) -> dict[str, Any]:
    if not isinstance(company, str) or not company.strip():
        raise ToolArgumentError("company must be a non-empty string")
    q = company.strip().lower()
    docs = [dict(d) for d in kb()["docs"].values() if d["company"].lower() == q]
    return {"docs": sorted(docs, key=lambda d: d["id"])}


def kb_lookup(company_id: str, attribute: str) -> dict[str, Any]:
    if attribute not in ATTRS:
        raise ToolArgumentError(f"unknown attribute {attribute}")
    c = kb()["companies"].get(company_id)
    return {"found": c is not None, "value": c.get(attribute) if c else None}


def lookup(item_id: str) -> dict[str, Any] | None:
    k = kb()
    return k["docs"].get(item_id) or k["companies"].get(item_id)


# ----------------------------------------------------------------------- mock "model"
def parse_question(q: str) -> dict[str, Any]:
    m = re.search(r"([A-Z][a-z]+(?:[a-z]+)? (?:Systems|Labs|Holdings|Works|Analytics|Group))", q)
    low = q.lower()
    attrs = [a for a in ATTRS if any(w in low for w in ATTR_WORDS[a])]
    return {"company": m.group(1) if m else None, "attributes": attrs}


def mock_plan(data: Any) -> str:
    return json.dumps(parse_question((data or {}).get("question", "")))


def mock_answer(data: Any) -> str:
    docs = (data or {}).get("docs") or []
    attrs = (data or {}).get("attributes") or []
    ans: dict[str, Any] = {"id": docs[0]["company_id"] if docs else None, "company": docs[0]["company"] if docs else None}
    cites: dict[str, str] = {}
    for a in attrs:
        for d in docs:
            if a in d:
                ans[a] = d[a]
                cites[a] = d["id"]
                break
    parts = [f"{a} {ans[a]}" for a in attrs if a in ans]
    ans["citations"] = cites
    ans["text"] = f"{ans.get('company')}: " + "; ".join(parts) + "."
    return json.dumps(ans)


PROMPTS = {
    "rag_plan": {"version": "rag-plan-v1", "instruction": "Analyse this question.",
                 "system": "Extract from the question the company name and which attributes are asked. Reply ONLY JSON "
                           '{"company": <exact company name or null>, "attributes": [subset of founded, hq, employees, '
                           'revenue, ceo, sector]}.'},
    "rag_answer": {"version": "rag-answer-v1", "instruction": "Answer using only these documents.",
                   "system": "Answer the requested attributes using ONLY the given documents. Reply ONLY JSON: "
                             '{"id": <company_id>, "company": <name>, <attribute>: <value exactly as in the document> '
                             'for each requested attribute, "citations": {<attribute>: <doc id>}, "text": <one sentence '
                             'answer>}.'},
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
        plan, _ = await sr.llm_json(pl, "rag_plan", {"question": payload["question"]}, deps=[recv])
        attrs = [a for a in (plan.get("attributes") or []) if a in ATTRS]
        q = {"company": plan.get("company"), "attributes": attrs}
        pl.set_output(q)
        if not q["company"] or not attrs:
            back = sr.send(pl, "supervisor", "plan_result", q, f"{task.task_id}:plan")
        else:
            back = sr.send(pl, "retriever", "retrieve_request", q, f"{task.task_id}:plan")
    if back.receiver == "supervisor":
        sr.receive(sup, back)
        sup.event("decision", decision="request_clarification")
        return FinalResult(outcome="clarification", reason="company_or_attributes_missing", artifact=q)
    feedback: list[str] = []
    for iteration in range(1, sr.cfg.max_iterations + 1):
        corr = f"{task.task_id}:iter{iteration}"
        with sr.agent("retriever", "retrieve") as rt:
            req, recv = sr.receive(rt, back) if iteration == 1 else sr.receive(rt, back)
            sr.require(rt, req, ["company", "attributes"], "RetrieveRequest")
            res = await sr.tool(rt, "search_docs", {"company": req["company"]}, deps=[recv])
            docs = [d for d in res.value["docs"] if any(a in d for a in req["attributes"])]
            out = {"company": req["company"], "attributes": req["attributes"], "docs": docs}
            rt.set_output(out)
            if not docs:
                nxt = sr.send(rt, "supervisor", "retrieve_result", out, corr, deps=[res.span_id])
            else:
                nxt = sr.send(rt, "synthesizer", "synthesize_request", out, corr, deps=[res.span_id])
        if nxt.receiver == "supervisor":
            sr.receive(sup, nxt)
            return FinalResult(outcome="not_found", reason="no_documents", iterations=iteration)
        with sr.agent("synthesizer", "synthesize") as sy:
            req, recv = sr.receive(sy, nxt)
            ans, llm_sid = await sr.llm_json(sy, "rag_answer", {"attributes": req["attributes"], "docs": req["docs"],
                                                                 "feedback": feedback}, deps=[recv])
            sy.set_output(ans)
            ver_env = sr.send(sy, "verifier", "answer", ans, corr, deps=[recv, llm_sid])
        with sr.agent("verifier", "verify") as vf:
            ans, recv = sr.receive(vf, ver_env)
            cid = ans.get("id")
            asked = [a for a in req["attributes"]]
            checks = await asyncio.gather(*(sr.tool(vf, "kb_lookup", {"company_id": cid, "attribute": a}, deps=[recv])
                                            for a in asked), return_exceptions=True)
            problems = []
            for a, chk in zip(asked, checks, strict=True):
                if isinstance(chk, Exception):
                    problems.append({"code": "verify_unavailable", "attribute": a})
                    continue
                if not chk.value["found"] or ans.get(a) != chk.value["value"]:
                    problems.append({"code": "attribute_mismatch", "attribute": a})
                    vf.event("fact.mismatch", kind="company", item_id=cid, field=a, claimed=ans.get(a),
                             verified=chk.value["value"], verify_span_id=chk.span_id, evidence_span_id=recv)
            review = {"approved": not problems, "problems": problems}
            if problems:
                vf.event("validation.failed", contract="AnswerChecks", codes=[p["code"] for p in problems])
            vf.set_output(review)
            r_env = sr.send(vf, "supervisor", "review", review, corr, deps=[recv])
        review, _ = sr.receive(sup, r_env)
        sr.checkpoint(sup, "review", iteration, {"answer": ans, "review": review})
        if review["approved"]:
            sup.event("decision", decision="approve", iteration=iteration)
            return FinalResult(outcome="answered", iterations=iteration,
                               artifact={k: v for k, v in ans.items() if k in ATTRS or k in ("id", "company", "text")})
        feedback = [p["attribute"] for p in review["problems"]]
        sup.event("decision", decision="revise", iteration=iteration, problems=feedback)
        back = sr.send(sup, "retriever", "retrieve_request", {"company": q["company"], "attributes": attrs}, corr)
    raise WorkflowFailure("max_iterations_exceeded", iterations=sr.cfg.max_iterations)


# ---------------------------------------------------------------- semantic + evaluation
def coverage(request: str, parsed: dict[str, Any]) -> list[str]:
    ref = parse_question(request)
    missing = [f"attribute:{a}" for a in ref["attributes"] if a not in (parsed.get("attributes") or [])]
    if ref["company"] and (parsed.get("company") or "").lower() != ref["company"].lower():
        missing.append("company")
    return missing


def artifact_ok(result: dict[str, Any], expected: dict[str, Any]) -> bool:
    art = result.get("artifact") or {}
    want = expected.get("answer") or {}
    return all(art.get(k) == v for k, v in want.items())


SPEC = ScenarioSpec(
    name="rag", roles=["supervisor", "planner", "retriever", "synthesizer", "verifier"],
    tools={"search_docs": search_docs, "kb_lookup": kb_lookup}, prompts=PROMPTS,
    mock={"rag_plan": mock_plan, "rag_answer": mock_answer}, run=run, lookup=lookup,
    allowed_edges={("supervisor", "planner"), ("planner", "retriever"), ("planner", "supervisor"),
                   ("retriever", "synthesizer"), ("retriever", "supervisor"), ("synthesizer", "verifier"),
                   ("verifier", "supervisor"), ("supervisor", "retriever")},
    required_tools={"search_docs"}, extraction_purposes={"rag_plan"}, coverage=coverage, artifact_ok=artifact_ok,
    outcomes_ok={"answered"},
)

_unused = Finding  # re-exported type used by other scenarios
