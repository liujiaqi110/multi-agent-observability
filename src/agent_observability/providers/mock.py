"""Deterministic, offline MOCK provider.

This is explicitly a mock: it does not run a language model. It reads the
``INPUT_JSON:`` block that every prompt carries and produces outputs with simple
deterministic rules so the whole platform can run offline and reproducibly.
Token usage and cost are reported as ``None`` because nothing was actually consumed.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .base import ModelResponse

MOCK_MODEL = "mock-deterministic-v1"
CATEGORIES = ["culture", "food", "nature", "history", "art", "shopping", "nightlife", "family"]
_WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_CITY = r"([A-Z][A-Za-z]+(?: [A-Z][A-Za-z]+)?)"


def extract_input(user: str) -> Any:
    marker = "INPUT_JSON:"
    idx = user.rfind(marker)
    if idx < 0:
        return None
    try:
        return json.loads(user[idx + len(marker):].strip())
    except ValueError:
        return None


def _num(token: str) -> int | None:
    token = token.lower().replace(",", "")
    if token.isdigit():
        return int(token)
    return _WORD_NUM.get(token)


def parse_request(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {k: None for k in ("origin", "destination", "days", "travelers", "budget", "min_stars")}
    out["interests"] = []
    t = " ".join(text.split())
    m = re.search(r"(\d+|\w+)[- ](?:day|days|night|nights)\b", t, re.I)
    if m:
        out["days"] = _num(m.group(1))
    m = re.search(r"(\d+|\w+) (?:travel+ers|people|adults|persons|friends|of us)\b", t, re.I)
    if m:
        out["travelers"] = _num(m.group(1))
    elif re.search(r"\b(solo|alone|just me|by myself)\b", t, re.I):
        out["travelers"] = 1
    m = re.search(r"(?:budget(?: of| is|:)?|no more than|at most|under|max(?:imum)?(?: of)?|cap(?:ped)? at)\s*(?:USD\s*)?\$?\s*([\d][\d,]*)", t, re.I)
    if m:
        out["budget"] = int(m.group(1).replace(",", ""))
    m = re.search(r"(?:from|out of|departing|leaving)\s+" + _CITY, t)
    if m:
        out["origin"] = m.group(1)
    m = re.search(r"(?:\bto|days? in|nights? in|visit(?:ing)?|trip in)\s+" + _CITY, t)
    if m:
        out["destination"] = m.group(1)
    m = re.search(r"(\d)[- ]?star", t, re.I)
    if m:
        out["min_stars"] = int(m.group(1))
    low = t.lower()
    out["interests"] = [c for c in CATEGORIES if re.search(r"\b" + c + r"\b", low)]
    return out


def plan_summary(data: dict[str, Any]) -> str:
    days = data.get("days") or []
    budget = data.get("budget") or {}
    hotel = data.get("hotel") or {}
    lines = [
        f"{len(days)}-day trip to {data.get('destination')} staying at {hotel.get('name')} ({hotel.get('stars')}*).",
        f"Estimated total: {budget.get('total')} USD.",
    ]
    for d in days:
        names = ", ".join(a.get("name", "?") for a in d.get("activities", [])) or "free time"
        lines.append(f"Day {d.get('day')}: {names}.")
    return "\n".join(lines)


def review_note(data: dict[str, Any]) -> dict[str, Any]:
    problems = (data.get("violations") or []) + (data.get("mismatches") or [])
    if problems:
        return {"note": "Plan rejected: " + "; ".join(p.get("code", "issue") for p in problems)}
    return {"note": "Plan satisfies all checked constraints."}


def judge(data: dict[str, Any]) -> dict[str, Any]:
    """Mock rubric judge for plan-summary quality (deterministic heuristic, NOT an LLM)."""
    summary = (data.get("summary") or "").lower()
    c = data.get("constraints") or {}
    checks = {
        "mentions_destination": bool(c.get("destination")) and str(c.get("destination")).lower() in summary,
        "mentions_each_day": all(f"day {i}" in summary for i in range(1, int(c.get("days") or 0) + 1)) and bool(c.get("days")),
        "mentions_total_cost": "total" in summary,
    }
    score = sum(checks.values()) / len(checks)
    return {"verdict": "pass" if score >= 2 / 3 else "fail", "score": round(score, 3), "rationale": checks}


class MockProvider:
    name = "mock"
    model = MOCK_MODEL
    is_mock = True

    async def complete(self, *, purpose, system, user, json_mode=False, temperature=0.0, seed=None) -> ModelResponse:
        data = extract_input(user)
        if purpose == "parse_request":
            text = json.dumps(parse_request((data or {}).get("request", "")))
        elif purpose == "plan_summary":
            text = plan_summary(data or {})
        elif purpose == "review_note":
            text = json.dumps(review_note(data or {}))
        elif purpose.startswith("judge"):
            text = json.dumps(judge(data or {}))
        else:
            from ..scenarios import registry  # lazy: scenarios import runtime which imports providers

            handler = next((s.mock[purpose] for s in registry().values() if purpose in s.mock), None)
            text = handler(data) if handler else json.dumps({"echo": data})
        return ModelResponse(text=text, model=MOCK_MODEL, input_tokens=None, output_tokens=None, cost=None,
                             raw={"mock": True})
