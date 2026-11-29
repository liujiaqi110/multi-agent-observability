"""Traced model calls (with recorded-output replay support) and role prompts."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from ..providers.base import ModelProvider
from ..telemetry.core import SpanHandle, Telemetry
from ..tools.executor import Recording, raise_recorded
from ..utils import to_jsonable

PROMPTS: dict[str, dict[str, str]] = {
    "parse_request": {
        "version": "parse-v1",
        "system": (
            "You extract travel constraints from a user request. Reply with ONLY a JSON object with keys: "
            "origin (string or null), destination (string or null), days (integer or null), travelers (integer or null), "
            "budget (number in USD or null), interests (list of lowercase strings chosen from: culture, food, nature, "
            "history, art, shopping, nightlife, family), min_stars (integer 0-5 or null). Use null when the request "
            "does not state a value. Never invent values."
        ),
        "instruction": "Extract the constraints from this request.",
    },
    "plan_summary": {
        "version": "summary-v1",
        "system": (
            "You write a concise travel itinerary summary in plain English. Mention the destination, the hotel, "
            "the estimated total cost in USD, and one line per day starting with 'Day N:'. Use only the provided data."
        ),
        "instruction": "Summarise this itinerary.",
    },
    "review_note": {
        "version": "review-v1",
        "system": (
            "You are a travel plan reviewer. Given deterministic check results, reply with ONLY a JSON object "
            '{"note": "<one or two sentences explaining the decision>"}. Do not change the decision.'
        ),
        "instruction": "Write the review note for these check results.",
    },
}


def build_user(purpose: str, payload: Any, prompts: dict[str, dict[str, str]] | None = None) -> str:
    return f"{(prompts or PROMPTS)[purpose]['instruction']}\n\nINPUT_JSON:\n{json.dumps(to_jsonable(payload), ensure_ascii=False)}"


def parse_json(text: str) -> tuple[dict[str, Any] | None, str]:
    """Parse a JSON object from model text. Returns (obj, parse_status)."""
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):] if "{" in t else t
    try:
        obj = json.loads(t)
        return (obj, "ok") if isinstance(obj, dict) else (None, "not_an_object")
    except ValueError:
        start, end = t.find("{"), t.rfind("}")
        if start >= 0 and end > start:
            try:
                obj = json.loads(t[start:end + 1])
                return (obj, "ok_extracted") if isinstance(obj, dict) else (None, "not_an_object")
            except ValueError:
                pass
    return None, "invalid_json"


class LLMClient:
    def __init__(self, tel: Telemetry, provider: ModelProvider, *, recording: Recording | None = None,
                 temperature: float = 0.0, seed: int | None = 7, interceptor: Any = None,
                 prompts: dict[str, dict[str, str]] | None = None):
        self.interceptor = interceptor
        self.prompts = {**PROMPTS, **(prompts or {})}
        self.tel = tel
        self.provider = provider
        self.recording = recording
        self.temperature = temperature
        self.seed = seed
        self._counters: dict[tuple[str, str, str], int] = defaultdict(int)

    async def call(self, agent: SpanHandle, purpose: str, payload: Any, *, json_mode: bool,
                   depends_on: list[str] | None = None) -> tuple[str, str]:
        key = (agent.trace_id, agent.agent_id, purpose)
        self._counters[key] += 1
        call_key = f"{agent.agent_id}/llm:{purpose}#{self._counters[key]}"
        prompt = self.prompts[purpose]
        user = build_user(purpose, payload, self.prompts)
        await self.tel.admit()  # ADR-003 producer-side backpressure (see TravelWorkflow.call_tool)
        with self.tel.span(
            f"llm:{purpose}",
            agent_id=agent.agent_id,
            operation=f"llm:{purpose}",
            kind="llm",
            input={"system": prompt["system"], "user": user},
            call_key=call_key,
            depends_on=depends_on or [],
            attributes={"prompt_version": prompt["version"], "provider": self.provider.name,
                        "temperature": self.temperature, "mock": self.provider.is_mock},
        ) as sp:
            rc = self.recording.decide(call_key, {"system": prompt["system"], "user": user})                 if self.recording is not None else None
            if rc is not None:
                if rc.status == "error":
                    raise_recorded(rc)
                text = (rc.output or {}).get("text", "")
                sp.set_attr("replayed_from_span", rc.span_id)
            else:
                resp = await self.provider.complete(
                    purpose=purpose, system=prompt["system"], user=user, json_mode=json_mode,
                    temperature=self.temperature, seed=self.seed,
                )
                text = resp.text
                sp.set_usage(resp.model, resp.input_tokens, resp.output_tokens, resp.cost)
                if self.interceptor is not None and hasattr(self.interceptor, "after_llm"):
                    text = self.interceptor.after_llm(agent.agent_id, purpose, call_key, sp.span_id, text)
                if self.recording is not None:
                    sp.set_attr("reexecuted", True)
                    self.recording.note_live(call_key, {"text": text})
            sp.set_output({"text": text})
            return text, sp.span_id
