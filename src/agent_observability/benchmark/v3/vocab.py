"""Benchmark v3 vocabulary: every valid injected-fault mechanism per domain, split into a dev half and
an eval half by a pre-declared hash rule (stratified per (domain, fault category)), plus the environment
condition vocabulary (shared: environment conditions are part of the world, not of a split).

Rule (fixed before any task was written): within each (domain, category) list sorted by
sha256("v3|" + mechanism_id), positions 0, 2, 4, ... go to dev3 and 1, 3, 5, ... to eval3.
"""

from __future__ import annotations

import hashlib
from typing import Any

# (agent, tool) / (agent, message type) / (agent, llm purpose) per domain -- the system interface
TOOLS = {
    "data": [("loader", "load_rows"), ("analyst", "aggregate"), ("checker", "recompute")],
    "approval": [("policy", "check_policy"), ("budget", "get_budget"), ("notifier", "send_notification")],
    "rag": [("retriever", "search_docs"), ("verifier", "kb_lookup")],
}
MESSAGES = {
    "data": [("planner", "load_request"), ("loader", "dataset"), ("analyst", "result"), ("reporter", "report")],
    "approval": [("intake", "policy_request"), ("policy", "budget_request"), ("budget", "decision_request"),
                 ("approver", "notify_request")],
    "rag": [("planner", "retrieve_request"), ("retriever", "synthesize_request"), ("synthesizer", "answer")],
}
LLMS = {  # (agent, purpose, is_extraction)
    "data": [("planner", "data_plan", True), ("reporter", "data_report", False)],
    "approval": [("intake", "approval_parse", True), ("approver", "approval_note", False)],
    "rag": [("planner", "rag_plan", True), ("synthesizer", "rag_answer", False)],
}
DATA_FIELDS = {  # numeric / string fields an operator may target (None = any eligible leaf)
    ("data", "load_rows"): ["units", "revenue"], ("data", "aggregate"): ["value"], ("data", "recompute"): ["value"],
    ("approval", "check_policy"): ["limit", None], ("approval", "get_budget"): ["remaining"],
    ("rag", "search_docs"): ["employees", "revenue", "founded", None], ("rag", "kb_lookup"): ["value"],
}
SIDE_EFFECT = {"send_notification"}


def mechanism_id(m: dict[str, Any]) -> str:
    p = m.get("params") or {}
    return f"{m['fault_type']}|{m['target_agent']}|{m['target']}|{p.get('operator', '-')}|{p.get('field') or '*'}"


def _all() -> dict[str, dict[str, list[dict[str, Any]]]]:
    out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for dom in TOOLS:
        cats: dict[str, list[dict[str, Any]]] = {k: [] for k in
                                                 ("wrong_tool_data", "tool_error", "message", "reasoning", "omission")}
        for agent, tool in TOOLS[dom]:
            if tool not in SIDE_EFFECT:
                for f in DATA_FIELDS.get((dom, tool), [None]):
                    for op in ("scale_number", "offset_number") + (("swap_string",) if f is None else ()):
                        cats["wrong_tool_data"].append({"fault_type": "wrong_fact", "target_agent": agent, "target": tool,
                                                        "params": {"operator": op, **({"field": f} if f else {})}})
            for ft in ("tool_error", "timeout") + (("duplicate_call",) if tool != "recompute" else ()):
                cats["tool_error"].append({"fault_type": ft, "target_agent": agent, "target": tool})
        for agent, mt in MESSAGES[dom]:
            for op in ("scale_number", "offset_number", "swap_string", "drop_field", "drop_list_item"):
                cats["message"].append({"fault_type": "corrupt_message", "target_agent": agent, "target": mt,
                                        "params": {"operator": op}})
        for agent, purpose, extraction in LLMS[dom]:
            ops = ("drop_field", "null_field", "swap_string", "drop_list_item") if extraction else \
                ("text_number",) if dom != "rag" else ("scale_number", "swap_string", "drop_field")
            for op in ops:
                m = {"fault_type": "model_error", "target_agent": agent, "target": f"llm:{purpose}",
                     "params": {"operator": op}}
                cats["omission" if extraction and op in ("drop_field", "null_field", "drop_list_item") else
                     "reasoning"].append(m)
        out[dom] = cats
    return out


def split_mechanisms(split: str) -> dict[str, dict[str, list[dict[str, Any]]]]:
    want = 0 if split.startswith("dev") else 1
    out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for dom, cats in _all().items():
        out[dom] = {}
        for cat, ms in cats.items():
            ms = sorted(ms, key=lambda m: hashlib.sha256(("v3|" + mechanism_id(m)).encode()).hexdigest())
            out[dom][cat] = [m for i, m in enumerate(ms) if i % 2 == want]
    return out


ENV_TRANSIENT = ("timeout", "rate_limit", "db_reset", "upstream_503")
ENV_TARGETS = {dom: [t for t in tools if t[1] not in SIDE_EFFECT] for dom, tools in TOOLS.items()}
