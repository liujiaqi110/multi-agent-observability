"""Pluggable LLM-as-judge evaluator for semantic metrics that rules cannot capture.

Stores judge model, prompt, rubric, temperature, raw output and parse status.
A parse failure yields verdict ``inconclusive`` (never ``pass``).
"""

from __future__ import annotations

import json
from typing import Any

from ..providers.base import ModelProvider
from ..runtime.llm import parse_json
from .engine import MetricResult, TraceBundle

JUDGE_VERSION = "judge-v1"
RUBRIC = (
    "Score the itinerary SUMMARY for a traveller. pass if ALL hold: (1) it names the requested destination; "
    "(2) it gives one line for every planned day, labelled 'Day N'; (3) it states an estimated total cost; "
    "(4) it contains no information contradicting the structured plan. Otherwise fail. "
    "score = fraction of the 4 criteria satisfied."
)
SYSTEM = (
    "You are a strict evaluator. Apply the rubric exactly. Reply with ONLY a JSON object: "
    '{"verdict": "pass" | "fail", "score": <number 0..1>, "rationale": "<short>"}. ' + RUBRIC
)


class PlanQualityJudge:
    metric = "plan_quality_judge"

    def __init__(self, provider: ModelProvider, temperature: float = 0.0, seed: int | None = 7):
        self.provider = provider
        self.temperature = temperature
        self.seed = seed

    def build_input(self, b: TraceBundle, expected: dict[str, Any] | None, summary_override: str | None = None) -> dict:
        plan = (b.result or {}).get("plan") or {}
        constraints = (expected or {}).get("constraints") or (b.result or {}).get("constraints") or {}
        return {
            "constraints": {k: constraints.get(k) for k in ("destination", "days", "budget")},
            "structured_plan": {"destination": plan.get("destination"), "days": len(plan.get("days") or []),
                                "total": (plan.get("budget") or {}).get("total"),
                                "hotel": (plan.get("hotel") or {}).get("name")},
            "summary": summary_override if summary_override is not None else plan.get("summary", ""),
        }

    async def judge_payload(self, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None, str, dict[str, Any]]:
        user = "Evaluate this.\n\nINPUT_JSON:\n" + json.dumps(payload, ensure_ascii=False)
        resp = await self.provider.complete(purpose="judge_plan_quality", system=SYSTEM, user=user, json_mode=True,
                                            temperature=self.temperature, seed=self.seed)
        obj, status = parse_json(resp.text)
        if obj is not None:
            if obj.get("verdict") not in ("pass", "fail"):
                obj, status = None, "invalid_verdict"
            else:
                try:
                    obj["score"] = max(0.0, min(1.0, float(obj.get("score"))))
                    if (obj["verdict"] == "pass" and obj["score"] < 0.5) or (obj["verdict"] == "fail" and obj["score"] > 0.75):
                        obj, status = None, "verdict_score_inconsistent"  # IR-020
                except (TypeError, ValueError):
                    obj, status = None, "invalid_score"
        meta = {"model": resp.model, "provider": self.provider.name, "mock": self.provider.is_mock,
                "prompt_version": JUDGE_VERSION, "system_prompt": SYSTEM, "rubric": RUBRIC,
                "temperature": self.temperature, "seed": self.seed, "raw_output": resp.text[:4000],
                "parse_status": status, "input_tokens": resp.input_tokens, "output_tokens": resp.output_tokens}
        return resp.text, obj, status, meta

    async def evaluate(self, b: TraceBundle, expected: dict[str, Any] | None) -> MetricResult:
        if b.trace.get("outcome") != "plan":
            return MetricResult(self.metric, False, None, "not_applicable", {"reason": "no plan delivered"},
                                evaluator=f"judge:{self.provider.name}", evaluator_version=JUDGE_VERSION)
        payload = self.build_input(b, expected)
        _, obj, status, meta = await self.judge_payload(payload)
        meta["self_evaluation"] = (b.trace.get("model") == self.provider.model)
        if obj is None:
            return MetricResult(self.metric, True, None, "inconclusive", {"parse_status": status},
                                evaluator=f"judge:{self.provider.name}", evaluator_version=JUDGE_VERSION, judge=meta)
        return MetricResult(self.metric, True, round(obj["score"], 4), obj["verdict"],
                            {"rationale": obj.get("rationale")}, evaluator=f"judge:{self.provider.name}",
                            evaluator_version=JUDGE_VERSION, judge=meta)
