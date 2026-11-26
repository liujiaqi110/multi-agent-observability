"""Enterprise workflow: purchase approval.

Roles: supervisor, intake (LLM: parse request), policy (check_policy), budget (get_budget),
approver (deterministic decision + LLM justification), notifier (send_notification: side effect,
idempotent). Outcomes: approved | rejected | clarification | failed.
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

CATEGORIES = {"software": 5000, "hardware": 8000, "travel": 3000, "training": 2500, "consulting": 12000,
              "office": 1500, "marketing": 6000}
DEPARTMENTS = ["Finance", "Legal", "Research", "Support", "Design", "Security", "Facilities", "Sales", "Data",
               "Platform", "Mobile", "Growth", "Procurement", "Quality", "Operations", "People"]
VENDOR_A = ["Acme", "Birch", "Copper", "Dune", "Echo", "Flint", "Grove", "Helix", "Indigo", "Juniper", "Kestrel",
            "Lattice", "Mosaic", "Nexus", "Orbit", "Prism", "Quill", "Rune", "Summit", "Tundra"]
VENDOR_B = ["Supplies", "Partners", "Solutions", "Traders"]
POLICY_VERSION = "approval-policy-v1"


@lru_cache(maxsize=1)
def org() -> dict[str, Any]:
    rng = random.Random(9090)
    depts = {f"dept-{d.lower()}": {"id": f"dept-{d.lower()}", "department": d,
                                   "remaining": rng.choice([800, 2500, 4000, 6500, 9000, 15000, 30000])}
             for d in DEPARTMENTS}
    vendors = {}
    for a in VENDOR_A:
        for b in VENDOR_B:
            vid = f"ven-{a.lower()}-{b.lower()}"
            vendors[vid] = {"id": vid, "vendor": f"{a} {b}", "approved": rng.random() > 0.2}
    cats = {f"cat-{c}": {"id": f"cat-{c}", "category": c, "limit": lim} for c, lim in CATEGORIES.items()}
    return {"version": POLICY_VERSION, "departments": depts, "vendors": vendors, "categories": cats}


def _by(name_key: str, coll: str, value: str) -> dict[str, Any] | None:
    return next((x for x in org()[coll].values() if x[name_key].lower() == str(value).lower()), None)


# ------------------------------------------------------------------------------- tools
def check_policy(category: str, amount: float, vendor: str) -> dict[str, Any]:
    if not isinstance(amount, (int, float)) or amount <= 0:
        raise ToolArgumentError("amount must be > 0")
    cat = _by("category", "categories", category or "")
    ven = _by("vendor", "vendors", vendor or "")
    reasons = []
    if cat is None:
        reasons.append("unknown_category")
    elif amount > cat["limit"]:
        reasons.append("over_category_limit")
    if ven is None:
        reasons.append("unknown_vendor")
    elif not ven["approved"]:
        reasons.append("vendor_not_approved")
    return {"allowed": not reasons, "reasons": reasons, "category": dict(cat) if cat else None,
            "vendor": dict(ven) if ven else None}


def get_budget(department: str) -> dict[str, Any]:
    d = _by("department", "departments", department or "")
    if d is None:
        raise ToolArgumentError(f"unknown department {department}")
    return dict(d)


def lookup(item_id: str) -> dict[str, Any] | None:
    o = org()
    return o["departments"].get(item_id) or o["vendors"].get(item_id) or o["categories"].get(item_id)


# ----------------------------------------------------------------------- mock "model"
def parse_request(text: str) -> dict[str, Any]:
    low = text.lower()
    m = re.search(r"\$\s?([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s?(?:usd|dollars)", low)
    amount = float((m.group(1) or m.group(2)).replace(",", "")) if m else None
    category = next((c for c in CATEGORIES if re.search(rf"\b{c}\b", low)), None)
    vendor = next((v["vendor"] for v in org()["vendors"].values() if v["vendor"].lower() in low), None)
    if vendor is None:
        m = re.search(r"(?:from|vendor|supplier) ([A-Z][a-z]+ (?:Supplies|Partners|Solutions|Traders))", text)
        vendor = m.group(1) if m else None
    dept = next((d for d in DEPARTMENTS if re.search(rf"\b{d.lower()}\b", low)), None)
    return {"amount": amount, "category": category, "vendor": vendor, "department": dept}


def mock_parse(data: Any) -> str:
    return json.dumps(parse_request((data or {}).get("request", "")))


def mock_note(data: Any) -> str:
    d = data or {}
    return (f"Decision: {d.get('decision')}. Amount {d.get('amount')} vs category limit {d.get('limit')} and "
            f"department remaining budget {d.get('remaining')}; reasons: {', '.join(d.get('reasons') or []) or 'none'}.")


PROMPTS = {
    "approval_parse": {"version": "approval-parse-v1", "instruction": "Parse this purchase request.",
                       "system": "Reply ONLY JSON {\"amount\": number|null, \"category\": one of software/hardware/travel/"
                                 "training/consulting/office/marketing or null, \"vendor\": str|null, \"department\": "
                                 "str|null}. Use null for anything not stated."},
    "approval_note": {"version": "approval-note-v1", "instruction": "Write the justification.",
                      "system": "Write one or two sentences justifying the given decision using ONLY the given numbers "
                                "and reasons. Do not change the decision."},
}


# ------------------------------------------------------------------------ orchestration
async def run(sr: ScenarioRun, task: TaskInput) -> FinalResult:
    with sr.agent("supervisor", "coordinate", {"request": task.request}) as sup:
        try:
            return await _run(sr, sup, task)
        except WorkflowFailure as wf:
            return FinalResult(outcome="failed", reason=wf.reason, iterations=wf.iterations)


async def _run(sr: ScenarioRun, sup, task: TaskInput) -> FinalResult:
    corr = f"{task.task_id}:approval"
    env = sr.send(sup, "intake", "request", {"request": task.request}, corr)
    with sr.agent("intake", "parse") as it:
        payload, recv = sr.receive(it, env)
        parsed, _ = await sr.llm_json(it, "approval_parse", {"request": payload["request"]}, deps=[recv])
        try:
            amount = float(parsed["amount"]) if parsed.get("amount") is not None else None
        except (TypeError, ValueError):
            amount = None
        req = {"amount": amount, "category": parsed.get("category"), "vendor": parsed.get("vendor"),
               "department": parsed.get("department")}
        it.set_output(req)
        missing = [k for k in ("amount", "vendor", "department") if not req[k]]
        nxt = sr.send(it, "supervisor" if missing else "policy", "intake_result" if missing else "policy_request",
                      req, corr)
    if nxt.receiver == "supervisor":
        sr.receive(sup, nxt)
        return FinalResult(outcome="clarification", reason="missing:" + ",".join(missing), artifact=req)
    with sr.agent("policy", "check_policy") as po:
        req, recv = sr.receive(po, nxt)
        sr.require(po, req, ["amount", "vendor", "department"], "PolicyRequest")
        pol = await sr.tool(po, "check_policy", {"category": req.get("category") or "", "amount": req["amount"],
                                                 "vendor": req["vendor"]}, deps=[recv])
        out = {**req, "policy": pol.value}
        po.set_output(out)
        b_env = sr.send(po, "budget", "budget_request", out, corr, deps=[recv, pol.span_id])
    with sr.agent("budget", "check_budget") as bu:
        req, recv = sr.receive(bu, b_env)
        bud = await sr.tool(bu, "get_budget", {"department": req["department"]}, deps=[recv])
        out = {**req, "budget": bud.value}
        bu.set_output(out)
        a_env = sr.send(bu, "approver", "decision_request", out, corr, deps=[recv, bud.span_id])
    with sr.agent("approver", "decide") as ap:
        req, recv = sr.receive(ap, a_env)
        reasons = list((req.get("policy") or {}).get("reasons") or [])
        if req["amount"] > (req.get("budget") or {}).get("remaining", 0):
            reasons.append("insufficient_budget")
        decision = "approved" if not reasons else "rejected"
        ap.event("decision", decision=decision, reasons=reasons)
        note_in = {"decision": decision, "amount": req["amount"], "reasons": reasons,
                   "limit": ((req.get("policy") or {}).get("category") or {}).get("limit"),
                   "remaining": (req.get("budget") or {}).get("remaining")}
        note, llm_sid = await sr.llm_text(ap, "approval_note", note_in, deps=[recv])
        out = {**req, "decision": decision, "reasons": reasons, "note": note}
        ap.set_output(out)
        n_env = sr.send(ap, "notifier", "notify_request", out, corr, deps=[recv, llm_sid])
    with sr.agent("notifier", "notify") as nt:
        req, recv = sr.receive(nt, n_env)
        sent = await sr.tool(nt, "send_notification", {"recipient": req["department"],
                                                       "message": f"{req['decision']}: {req.get('note', '')}",
                                                       "idempotency_key": f"{task.task_id}:notify"}, deps=[recv])
        out = {"decision": req["decision"], "reasons": req["reasons"], "notification": sent.value}
        nt.set_output(out)
        s_env = sr.send(nt, "supervisor", "done", out, corr, deps=[recv, sent.span_id])
    res, _ = sr.receive(sup, s_env)
    return FinalResult(outcome=res["decision"], reason=",".join(res["reasons"]) or None, iterations=1,
                       artifact={"decision": res["decision"], "reasons": res["reasons"]})


# ---------------------------------------------------------------- semantic + evaluation
def coverage(request: str, parsed: dict[str, Any]) -> list[str]:
    ref = parse_request(request)
    missing = []
    for k in ("category", "vendor", "department"):
        if ref[k] and str(parsed.get(k) or "").lower() != str(ref[k]).lower():
            missing.append(k)
    if ref["amount"] is not None and not any(abs(n - ref["amount"]) < 0.01 for n in find_numbers(parsed)):
        missing.append("amount")
    return missing


def artifact_ok(result: dict[str, Any], expected: dict[str, Any]) -> bool:
    return (result.get("artifact") or {}).get("decision") == expected.get("decision")


SPEC = ScenarioSpec(
    name="approval", roles=["supervisor", "intake", "policy", "budget", "approver", "notifier"],
    tools={"check_policy": check_policy, "get_budget": get_budget}, prompts=PROMPTS,
    mock={"approval_parse": mock_parse, "approval_note": mock_note}, run=run, lookup=lookup,
    allowed_edges={("supervisor", "intake"), ("intake", "policy"), ("intake", "supervisor"), ("policy", "budget"),
                   ("budget", "approver"), ("approver", "notifier"), ("notifier", "supervisor")},
    required_tools={"check_policy", "get_budget", "send_notification"}, extraction_purposes={"approval_parse"},
    coverage=coverage, artifact_ok=artifact_ok, outcomes_ok={"approved", "rejected"},
)
