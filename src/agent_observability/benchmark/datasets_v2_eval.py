"""Evaluation split eval2 -- written AFTER the v1.1 freeze (tag v1.1-freeze).

New request templates, entity partitions not used by dev2/cal2, and fault mechanisms that do not
occur in dev2/cal2. 100 independent tasks per workflow (500 total). Generate once:
    python -m agent_observability.benchmark.datasets_v2_eval
"""

from __future__ import annotations

from . import datasets_v2 as dv

SEED = 9303
PER_WORKFLOW = 100
POOL = {
    "travel_cities": ["Lisbon", "Prague", "Istanbul", "Hanoi", "Vienna", "Chiang Mai", "Kuala Lumpur", "Cape Town"],
    "travel_origins": ["Beijing", "Singapore", "New York"],
    "companies": (45, 90), "products": (11, 18), "departments": (10, 16), "vendors": (11, 20),
    "templates": {
        "travel": ["Organise a {days}-day holiday from {origin} to {dest} for {travelers} travelers, total budget "
                   "{budget} USD, interests: {interests}, hotels of at least {stars} stars.",
                   "Need {days} days in {dest} departing {origin}; {travelers} travelers; budget of {budget} USD; "
                   "we enjoy {interests}."],
        "rag": ["Which year was {company} founded, and what is the size of its workforce?",
                "Where does {company} have its head office, and who is the chief executive?",
                "What turnover did {company} report, and in which industry does it operate?"],
        "code": ["Please code total_price(qty, unit_price) so that it will {reqs}.",
                 "Build a function total_price(qty, unit_price); requirements: {reqs}."],
        "data": ["Give me the average monthly {metric} for {product} in the {region} region during {period}.",
                 "Sum up the {metric} of {product} for the {region} region over {period}."],
        "approval": ["The {dept} team asks to buy {category} from {vendor} costing ${amount}; approve or reject.",
                     "Approval needed: {category} order of ${amount} with {vendor}, budget owner {dept}."],
    },
}

MECHANISMS_EVAL = {
    "travel": [
        {"fault_type": "wrong_fact", "target_agent": "researcher", "target": "search_flights",
         "params": {"operator": "offset_number", "field": "price"}},
        {"fault_type": "corrupt_message", "target_agent": "planner", "target": "review_request",
         "params": {"operator": "swap_string", "field": "name"}},
        {"fault_type": "model_error", "target_agent": "supervisor", "target": "llm:parse_request",
         "params": {"operator": "null_field"}},
        {"fault_type": "timeout", "target_agent": "reviewer", "target": "check_constraints"},
        {"fault_type": "tool_error", "target_agent": "budget", "target": "calc_budget"},
        {"fault_type": "duplicate_call", "target_agent": "researcher", "target": "search_flights"},
        {"fault_type": "invalid_args", "target_agent": "researcher", "target": "search_hotels"},
    ],
    "rag": [
        {"fault_type": "wrong_fact", "target_agent": "retriever", "target": "search_docs",
         "params": {"operator": "swap_string"}},
        {"fault_type": "model_error", "target_agent": "synthesizer", "target": "llm:rag_answer",
         "params": {"operator": "swap_string"}},
        {"fault_type": "model_error", "target_agent": "synthesizer", "target": "llm:rag_answer",
         "params": {"operator": "drop_field"}},
        {"fault_type": "corrupt_message", "target_agent": "planner", "target": "retrieve_request",
         "params": {"operator": "drop_list_item", "field": "attributes"}},
        {"fault_type": "timeout", "target_agent": "verifier", "target": "kb_lookup"},
        {"fault_type": "duplicate_call", "target_agent": "retriever", "target": "search_docs"},
    ],
    "code": [
        {"fault_type": "model_error", "target_agent": "architect", "target": "llm:code_spec",
         "params": {"operator": "scale_number"}},
        {"fault_type": "corrupt_message", "target_agent": "architect", "target": "spec",
         "params": {"operator": "offset_number"}},
        {"fault_type": "corrupt_message", "target_agent": "tester", "target": "test_report",
         "params": {"operator": "drop_field", "field": "failed"}},
        {"fault_type": "tool_error", "target_agent": "tester", "target": "run_tests"},
        {"fault_type": "duplicate_call", "target_agent": "reviewer", "target": "static_check"},
        {"fault_type": "timeout", "target_agent": "reviewer", "target": "static_check"},
    ],
    "data": [
        {"fault_type": "wrong_fact", "target_agent": "loader", "target": "load_rows",
         "params": {"operator": "offset_number", "field": "revenue"}},
        {"fault_type": "model_error", "target_agent": "planner", "target": "llm:data_plan",
         "params": {"operator": "swap_string", "field": "metric"}},
        {"fault_type": "corrupt_message", "target_agent": "analyst", "target": "result",
         "params": {"operator": "scale_number", "field": "value"}},
        {"fault_type": "tool_error", "target_agent": "loader", "target": "load_rows"},
        {"fault_type": "duplicate_call", "target_agent": "analyst", "target": "aggregate"},
        {"fault_type": "timeout", "target_agent": "checker", "target": "recompute"},
    ],
    "approval": [
        {"fault_type": "wrong_fact", "target_agent": "policy", "target": "check_policy",
         "params": {"operator": "scale_number", "field": "limit"}},
        {"fault_type": "model_error", "target_agent": "intake", "target": "llm:approval_parse",
         "params": {"operator": "scale_number", "field": "amount"}},
        {"fault_type": "corrupt_message", "target_agent": "budget", "target": "decision_request",
         "params": {"operator": "drop_field", "field": "budget"}},
        {"fault_type": "tool_error", "target_agent": "policy", "target": "check_policy"},
        {"fault_type": "timeout", "target_agent": "budget", "target": "get_budget"},
        {"fault_type": "duplicate_call", "target_agent": "policy", "target": "check_policy"},
    ],
}


def main() -> None:
    dev_mech = {dv.mechanism_id(m) for ms in dv.MECHANISMS_DEV.values() for m in ms}
    ev_mech = {dv.mechanism_id(m) for ms in MECHANISMS_EVAL.values() for m in ms}
    assert not (dev_mech & ev_mech), dev_mech & ev_mech
    s, f = dv.generate("eval2", POOL, MECHANISMS_EVAL, SEED, PER_WORKFLOW)
    m = dv.write("eval2", s, f, {"generated_after_freeze_tag": "v1.1-freeze"})
    print(m["n_tasks"], m["strata"], m["samples_sha256"][:12])


if __name__ == "__main__":
    main()
