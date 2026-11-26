"""Software-development scenario: requirements -> spec -> code (pricing expression) -> tests -> review.

Generated "code" is a Python *expression* over ``qty`` and ``unit_price`` executed by a
whitelisting AST evaluator (no names other than the two inputs, no calls, no attributes).
Roles: supervisor, architect (LLM spec), coder (LLM expression), tester (make_tests/run_tests),
reviewer (static_check). Outcomes: delivered | rejected | clarification | failed.
"""

from __future__ import annotations

import ast
import json
import operator as op
import re
from typing import Any

from ..runtime.contracts import FinalResult, TaskInput
from ..runtime.orchestrator import WorkflowFailure
from ..tools.travel import ToolArgumentError
from .base import Finding, ScenarioRun, ScenarioSpec

REQ_ORDER = ["bulk", "discount", "shipping", "tax"]
_BIN = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv}
_CMP = {ast.Lt: op.lt, ast.LtE: op.le, ast.Gt: op.gt, ast.GtE: op.ge}


class UnsafeExpression(ToolArgumentError):
    pass


def safe_eval(expr: str, env: dict[str, float]) -> float:
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise UnsafeExpression(f"syntax error: {exc.msg}") from exc

    def ev(n: ast.AST) -> Any:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return n.value
        if isinstance(n, ast.Name) and n.id in env:
            return env[n.id]
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -ev(n.operand)
        if isinstance(n, ast.IfExp):
            return ev(n.body) if ev(n.test) else ev(n.orelse)
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in _CMP:
            return _CMP[type(n.ops[0])](ev(n.left), ev(n.comparators[0]))
        raise UnsafeExpression(f"disallowed syntax: {type(n).__name__}")

    return float(ev(tree))


def reference_total(reqs: list[dict[str, Any]], qty: float, unit_price: float) -> float:
    by = {r["type"]: r for r in reqs}
    total = qty * unit_price
    if "bulk" in by and qty >= by["bulk"]["min_qty"]:
        total *= 1 - by["bulk"]["percent"] / 100
    if "discount" in by:
        total *= 1 - by["discount"]["percent"] / 100
    if "shipping" in by and total < by["shipping"]["threshold"]:
        total += by["shipping"]["fee"]
    if "tax" in by:
        total *= 1 + by["tax"]["percent"] / 100
    return round(total, 4)


def build_expression(reqs: list[dict[str, Any]]) -> str:
    by = {r["type"]: r for r in reqs}
    e = "qty * unit_price"
    if "bulk" in by:
        e = f"({e}) * ((1 - {by['bulk']['percent']} / 100) if qty >= {by['bulk']['min_qty']} else 1)"
    if "discount" in by:
        e = f"({e}) * (1 - {by['discount']['percent']} / 100)"
    if "shipping" in by:
        e = f"({e}) + ({by['shipping']['fee']} if ({e}) < {by['shipping']['threshold']} else 0)"
    if "tax" in by:
        e = f"({e}) * (1 + {by['tax']['percent']} / 100)"
    return e


# ------------------------------------------------------------------------------- tools
CASE_INPUTS = [(1, 9.5), (3, 20.0), (12, 4.0), (25, 3.2), (7, 61.0)]


def make_tests(requirements: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(requirements, list):
        raise ToolArgumentError("requirements must be a list")
    cases = [{"id": f"case-{i + 1}", "qty": q, "unit_price": p, "expected": reference_total(requirements, q, p)}
             for i, (q, p) in enumerate(CASE_INPUTS)]
    return {"cases": cases}


def run_tests(expression: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    failures = []
    for c in cases:
        got = safe_eval(expression, {"qty": c["qty"], "unit_price": c["unit_price"]})
        if abs(got - c["expected"]) > 0.005:  # expected values are rounded to 4 decimals (half-cent tolerance)
            failures.append({"case": c["id"], "expected": c["expected"], "got": round(got, 4)})
    return {"passed": len(cases) - len(failures), "failed": len(failures), "failures": failures}


def static_check(expression: str) -> dict[str, Any]:
    try:
        safe_eval(expression, {"qty": 1.0, "unit_price": 1.0})
        return {"ok": True, "issues": []}
    except UnsafeExpression as exc:
        return {"ok": False, "issues": [str(exc)]}


def lookup(item_id: str) -> dict[str, Any] | None:
    return None  # no external catalog in this scenario; see validate()


# ----------------------------------------------------------------------- mock "model"
def parse_requirements(text: str) -> dict[str, Any]:
    t = " ".join(text.split()).lower()
    reqs: list[dict[str, Any]] = []
    m = re.search(r"(\d+(?:\.\d+)?)\s*% (?:bulk|volume) discount (?:for|on|when) (?:orders of |ordering )?(\d+)", t) or \
        re.search(r"(?:bulk|volume) discount of (\d+(?:\.\d+)?)\s*% (?:from|for|at) (\d+)", t)
    if m:
        reqs.append({"type": "bulk", "percent": float(m.group(1)), "min_qty": int(m.group(2))})
    m = re.search(r"(\d+(?:\.\d+)?)\s*% (?:discount|off)", t) or \
        re.search(r"(?<!bulk )(?<!volume )discount of (\d+(?:\.\d+)?)\s*%", t)
    if m:
        reqs.append({"type": "discount", "percent": float(m.group(1))})
    m = re.search(r"(?:shipping|delivery) (?:fee )?of \$?(\d+(?:\.\d+)?) (?:if|when|for orders) (?:the )?(?:subtotal|order|total)?\s*"
                  r"(?:is )?(?:below|under|less than) \$?(\d+(?:\.\d+)?)", t)
    if m:
        reqs.append({"type": "shipping", "fee": float(m.group(1)), "threshold": float(m.group(2))})
    m = re.search(r"(\d+(?:\.\d+)?)\s*% (?:tax|vat|sales tax)", t) or re.search(r"(?:tax|vat) of (\d+(?:\.\d+)?)\s*%", t)
    if m:
        reqs.append({"type": "tax", "percent": float(m.group(1))})
    reqs.sort(key=lambda r: REQ_ORDER.index(r["type"]))
    return {"function": "total_price", "inputs": ["qty", "unit_price"], "requirements": reqs}


def mock_spec(data: Any) -> str:
    return json.dumps(parse_requirements((data or {}).get("request", "")))


def mock_code(data: Any) -> str:
    return json.dumps({"expression": build_expression((data or {}).get("requirements") or [])})


PROMPTS = {
    "code_spec": {"version": "code-spec-v1", "instruction": "Turn this request into a specification.",
                  "system": "Convert the pricing-function request into JSON: {\"function\": \"total_price\", \"inputs\": "
                            "[\"qty\", \"unit_price\"], \"requirements\": [...]} where each requirement is one of "
                            "{\"type\":\"bulk\",\"percent\":p,\"min_qty\":n}, {\"type\":\"discount\",\"percent\":p}, "
                            "{\"type\":\"shipping\",\"fee\":f,\"threshold\":t}, {\"type\":\"tax\",\"percent\":p}. "
                            "Order: bulk, discount, shipping, tax. Reply ONLY JSON."},
    "code_write": {"version": "code-write-v1", "instruction": "Implement this specification.",
                   "system": "Write ONE Python expression over variables qty and unit_price implementing the spec. Apply in "
                             "order: bulk discount (only if qty >= min_qty), discount, shipping fee (added if the running "
                             "total is below threshold), tax. Use only numbers, + - * /, comparisons and 'x if c else y'. "
                             "Reply ONLY JSON {\"expression\": \"...\"}."},
}


# ------------------------------------------------------------------------ orchestration
async def run(sr: ScenarioRun, task: TaskInput) -> FinalResult:
    with sr.agent("supervisor", "coordinate", {"request": task.request}) as sup:
        try:
            return await _run(sr, sup, task)
        except WorkflowFailure as wf:
            return FinalResult(outcome="failed", reason=wf.reason, iterations=wf.iterations)


async def _run(sr: ScenarioRun, sup, task: TaskInput) -> FinalResult:
    env = sr.send(sup, "architect", "request", {"request": task.request}, f"{task.task_id}:spec")
    with sr.agent("architect", "write_spec") as ar:
        payload, recv = sr.receive(ar, env)
        spec, _ = await sr.llm_json(ar, "code_spec", {"request": payload["request"]}, deps=[recv])
        reqs = [r for r in (spec.get("requirements") or []) if isinstance(r, dict) and r.get("type") in REQ_ORDER]
        spec = {"function": spec.get("function", "total_price"), "inputs": ["qty", "unit_price"], "requirements": reqs}
        ar.set_output(spec)
        if not reqs:
            back = sr.send(ar, "supervisor", "spec_result", spec, f"{task.task_id}:spec")
        else:
            back = sr.send(ar, "coder", "spec", spec, f"{task.task_id}:spec")
    if back.receiver == "supervisor":
        sr.receive(sup, back)
        return FinalResult(outcome="clarification", reason="no_requirements_found", artifact=spec)
    failures: list[dict[str, Any]] = []
    for iteration in range(1, sr.cfg.max_iterations + 1):
        corr = f"{task.task_id}:iter{iteration}"
        with sr.agent("coder", "implement") as cd:
            spec_in, recv = sr.receive(cd, back)
            sr.require(cd, spec_in, ["requirements"], "Spec")
            code, llm_sid = await sr.llm_json(cd, "code_write", {"requirements": spec_in["requirements"],
                                                                 "failing_cases": failures}, deps=[recv])
            impl = {"expression": str(code.get("expression", "")), "requirements": spec_in["requirements"]}
            cd.set_output(impl)
            t_env = sr.send(cd, "tester", "implementation", impl, corr, deps=[recv, llm_sid])
        with sr.agent("tester", "test") as ts:
            impl, recv = sr.receive(ts, t_env)
            cases = await sr.tool(ts, "make_tests", {"requirements": impl["requirements"]}, deps=[recv])
            try:
                result = await sr.tool(ts, "run_tests", {"expression": impl["expression"],
                                                          "cases": cases.value["cases"]}, deps=[recv, cases.span_id])
                report = {**result.value, "expression": impl["expression"]}
                deps = [recv, result.span_id]
            except ToolArgumentError as exc:
                report = {"passed": 0, "failed": len(cases.value["cases"]), "failures": [{"error": str(exc)}],
                          "expression": impl["expression"]}
                deps = [recv]
            if report["failed"]:
                ts.event("validation.failed", contract="UnitTests", failed=report["failed"])
            ts.set_output(report)
            r_env = sr.send(ts, "reviewer", "test_report", report, corr, deps=deps)
        with sr.agent("reviewer", "review") as rv:
            report, recv = sr.receive(rv, r_env)
            st = await sr.tool(rv, "static_check", {"expression": report["expression"]}, deps=[recv])
            approved = report["failed"] == 0 and st.value["ok"]
            review = {"approved": approved, "failures": report.get("failures", [])[:5], "issues": st.value["issues"],
                      "expression": report["expression"]}
            rv.set_output(review)
            s_env = sr.send(rv, "supervisor", "review", review, corr, deps=[recv, st.span_id])
        review, _ = sr.receive(sup, s_env)
        sr.checkpoint(sup, "review", iteration, {"review": review})
        if review["approved"]:
            return FinalResult(outcome="delivered", iterations=iteration,
                               artifact={"expression": review["expression"], "requirements": spec["requirements"]})
        failures = review["failures"]
        sup.event("decision", decision="revise", iteration=iteration)
        back = sr.send(sup, "coder", "spec", spec, corr)
    return FinalResult(outcome="rejected", reason="tests_still_failing", iterations=sr.cfg.max_iterations)


# ---------------------------------------------------------------- semantic + evaluation
def _req_numbers(reqs: list[dict[str, Any]]) -> set[float]:
    return {float(v) for r in reqs for k, v in r.items() if k != "type" and isinstance(v, (int, float))}


def coverage(request: str, parsed: dict[str, Any]) -> list[str]:
    ref = parse_requirements(request)["requirements"]
    got = {r.get("type") for r in (parsed.get("requirements") or []) if isinstance(r, dict)}
    missing = [f"requirement:{r['type']}" for r in ref if r["type"] not in got]
    have = _req_numbers([r for r in (parsed.get("requirements") or []) if isinstance(r, dict)])
    missing += [f"value:{v}" for v in sorted(_req_numbers(ref)) if v not in have]
    return missing


def validate(spans: list[dict[str, Any]]) -> list[Finding]:
    """Recompute every test case's expected value from the requirements the tester was given."""
    out: list[Finding] = []
    for s in spans:
        if s["operation"] != "make_tests" or s["status"] != "ok":
            continue
        reqs = (s.get("input") or {}).get("requirements") or []
        try:
            truth = {c["id"]: reference_total(reqs, c["qty"], c["unit_price"]) for c in (s.get("output") or {}).get("cases", [])}
        except (KeyError, TypeError):
            continue
        for c in (s.get("output") or {}).get("cases", []):
            if abs(c.get("expected", 0) - truth[c["id"]]) > 1e-6:
                out.append(Finding("recompute_mismatch", s["span_id"], c["id"], "expected", c.get("expected"), truth[c["id"]]))
    return out


def artifact_ok(result: dict[str, Any], expected: dict[str, Any]) -> bool:
    art = result.get("artifact") or {}
    reqs = expected.get("requirements") or []
    try:
        return all(abs(safe_eval(art.get("expression", ""), {"qty": q, "unit_price": p}) - reference_total(reqs, q, p)) < 0.005
                   for q, p in [(2, 13.0), (15, 7.5), (40, 1.1), (5, 99.0)])
    except (UnsafeExpression, ZeroDivisionError):
        return False


SPEC = ScenarioSpec(
    name="code", roles=["supervisor", "architect", "coder", "tester", "reviewer"],
    tools={"make_tests": make_tests, "run_tests": run_tests, "static_check": static_check}, prompts=PROMPTS,
    mock={"code_spec": mock_spec, "code_write": mock_code}, run=run, lookup=lookup,
    allowed_edges={("supervisor", "architect"), ("architect", "coder"), ("architect", "supervisor"), ("coder", "tester"),
                   ("tester", "reviewer"), ("reviewer", "supervisor"), ("supervisor", "coder")},
    required_tools={"make_tests", "run_tests", "static_check"}, extraction_purposes={"code_spec"}, coverage=coverage,
    artifact_ok=artifact_ok, validate=validate, outcomes_ok={"delivered"},
)
