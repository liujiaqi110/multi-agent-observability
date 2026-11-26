"""Seeded fault injection.

The injector intercepts tool calls and agent messages. It never writes any marker
into spans/events; what it did is written ONLY to the separate ground-truth store
(``GroundTruthStore``) so attribution methods cannot see labels.

Fault types: timeout, tool_error, invalid_args, wrong_fact, duplicate_call, corrupt_message.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import random
import re
from dataclasses import dataclass, field
from typing import Any

from ..storage.store import GroundTruthStore
from ..tools.executor import CallContext
from ..tools.travel import ToolUpstreamError
from .operators import apply_operator, corrupt_text_number

FAULT_TYPES = ("timeout", "tool_error", "invalid_args", "wrong_fact", "duplicate_call", "corrupt_message",
               "model_error")


def fault_class(fault_type: str, operator: str | None, target: str = "") -> str:
    """Coarse class used for stratified reporting (benchmark side only)."""
    if fault_type == "model_error":
        return "constraint_omission" if operator in ("drop_field", "drop_list_item", "null_field") else "model_generation_error"
    if fault_type == "corrupt_message":
        return "information_loss" if operator in ("drop_field", "drop_list_item", "null_field") else "message_corruption"
    if fault_type == "wrong_fact":
        return "fact_tampering"
    return fault_type
TOOL_FAULTS = {"timeout", "tool_error", "invalid_args", "wrong_fact", "duplicate_call"}

INVALID_ARGS = {
    "calc_budget": {"nights": -1},
    "search_hotels": {"min_stars": 9},
    "search_flights": {"origin": ""},
    "search_attractions": {"city": ""},
    "check_constraints": {"plan": "not-an-object"},
    "verify_fact": {"kind": "spaceship"},
}


@dataclass
class FaultSpec:
    fault_id: str
    fault_type: str
    target_agent: str
    target: str  # tool name, or message type for corrupt_message
    occurrence: int = 1  # which call (1-based) of target by target_agent within the trace
    persistent: bool = False  # also apply to every later occurrence
    params: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FaultSpec:
        if d["fault_type"] not in FAULT_TYPES:
            raise ValueError(f"unknown fault type {d['fault_type']}")
        return cls(**{k: d[k] for k in ("fault_id", "fault_type", "target_agent", "target") },
                   occurrence=int(d.get("occurrence", 1)), persistent=bool(d.get("persistent", False)),
                   params=dict(d.get("params") or {}))

    def matches(self, agent: str, target: str, n: int) -> bool:
        if agent != self.target_agent or target != self.target:
            return False
        return n == self.occurrence or (self.persistent and n >= self.occurrence)


def _index(call_key: str) -> int:
    m = re.search(r"#(\d+)$", call_key)
    return int(m.group(1)) if m else 1


def _tool_of(call_key: str) -> str:
    return call_key.split("/", 1)[1].rsplit("#", 1)[0]


class FaultInjector:
    def __init__(self, specs: list[FaultSpec], *, seed: int, gt_store: GroundTruthStore | None):
        self.specs = specs
        self.seed = seed
        self.gt_store = gt_store
        self.trace_id: str | None = None
        self.applied: dict[str, list[str]] = {s.fault_id: [] for s in specs}
        self.details: dict[str, list[dict[str, Any]]] = {s.fault_id: [] for s in specs}

    def _rng(self, spec: FaultSpec, call_key: str) -> random.Random:
        h = hashlib.sha256(f"{self.seed}:{spec.fault_id}:{call_key}".encode()).hexdigest()
        return random.Random(int(h[:12], 16))

    def bind_trace(self, trace_id: str) -> None:
        self.trace_id = trace_id

    def _match(self, types: set[str], agent: str, target: str, n: int) -> list[FaultSpec]:
        return [s for s in self.specs if s.fault_type in types and s.matches(agent, target, n)]

    def _mark(self, spec: FaultSpec, span_id: str, **detail: Any) -> None:
        self.applied[spec.fault_id].append(span_id)
        self.details[spec.fault_id].append(detail)

    # ------------------------------------------------------------------ tool hooks
    async def before_tool(self, ctx: CallContext) -> None:
        n = _index(ctx.call_key)
        for spec in self._match({"invalid_args"}, ctx.agent_id, ctx.tool, n):
            bad = spec.params.get("override") or INVALID_ARGS.get(ctx.tool, {})
            ctx.args.update(copy.deepcopy(bad))
            self._mark(spec, ctx.span.span_id, call_key=ctx.call_key, override=bad)
        for spec in self._match({"tool_error"}, ctx.agent_id, ctx.tool, n):
            self._mark(spec, ctx.span.span_id, call_key=ctx.call_key)
            raise ToolUpstreamError(spec.params.get("message", "upstream service returned HTTP 503"))
        for spec in self._match({"timeout"}, ctx.agent_id, ctx.tool, n):
            self._mark(spec, ctx.span.span_id, call_key=ctx.call_key)
            await asyncio.sleep(float(spec.params.get("delay_s", 1.0)))

    def after_tool(self, ctx: CallContext, result: Any) -> Any:
        n = _index(ctx.call_key)
        for spec in self._match({"wrong_fact"}, ctx.agent_id, ctx.tool, n):
            if spec.params.get("operator"):
                result, detail = apply_operator(result, spec.params["operator"], self._rng(spec, ctx.call_key),
                                                field=spec.params.get("field"), factor=spec.params.get("factor"))
                if detail:
                    self._mark(spec, ctx.span.span_id, call_key=ctx.call_key, **detail)
                continue
            result = copy.deepcopy(result)
            rng = self._rng(spec, ctx.call_key)
            factor = float(spec.params.get("factor") or round(rng.uniform(0.4, 0.6), 3))
            changed = None
            if ctx.tool == "search_hotels" and result.get("hotels"):
                h = result["hotels"][0]
                old = h["price_per_night"]
                h["price_per_night"] = round(old * factor)
                changed = {"item_id": h["id"], "field": "price_per_night", "old": old, "new": h["price_per_night"]}
            elif ctx.tool == "search_flights" and result.get("flights"):
                f = result["flights"][0]
                old = f["price"]
                f["price"] = round(old * factor)
                changed = {"item_id": f["id"], "field": "price", "old": old, "new": f["price"]}
            elif ctx.tool == "search_attractions" and result.get("attractions"):
                paid = [a for a in result["attractions"] if a.get("price", 0) > 0]
                if paid:
                    a = paid[0]
                    old = a["price"]
                    a["price"] = round(old * factor)
                    changed = {"item_id": a["id"], "field": "price", "old": old, "new": a["price"]}
            if changed:
                self._mark(spec, ctx.span.span_id, call_key=ctx.call_key, **changed)
        return result

    def duplicate_tool(self, ctx: CallContext) -> bool:
        return bool(self._match({"duplicate_call"}, ctx.agent_id, ctx.tool, _index(ctx.call_key)))

    def on_duplicate(self, ctx: CallContext, dup_span_id: str) -> None:
        for spec in self._match({"duplicate_call"}, ctx.agent_id, ctx.tool, _index(ctx.call_key)):
            self._mark(spec, dup_span_id, call_key=ctx.call_key)

    # --------------------------------------------------------------- message hook
    def before_send(self, ctx) -> Any:
        n = _index(ctx.call_key)
        payload = ctx.payload
        for spec in self._match({"corrupt_message"}, ctx.sender, ctx.message_type, n):
            if spec.params.get("operator"):
                payload, detail = apply_operator(payload, spec.params["operator"], self._rng(spec, ctx.call_key),
                                                 field=spec.params.get("field"), factor=spec.params.get("factor"))
                if detail:
                    self._mark(spec, ctx.span_id, call_key=ctx.call_key, **detail)
                continue
            payload = copy.deepcopy(payload)
            rng = self._rng(spec, ctx.call_key)
            factor = float(spec.params.get("factor") or round(rng.uniform(0.4, 0.6), 3))
            changed: dict[str, Any] | None = None
            if ctx.message_type == "budget_request" and (payload.get("research") or {}).get("hotels"):
                for h in payload["research"]["hotels"]:
                    h["price_per_night"] = round(h["price_per_night"] * factor)
                changed = {"field": "research.hotels[*].price_per_night", "factor": factor}
            elif ctx.message_type == "plan_request" and (payload.get("estimate") or {}).get("hotel"):
                hotel = payload["estimate"]["hotel"]
                old = hotel["price_per_night"]
                hotel["price_per_night"] = round(old * factor)
                changed = {"field": "estimate.hotel.price_per_night", "old": old, "new": hotel["price_per_night"]}
            elif ctx.message_type == "review_request" and (payload.get("plan") or {}).get("flight"):
                fl = payload["plan"]["flight"]
                old = fl.get("price")
                fl["price"] = round((old or 0) * factor)
                changed = {"field": "plan.flight.price", "old": old, "new": fl["price"]}
            if changed:
                self._mark(spec, ctx.span_id, call_key=ctx.call_key, **changed)
        return payload

    # ------------------------------------------------------------------- llm hook
    def after_llm(self, agent_id: str, purpose: str, call_key: str, span_id: str, text: str) -> str:
        n = _index(call_key)
        for spec in self._match({"model_error"}, agent_id, f"llm:{purpose}", n):
            rng = self._rng(spec, call_key)
            op = spec.params.get("operator", "text_number")
            if op == "text_number":
                new_text, detail = corrupt_text_number(text, rng, spec.params.get("factor"),
                                                       float(spec.params.get("min_value", 12)))
            else:
                try:
                    obj = json.loads(text)
                except ValueError:
                    obj = None
                if not isinstance(obj, dict):
                    new_text, detail = text, None
                else:
                    new_obj, detail = apply_operator(obj, op, rng, field=spec.params.get("field"),
                                                     factor=spec.params.get("factor"))
                    new_text = json.dumps(new_obj, ensure_ascii=False)
            if detail:
                text = new_text
                self._mark(spec, span_id, call_key=call_key, **detail)
        return text

    # ------------------------------------------------------------------- output
    def ground_truth_rows(self, trace_id: str) -> list[dict[str, Any]]:
        rows = []
        for spec in self.specs:
            ids = self.applied[spec.fault_id]
            rows.append({
                "trace_id": trace_id,
                "fault_id": spec.fault_id,
                "fault_type": spec.fault_type,
                "target_agent": spec.target_agent,
                "target_operation": spec.target,
                "injected_span_ids": ids,
                "root_span_id": ids[0] if ids else None,
                "params": {"occurrence": spec.occurrence, "persistent": spec.persistent, **spec.params,
                           "applied": self.details[spec.fault_id]},
                "seed": self.seed,
            })
        return rows

    def finalize(self, trace_id: str) -> None:
        if self.gt_store is not None:
            self.gt_store.insert(self.ground_truth_rows(trace_id))
