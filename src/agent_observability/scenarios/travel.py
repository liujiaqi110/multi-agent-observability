"""Adapter exposing the original travel workflow through the scenario interface."""

from __future__ import annotations

import re
from typing import Any

from ..providers.mock import parse_request
from ..runtime.contracts import FinalResult, TaskInput
from ..tools import travel as t
from .base import ScenarioRun, ScenarioSpec, find_numbers


def lookup(item_id: str) -> dict[str, Any] | None:
    for kind in ("hotel", "flight", "attraction"):
        rec = t.verify_fact(kind, item_id).get("record")
        if rec:
            return rec
    return None


def coverage(request: str, parsed: dict[str, Any]) -> list[str]:
    ref = parse_request(request)
    nums = find_numbers(parsed)
    missing = []
    for k in ("days", "travelers", "budget", "min_stars"):
        if ref.get(k) is not None and not any(abs(n - float(ref[k])) < 1e-6 for n in nums):
            missing.append(k)
    for k in ("origin", "destination"):
        if ref.get(k) and str(parsed.get(k) or "").lower() != str(ref[k]).lower():
            missing.append(k)
    for i in ref.get("interests") or []:
        if not re.search(rf"\b{i}\b", str(parsed.get("interests") or "").lower()):
            missing.append(f"interest:{i}")
    return missing


async def run(sr: ScenarioRun, task: TaskInput) -> FinalResult:
    return await sr.run(task)


def artifact_ok(result: dict[str, Any], expected: dict[str, Any]) -> bool:
    return True  # travel uses its dedicated outcome metrics (constraint / factual / completeness)


SPEC = ScenarioSpec(
    name="travel", roles=["supervisor", "researcher", "budget", "planner", "reviewer"], tools={}, prompts={}, mock={},
    run=run, lookup=lookup,
    allowed_edges={("supervisor", "researcher"), ("researcher", "budget"), ("budget", "planner"), ("planner", "reviewer"),
                   ("reviewer", "supervisor"), ("supervisor", "budget"), ("researcher", "supervisor"),
                   ("budget", "supervisor")},
    required_tools={"search_flights", "search_hotels", "search_attractions"}, extraction_purposes={"parse_request"},
    coverage=coverage, artifact_ok=artifact_ok, outcomes_ok={"plan"},
)
