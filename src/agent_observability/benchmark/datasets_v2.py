"""Benchmark v2: five workflows, independent tasks, label isolation.

Files per split (``datasets/v2/<split>/``): samples.jsonl (inputs + fault-agnostic expectations,
opaque task ids), faults.jsonl (fault plans + mechanism ids; injector/scorer only), manifest.json.

Isolation rules
  * entities (companies, products, departments/vendors, destinations) are partitioned per split
  * request templates are disjoint per split
  * fault *mechanisms* (fault_type, target, operator) used by the evaluation split are disjoint from
    those used in dev/calibration (eval pools live in ``datasets_v2_eval.py``, written after the freeze)
  * one record per task; seeds are never counted as extra tasks
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from pathlib import Path
from typing import Any

from ..config import PROJECT_ROOT
from ..fault_injection.injector import fault_class
from ..scenarios import approval as ap
from ..scenarios import code as cd
from ..scenarios import data as da
from ..scenarios import rag
from ..tools import travel as tv

GENERATOR_VERSION = "datasets-v2.0"
WORKFLOWS = ["travel", "rag", "code", "data", "approval"]

# ------------------------------------------------------------------- pools (dev/cal)
POOLS: dict[str, dict[str, Any]] = {
    "dev2": {
        "travel_cities": ["Kyoto", "Osaka", "Paris", "Rome", "Barcelona", "Bangkok"], "travel_origins": ["Shanghai", "Tokyo"],
        "companies": (0, 30), "products": (0, 8), "departments": (0, 7), "vendors": (0, 8),
        "templates": {
            "travel": ["Plan a {days}-day trip from {origin} to {dest} for {travelers} travelers with a total budget of "
                       "{budget} USD. Interests: {interests}. Hotel at least {stars} stars."],
            "rag": ["When was {company} founded and where is it headquartered?",
                    "How many employees does {company} have and what is its revenue?",
                    "Who is the CEO of {company} and which sector is it in?"],
            "code": ["Write total_price(qty, unit_price): {reqs}."],
            "data": ["What was the total {metric} of {product} in the {region} region in {period}?",
                     "What were the average monthly {metric} of {product} across all regions in {period}?"],
            "approval": ["Please approve a {category} purchase of ${amount} from {vendor} for the {dept} team."],
        },
    },
    "cal2": {
        "travel_cities": ["Seoul", "Sydney"], "travel_origins": ["London"],
        "companies": (30, 45), "products": (8, 11), "departments": (7, 10), "vendors": (8, 11),
        "templates": {
            "travel": ["I want to visit {dest} for {days} days, departing {origin}. {travelers} people, budget of "
                       "${budget}. We like {interests}."],
            "rag": ["Tell me the founding year and head office city of {company}.",
                    "What is the headcount and turnover of {company}?"],
            "code": ["Implement a pricing function total_price(qty, unit_price) that must {reqs}."],
            "data": ["Report total {metric} for {product}, {region} region, {period}."],
            "approval": ["Request: buy {category} from {vendor} for ${amount}, charged to {dept}."],
        },
    },
}

# mechanism catalogue for dev/cal (eval uses a disjoint catalogue)
MECHANISMS_DEV: dict[str, list[dict[str, Any]]] = {
    "travel": [
        {"fault_type": "timeout", "target_agent": "researcher", "target": "search_hotels"},
        {"fault_type": "wrong_fact", "target_agent": "researcher", "target": "search_hotels",
         "params": {"operator": "scale_number", "field": "price_per_night"}},
        {"fault_type": "corrupt_message", "target_agent": "researcher", "target": "budget_request",
         "params": {"operator": "drop_list_item", "field": "hotels"}},
        {"fault_type": "model_error", "target_agent": "supervisor", "target": "llm:parse_request",
         "params": {"operator": "drop_field"}},
        {"fault_type": "model_error", "target_agent": "planner", "target": "llm:plan_summary",
         "params": {"operator": "text_number"}},
        {"fault_type": "duplicate_call", "target_agent": "budget", "target": "calc_budget"},
        {"fault_type": "tool_error", "target_agent": "reviewer", "target": "verify_fact"},
    ],
    "rag": [
        {"fault_type": "wrong_fact", "target_agent": "retriever", "target": "search_docs",
         "params": {"operator": "scale_number"}},
        {"fault_type": "model_error", "target_agent": "synthesizer", "target": "llm:rag_answer",
         "params": {"operator": "scale_number"}},
        {"fault_type": "model_error", "target_agent": "planner", "target": "llm:rag_plan",
         "params": {"operator": "drop_list_item", "field": "attributes"}},
        {"fault_type": "corrupt_message", "target_agent": "retriever", "target": "synthesize_request",
         "params": {"operator": "drop_list_item", "field": "docs"}},
        {"fault_type": "timeout", "target_agent": "retriever", "target": "search_docs"},
        {"fault_type": "tool_error", "target_agent": "verifier", "target": "kb_lookup"},
    ],
    "code": [
        {"fault_type": "model_error", "target_agent": "architect", "target": "llm:code_spec",
         "params": {"operator": "drop_list_item", "field": "requirements"}},
        {"fault_type": "model_error", "target_agent": "coder", "target": "llm:code_write",
         "params": {"operator": "text_number", "min_value": 0}},
        {"fault_type": "wrong_fact", "target_agent": "tester", "target": "make_tests",
         "params": {"operator": "scale_number", "field": "expected"}},
        {"fault_type": "duplicate_call", "target_agent": "tester", "target": "run_tests"},
        {"fault_type": "timeout", "target_agent": "tester", "target": "make_tests"},
    ],
    "data": [
        {"fault_type": "wrong_fact", "target_agent": "loader", "target": "load_rows",
         "params": {"operator": "scale_number", "field": "units"}},
        {"fault_type": "corrupt_message", "target_agent": "loader", "target": "dataset",
         "params": {"operator": "drop_list_item", "field": "rows"}},
        {"fault_type": "model_error", "target_agent": "planner", "target": "llm:data_plan",
         "params": {"operator": "drop_field", "field": "region"}},
        {"fault_type": "model_error", "target_agent": "reporter", "target": "llm:data_report",
         "params": {"operator": "text_number"}},
        {"fault_type": "timeout", "target_agent": "analyst", "target": "aggregate"},
        {"fault_type": "tool_error", "target_agent": "checker", "target": "recompute"},
    ],
    "approval": [
        {"fault_type": "wrong_fact", "target_agent": "budget", "target": "get_budget",
         "params": {"operator": "scale_number", "field": "remaining"}},
        {"fault_type": "model_error", "target_agent": "intake", "target": "llm:approval_parse",
         "params": {"operator": "drop_field", "field": "category"}},
        {"fault_type": "corrupt_message", "target_agent": "policy", "target": "budget_request",
         "params": {"operator": "scale_number", "field": "amount"}},
        {"fault_type": "model_error", "target_agent": "approver", "target": "llm:approval_note",
         "params": {"operator": "text_number"}},
        {"fault_type": "duplicate_call", "target_agent": "notifier", "target": "send_notification"},
        {"fault_type": "timeout", "target_agent": "policy", "target": "check_policy"},
    ],
}
SPLIT_SEEDS = {"dev2": 1101, "cal2": 2202}
SPLIT_SIZES = {"dev2": 30, "cal2": 10}  # tasks per workflow
STRATA = [("clean", 0.30), ("single", 0.58), ("multi", 0.12)]
REQ_PHRASES = {
    "bulk": ["a {percent:g}% bulk discount for orders of {min_qty} units or more"],
    "discount": ["a {percent:g}% discount"],
    "shipping": ["a shipping fee of ${fee:g} if the subtotal is below ${threshold:g}"],
    "tax": ["{percent:g}% sales tax"],
}


def mechanism_id(m: dict[str, Any]) -> str:
    return f"{m['fault_type']}|{m['target_agent']}|{m['target']}|{(m.get('params') or {}).get('operator', '-')}"


def opaque(*parts: Any) -> str:
    return "t-" + hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:12]


# ---------------------------------------------------------------------- builders
def _travel(rng, pool, tmpl, kind):
    origin, dest = rng.choice(pool["travel_origins"]), rng.choice(pool["travel_cities"])
    days, travelers, stars = rng.randint(2, 5), rng.randint(1, 4), rng.choice([0, 3, 4])
    interests = rng.choice([["food", "culture"], ["nature"], ["history", "art"], ["shopping"]])
    flights = tv.search_flights(origin, dest)["flights"]
    hotels = tv.search_hotels(dest, min_stars=stars)["hotels"]
    atts = tv.search_attractions(dest, interests)["attractions"][: 2 * days]
    full = tv.calc_budget(flights[0]["price"], travelers, hotels[0]["price_per_night"], max(days - 1, 1),
                          math.ceil(travelers / 2), [a["price"] for a in atts], 35.0)["total"]
    budget = int(math.ceil(full * rng.uniform(1.3, 1.6) / 50) * 50)
    outcome = "plan"
    if kind == "conflict":
        budget, outcome = int(full * 0.4), "budget_conflict"
    req = tmpl.format(days=days, origin=origin, dest=dest, travelers=travelers, budget=budget,
                      interests=" and ".join(interests), stars=stars)
    if kind == "missing":
        req = req.replace(f" from {origin}", "").replace(f", departing {origin}", "")
        outcome = "clarification"
    return req, {"outcome": outcome, "constraints": {"origin": None if kind == "missing" else origin, "destination": dest,
                                                     "days": days, "travelers": travelers, "budget": float(budget),
                                                     "interests": interests,
                                                     "min_stars": stars if "{stars}" in tmpl else 0}}


def _rag(rng, pool, tmpl, kind):
    ids = rag.company_ids()[pool["companies"][0]:pool["companies"][1]]
    c = rag.kb()["companies"][rng.choice(ids)]
    if kind == "missing":
        return tmpl.format(company="the company"), {"outcome": "clarification"}
    if kind == "unknown":
        return tmpl.format(company="Zorblax Group"), {"outcome": "not_found"}
    req = tmpl.format(company=c["name"])
    attrs = rag.parse_question(req)["attributes"]
    return req, {"outcome": "answered", "answer": {"id": c["id"], **{a: c[a] for a in attrs}}}


def _code(rng, pool, tmpl, kind):
    types = rng.sample(cd.REQ_ORDER, rng.randint(2, 4))
    reqs = []
    for t in cd.REQ_ORDER:
        if t not in types:
            continue
        if t == "bulk":
            reqs.append({"type": t, "percent": float(rng.choice([3, 5, 8, 12])), "min_qty": rng.choice([10, 20, 25])})
        elif t == "discount":
            reqs.append({"type": t, "percent": float(rng.choice([5, 10, 15, 20]))})
        elif t == "shipping":
            reqs.append({"type": t, "fee": float(rng.choice([4, 5, 7, 9])), "threshold": float(rng.choice([40, 50, 75]))})
        else:
            reqs.append({"type": t, "percent": float(rng.choice([7, 8, 10, 19, 20]))})
    if kind == "missing":
        return tmpl.format(reqs="make it nice and fast"), {"outcome": "clarification"}
    text = ", then ".join(rng.choice(REQ_PHRASES[r["type"]]).format(**r) for r in reqs)
    phrase = "apply " + text
    return tmpl.format(reqs=phrase), {"outcome": "delivered", "requirements": reqs}


def _data(rng, pool, tmpl, kind):
    prods = da.PRODUCTS[pool["products"][0]:pool["products"][1]]
    product = rng.choice(prods) if kind != "unknown" else "Zeta Phone"
    metric = rng.choice(["revenue", "units"])
    period = rng.choice(["Q1", "Q2", "Q3", "Q4", "H1", "H2", "March", "October"])
    region = rng.choice(da.REGIONS)
    req = tmpl.format(metric=metric, product=product, region=region, period=period)
    if kind == "missing":
        req = req.replace(f" of {product}", " of our best product").replace(f" for {product}", " for our product")
        return req, {"outcome": "clarification"}
    if kind == "unknown":
        return req, {"outcome": "no_data"}
    q = da.parse_question(req)
    rows = da.load_rows(product, q["region"], da.months_of(q["period"]))["rows"]
    return req, {"outcome": "reported", "value": da._agg(rows, q["metric"], q["agg"])}


def _approval(rng, pool, tmpl, kind):
    depts = sorted(ap.org()["departments"].values(), key=lambda x: x["id"])[pool["departments"][0]:pool["departments"][1]]
    vendors = sorted(ap.org()["vendors"].values(), key=lambda x: x["id"])
    vendors = vendors[pool["vendors"][0] * 4:pool["vendors"][1] * 4]
    d, v = rng.choice(depts), rng.choice(vendors)
    cat = rng.choice(sorted(ap.CATEGORIES))
    amount = rng.choice([120, 450, 900, 1750, 2400, 3600, 5200, 7400, 11000, 14500])
    req = tmpl.format(category=cat, amount=f"{amount:,}", vendor=v["vendor"], dept=d["department"])
    if kind == "missing":
        req = req.replace(f" from {v['vendor']}", "").replace(f" from {v['vendor']}", "").replace(f"from {v['vendor']} ", "")
        return req, {"outcome": "clarification"}
    pol = ap.check_policy(cat, float(amount), v["vendor"])
    decision = "approved" if pol["allowed"] and amount <= d["remaining"] else "rejected"
    return req, {"outcome": decision, "decision": decision}


BUILDERS = {"travel": _travel, "rag": _rag, "code": _code, "data": _data, "approval": _approval}
CLEAN_KINDS = {"travel": ["normal", "normal", "conflict", "missing"], "rag": ["normal", "normal", "missing", "unknown"],
               "code": ["normal", "normal", "normal", "missing"], "data": ["normal", "normal", "missing", "unknown"],
               "approval": ["normal", "normal", "normal", "missing"]}


def generate(split: str, pools: dict[str, Any], mechanisms: dict[str, list[dict[str, Any]]], seed: int,
             per_workflow: int) -> tuple[list[dict], list[dict]]:
    rng = random.Random(seed)
    samples, faults = [], []
    for wf in WORKFLOWS:
        templates = pools["templates"][wf]
        for i in range(per_workflow):
            r = rng.random()
            stratum = "clean" if r < STRATA[0][1] else ("single" if r < STRATA[0][1] + STRATA[1][1] else "multi")
            kind = rng.choice(CLEAN_KINDS[wf]) if stratum == "clean" else "normal"
            ti = rng.randrange(len(templates))
            req, expected = BUILDERS[wf](rng, pools, templates[ti], kind)
            sid = f"{split}-{wf}-{i + 1:03d}"
            task_id = opaque(GENERATOR_VERSION, split, sid)
            specs = []
            if stratum != "clean":
                k = 1 if stratum == "single" else 2
                for j, m in enumerate(rng.sample(mechanisms[wf], k)):
                    specs.append({**m, "params": dict(m.get("params") or {}), "fault_id": f"{task_id}-f{j + 1}",
                                  "mechanism": mechanism_id(m),
                                  "fault_class": fault_class(m["fault_type"], (m.get("params") or {}).get("operator"))})
            samples.append({"sample_id": sid, "task_id": task_id, "split": split, "workflow": wf,
                            "template_id": f"{split}-{wf}-t{ti}", "request": req, "expected": expected})
            faults.append({"sample_id": sid, "task_id": task_id, "stratum": stratum, "clean_kind": kind,
                           "faults": [{k2: v for k2, v in s.items() if k2 not in ("mechanism", "fault_class")} for s in specs],
                           "mechanisms": [s["mechanism"] for s in specs], "fault_classes": [s["fault_class"] for s in specs]})
    return samples, faults


def split_dir(split: str) -> Path:
    return PROJECT_ROOT / "datasets" / "v2" / split


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def write(split: str, samples: list[dict], faults: list[dict], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    d = split_dir(split)
    d.mkdir(parents=True, exist_ok=True)
    sp, fp = d / "samples.jsonl", d / "faults.jsonl"
    sp.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in samples), encoding="utf-8", newline="\n")
    fp.write_text("".join(json.dumps(f, ensure_ascii=False) + "\n" for f in faults), encoding="utf-8", newline="\n")
    m = {"split": split, "generator_version": GENERATOR_VERSION, "n_tasks": len(samples), "samples_sha256": _sha(sp),
         "faults_sha256": _sha(fp),
         "per_workflow": {w: sum(1 for s in samples if s["workflow"] == w) for w in WORKFLOWS},
         "strata": {k: sum(1 for f in faults if f["stratum"] == k) for k, _ in STRATA},
         "mechanisms": sorted({m for f in faults for m in f["mechanisms"]}),
         "note": "Synthetic tasks. One record per task; seeds are not independent tasks.", **(extra or {})}
    (d / "manifest.json").write_text(json.dumps(m, indent=2), encoding="utf-8", newline="\n")
    return m


def load(split: str) -> tuple[list[dict], dict[str, dict]]:
    d = split_dir(split)
    samples = [json.loads(x) for x in (d / "samples.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    faults = {f["sample_id"]: f for f in (json.loads(x) for x in (d / "faults.jsonl").read_text(encoding="utf-8").splitlines() if x.strip())}
    return samples, faults


def version(split: str) -> str:
    m = json.loads((split_dir(split) / "manifest.json").read_text(encoding="utf-8"))
    return f"v2/{split}@{m['samples_sha256'][:12]}+{m['faults_sha256'][:12]}"


def main() -> None:
    for split in ("dev2", "cal2"):
        s, f = generate(split, POOLS[split], MECHANISMS_DEV, SPLIT_SEEDS[split], SPLIT_SIZES[split])
        m = write(split, s, f)
        print(split, m["n_tasks"], m["strata"], m["samples_sha256"][:12])


if __name__ == "__main__":
    main()
