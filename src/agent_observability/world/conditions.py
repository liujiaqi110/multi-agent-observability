"""Environment conditions (natural faults) for benchmark v3 and their composition with injected faults.

Environment conditions behave exactly like the injected faults of the same surface kind (same exception
class and message, same delay), so the trace cannot tell them apart. What fired is written ONLY to the
ground-truth store (``fault_type = env_<kind>``, ``params.origin = environment``).

Call indices: the executor numbers every attempt (``agent/tool#n``); a transient condition covers the
indices ``occurrence .. occurrence + burst - 1``; persistent conditions (outage, stale_cache) cover every
index from ``occurrence`` on and are re-applied on re-execution.
"""

from __future__ import annotations

import asyncio
import copy
import re
from dataclasses import dataclass, field
from typing import Any

from ..tools.travel import DatabaseUnavailable, ToolRateLimited, ToolUpstreamError
from . import truth

ENV_KINDS = ("timeout", "rate_limit", "db_reset", "upstream_503", "latency_spike", "outage", "stale_cache")
PERSISTENT_KINDS = {"outage", "stale_cache"}


def _index(call_key: str) -> int:
    m = re.search(r"#(\d+)$", call_key)
    return int(m.group(1)) if m else 1


@dataclass
class EnvCondition:
    cond_id: str
    kind: str
    target_agent: str
    target: str  # tool name
    occurrence: int = 1
    burst: int = 1  # consecutive failing attempts for transient kinds
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def persistent(self) -> bool:
        return self.kind in PERSISTENT_KINDS

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EnvCondition:
        if d["kind"] not in ENV_KINDS:
            raise ValueError(f"unknown environment condition {d['kind']}")
        return cls(d["cond_id"], d["kind"], d["target_agent"], d["target"], int(d.get("occurrence", 1)),
                   int(d.get("burst", 1)), dict(d.get("params") or {}))

    def matches(self, agent: str, tool: str, n: int) -> bool:
        if agent != self.target_agent or tool != self.target or n < self.occurrence:
            return False
        return self.persistent or n < self.occurrence + self.burst


def _stale(obj: Any, fields: set[str] | None) -> tuple[Any, list[dict[str, Any]]]:
    """Replace revised fields of records (dicts with an ``id``) by their previous version."""
    changed: list[dict[str, Any]] = []
    new = copy.deepcopy(obj)

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            rid = o.get("id")
            if isinstance(rid, str):
                for k in list(o):
                    if k == "id" or (fields and k not in fields) or isinstance(o[k], (dict, list)):
                        continue
                    pv = truth.previous(rid, k)
                    if pv is not None and o[k] == truth.current(rid, k):
                        changed.append({"item_id": rid, "field": k, "old": o[k], "new": pv})
                        o[k] = pv
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(new)
    return new, changed


class EnvironmentConditions:
    """Interceptor implementing natural environment faults (tool hooks only)."""

    def __init__(self, conditions: list[EnvCondition], *, gt_store: Any = None):
        self.conditions = conditions
        self.gt_store = gt_store
        self.applied: dict[str, list[str]] = {c.cond_id: [] for c in conditions}
        self.details: dict[str, list[dict[str, Any]]] = {c.cond_id: [] for c in conditions}

    def _hit(self, ctx, kinds: set[str]) -> list[EnvCondition]:
        n = _index(ctx.call_key)
        return [c for c in self.conditions if c.kind in kinds and c.matches(ctx.agent_id, ctx.tool, n)]

    def _mark(self, c: EnvCondition, span_id: str, **detail: Any) -> None:
        self.applied[c.cond_id].append(span_id)
        self.details[c.cond_id].append(detail)

    async def before_tool(self, ctx) -> None:
        for c in self._hit(ctx, {"latency_spike"}):
            self._mark(c, ctx.span.span_id, call_key=ctx.call_key)
            await asyncio.sleep(float(c.params.get("delay_s", 0.12)))
        for c in self._hit(ctx, {"rate_limit"}):
            self._mark(c, ctx.span.span_id, call_key=ctx.call_key)
            raise ToolRateLimited("upstream returned HTTP 429 Too Many Requests")
        for c in self._hit(ctx, {"db_reset"}):
            self._mark(c, ctx.span.span_id, call_key=ctx.call_key)
            raise DatabaseUnavailable("database connection reset by peer")
        for c in self._hit(ctx, {"upstream_503", "outage"}):
            self._mark(c, ctx.span.span_id, call_key=ctx.call_key)
            raise ToolUpstreamError("upstream service returned HTTP 503")
        for c in self._hit(ctx, {"timeout"}):
            self._mark(c, ctx.span.span_id, call_key=ctx.call_key)
            await asyncio.sleep(float(c.params.get("delay_s", 1.0)))

    def after_tool(self, ctx, result: Any) -> Any:
        for c in self._hit(ctx, {"stale_cache"}):
            fields = set(c.params["fields"]) if c.params.get("fields") else None
            result, changed = _stale(result, fields)
            if changed:
                self._mark(c, ctx.span.span_id, call_key=ctx.call_key, changed=changed[:20])
        return result

    def duplicate_tool(self, ctx) -> bool:
        return False

    def before_send(self, ctx) -> Any:  # environment conditions act on tools only
        return ctx.payload

    def ground_truth_rows(self, trace_id: str) -> list[dict[str, Any]]:
        return [{"trace_id": trace_id, "fault_id": c.cond_id, "fault_type": f"env_{c.kind}",
                 "target_agent": c.target_agent, "target_operation": c.target,
                 "injected_span_ids": self.applied[c.cond_id],
                 "root_span_id": self.applied[c.cond_id][0] if self.applied[c.cond_id] else None,
                 "params": {"origin": "environment", "persistent": c.persistent, "occurrence": c.occurrence,
                            "burst": c.burst, **c.params, "applied": self.details[c.cond_id]}, "seed": None}
                for c in self.conditions]

    def finalize(self, trace_id: str) -> None:
        if self.gt_store is not None:
            self.gt_store.insert(self.ground_truth_rows(trace_id))


class CompositeInterceptor:
    """Chains several interceptors (environment first, then injected faults)."""

    def __init__(self, parts: list[Any]):
        self.parts = [p for p in parts if p is not None]

    def bind_trace(self, trace_id: str) -> None:
        for p in self.parts:
            if hasattr(p, "bind_trace"):
                p.bind_trace(trace_id)

    async def before_tool(self, ctx) -> None:
        for p in self.parts:
            await p.before_tool(ctx)

    def after_tool(self, ctx, result: Any) -> Any:
        for p in self.parts:
            result = p.after_tool(ctx, result)
        return result

    def duplicate_tool(self, ctx) -> bool:
        return any(p.duplicate_tool(ctx) for p in self.parts)

    def on_duplicate(self, ctx, dup_span_id: str) -> None:
        for p in self.parts:
            if hasattr(p, "on_duplicate"):
                p.on_duplicate(ctx, dup_span_id)

    def before_send(self, ctx) -> Any:
        payload = ctx.payload
        for p in self.parts:
            if hasattr(p, "before_send"):
                ctx.payload = payload
                payload = p.before_send(ctx)
        return payload

    def after_llm(self, agent_id: str, purpose: str, call_key: str, span_id: str, text: str) -> str:
        for p in self.parts:
            if hasattr(p, "after_llm"):
                text = p.after_llm(agent_id, purpose, call_key, span_id, text)
        return text

    def finalize(self, trace_id: str) -> None:
        for p in self.parts:
            if hasattr(p, "finalize"):
                p.finalize(trace_id)


def component_of_span(span: dict[str, Any]) -> tuple[str, str]:
    """Component a span belongs to, in the same key space as fault/condition targets."""
    op = str(span.get("operation") or "")
    if span.get("span_kind") == "message.send":
        return (span.get("agent_id") or "", op.removeprefix("send:"))
    if span.get("span_kind") in ("tool", "llm"):
        return (span.get("agent_id") or "", op)
    return (span.get("agent_id") or "", "*")


def component_matches(comp: tuple[str, str], target_agent: str, target: str) -> bool:
    return comp[0] == target_agent and (comp[1] == "*" or comp[1] == target)
