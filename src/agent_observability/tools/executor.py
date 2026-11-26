"""Tool execution with tracing, timeouts, interception (fault injection) and recorded replay."""

from __future__ import annotations

import asyncio
import hashlib
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..storage.store import Store
from ..telemetry.core import SpanHandle, Telemetry
from ..utils import safe_payload, stable_hash, utc_now_iso
from . import travel
from .travel import ToolArgumentError, ToolUpstreamError

SIDE_EFFECT_TOOLS = {"place_hold", "send_notification"}


class ReplayDivergence(RuntimeError):
    """Raised when recorded replay requests a call that was not recorded."""


@dataclass
class CallContext:
    trace_id: str
    agent_id: str
    tool: str
    call_key: str
    args: dict[str, Any]
    span: SpanHandle
    attempt: int = 1


@dataclass
class ToolResult:
    value: Any
    span_id: str
    call_key: str


class ToolInterceptor(Protocol):
    async def before_tool(self, ctx: CallContext) -> None: ...

    def after_tool(self, ctx: CallContext, result: Any) -> Any: ...

    def duplicate_tool(self, ctx: CallContext) -> bool: ...


@dataclass
class RecordedCall:
    status: str
    output: Any
    error_type: str | None
    error_message: str | None
    span_id: str
    input: Any = None


@dataclass
class Recording:
    """Recorded outputs keyed by call_key (tools, llm calls, messages).

    mode="strict": every call must be served from the recording (no live calls at all);
    a missing key raises ReplayDivergence.
    mode="counterfactual": calls in ``forced`` and calls whose current input differs from the
    recorded input are executed live (real re-execution); others are served from the recording.
    Messages are re-sent live when the run became "dirty" (a live call produced a different
    output) and the freshly computed payload differs from the recorded one.
    """

    calls: dict[str, RecordedCall] = field(default_factory=dict)
    consumed: set[str] = field(default_factory=set)
    mode: str = "strict"
    forced: set[str] = field(default_factory=set)
    live_keys: list[str] = field(default_factory=list)
    dirty: bool = False

    @classmethod
    def from_spans(cls, spans: list[dict[str, Any]], *, mode: str = "strict", forced: set[str] | None = None) -> Recording:
        rec = cls(mode=mode, forced=set(forced or ()))
        for s in spans:
            if s.get("call_key"):
                rec.calls[s["call_key"]] = RecordedCall(
                    s["status"], s.get("output"), s.get("error_type"), s.get("error_message"), s["span_id"], s.get("input")
                )
        return rec

    def take(self, call_key: str) -> RecordedCall:
        if call_key not in self.calls:
            raise ReplayDivergence(f"no recorded output for {call_key}")
        self.consumed.add(call_key)
        return self.calls[call_key]

    def decide(self, call_key: str, current_input: Any = None) -> RecordedCall | None:
        """Return the recorded call to serve, or None when the call must run live."""
        if self.mode == "strict":
            return self.take(call_key)
        rc = self.calls.get(call_key)
        if call_key in self.forced or rc is None:
            self.live_keys.append(call_key)
            return None
        if current_input is not None and stable_hash(safe_payload(current_input)) != stable_hash(rc.input):
            self.live_keys.append(call_key)
            return None
        self.consumed.add(call_key)
        return rc

    def decide_message(self, call_key: str, computed: Any) -> Any:
        if self.mode == "strict":
            return self.take(call_key).output
        rc = self.calls.get(call_key)
        if call_key in self.forced or rc is None or (
                self.dirty and stable_hash(safe_payload(computed)) != stable_hash(rc.output)):
            self.live_keys.append(call_key)
            self.note_live(call_key, computed)
            return computed
        self.consumed.add(call_key)
        return rc.output

    def note_live(self, call_key: str, output: Any) -> None:
        rc = self.calls.get(call_key)
        if rc is None or rc.status != "ok" or stable_hash(safe_payload(output)) != stable_hash(rc.output):
            self.dirty = True

    def unconsumed(self) -> list[str]:
        return sorted(set(self.calls) - self.consumed - set(self.live_keys))


ERROR_CLASSES: dict[str, type[BaseException]] = {
    "TimeoutError": TimeoutError,
    "ToolUpstreamError": ToolUpstreamError,
    "ToolArgumentError": ToolArgumentError,
}


def raise_recorded(rc: RecordedCall) -> None:
    cls = ERROR_CLASSES.get(rc.error_type or "", RuntimeError)
    raise cls(rc.error_message or rc.error_type or "recorded error")


def _latency_s(call_key: str) -> float:
    # deterministic small latency per call (2-8 ms) so timelines are non-trivial but fast
    h = int(hashlib.sha256(call_key.encode()).hexdigest()[:6], 16)
    return 0.002 + (h % 600) / 100_000


class ToolExecutor:
    def __init__(
        self,
        tel: Telemetry,
        store: Store,
        *,
        interceptor: ToolInterceptor | None = None,
        recording: Recording | None = None,
        default_timeout_s: float = 0.25,
        extra_tools: dict[str, Callable[..., Any]] | None = None,
    ):
        self.tel = tel
        self.store = store
        self.interceptor = interceptor
        self.recording = recording
        self.default_timeout_s = default_timeout_s
        self._counters: dict[tuple[str, str, str], int] = defaultdict(int)
        self.registry: dict[str, Callable[..., Any]] = {
            "search_flights": travel.search_flights,
            "search_hotels": travel.search_hotels,
            "search_attractions": travel.search_attractions,
            "calc_budget": travel.calc_budget,
            "check_constraints": travel.check_constraints,
            "verify_fact": travel.verify_fact,
            "place_hold": self._place_hold,
            "send_notification": self._send_notification,
        }
        if extra_tools:
            self.registry.update(extra_tools)

    def next_key(self, trace_id: str, agent_id: str, name: str) -> str:
        k = (trace_id, agent_id, name)
        self._counters[k] += 1
        return f"{agent_id}/{name}#{self._counters[k]}"

    async def call(
        self,
        agent: SpanHandle,
        tool: str,
        args: dict[str, Any],
        *,
        depends_on: Sequence[str] = (),
        timeout_s: float | None = None,
        attempt: int = 1,
    ) -> ToolResult:
        if tool not in self.registry:
            raise ToolArgumentError(f"unknown tool {tool}")
        call_key = self.next_key(agent.trace_id, agent.agent_id, tool)
        result = await self._call_once(agent, tool, dict(args), call_key, depends_on, timeout_s, attempt)
        if self.interceptor is not None:
            ctx = CallContext(agent.trace_id, agent.agent_id, tool, call_key, dict(args), agent, attempt)
            if self.interceptor.duplicate_tool(ctx):
                dup_key = self.next_key(agent.trace_id, agent.agent_id, tool)
                dup = await self._call_once(agent, tool, dict(args), dup_key, depends_on, timeout_s, attempt)
                if hasattr(self.interceptor, "on_duplicate"):
                    self.interceptor.on_duplicate(ctx, dup.span_id)
        return result

    async def _call_once(self, agent, tool, args, call_key, depends_on, timeout_s, attempt) -> ToolResult:
        timeout = timeout_s or self.default_timeout_s
        with self.tel.span(
            f"tool:{tool}",
            agent_id=agent.agent_id,
            operation=tool,
            kind="tool",
            input=args,
            call_key=call_key,
            depends_on=depends_on,
            attributes={"attempt": attempt},
        ) as sp:
            sp.event("tool.call", tool=tool, call_key=call_key, attempt=attempt)
            rc = self.recording.decide(call_key, args) if self.recording is not None else None
            if rc is not None:
                sp.set_attr("replayed_from_span", rc.span_id)
                if rc.status == "error":
                    raise_recorded(rc)
                value = rc.output
            else:
                ctx = CallContext(agent.trace_id, agent.agent_id, tool, call_key, args, sp, attempt)

                async def run() -> Any:
                    if self.interceptor is not None:
                        await self.interceptor.before_tool(ctx)
                        if ctx.args != args:
                            sp.set_input(ctx.args)
                    await asyncio.sleep(_latency_s(call_key))
                    fn = self.registry[tool]
                    if tool in SIDE_EFFECT_TOOLS:
                        if self.recording is not None:
                            # analysis replays (counterfactual) never perform external side effects
                            return {"dry_run": True, "tool": tool, "request": dict(ctx.args)}
                        return fn(agent.trace_id, **ctx.args)
                    try:
                        return fn(**ctx.args)
                    except TypeError as exc:  # wrong/missing keyword arguments
                        raise ToolArgumentError(str(exc)) from exc

                if self.recording is not None:
                    sp.set_attr("reexecuted", True)
                    try:
                        value = await asyncio.wait_for(run(), timeout)
                    except Exception:
                        self.recording.dirty = True
                        raise
                    self.recording.note_live(call_key, value)
                else:
                    value = await asyncio.wait_for(run(), timeout)
                if self.interceptor is not None:
                    value = self.interceptor.after_tool(ctx, value)
            sp.set_output(value)
            sp.event("tool.result", tool=tool, call_key=call_key, ok=True)
            return ToolResult(value, sp.span_id, call_key)

    # ---------------------------------------------------------------- side effect tools
    def _send_notification(self, trace_id: str, recipient: str, message: str, idempotency_key: str) -> dict[str, Any]:
        if not idempotency_key or not recipient:
            raise ToolArgumentError("recipient and idempotency_key required")
        existing = self.store.get_side_effect(idempotency_key)
        if existing:
            return {**(existing["result"] or {}), "deduplicated": True}
        result = {"notification_id": f"ntf-{idempotency_key[-12:]}", "recipient": recipient, "created_at": utc_now_iso()}
        if not self.store.put_side_effect({"idempotency_key": idempotency_key, "trace_id": trace_id,
                                           "tool": "send_notification", "request": {"recipient": recipient,
                                                                                    "message": message[:500]},
                                           "result": result}):
            existing = self.store.get_side_effect(idempotency_key)
            return {**(existing["result"] or {}), "deduplicated": True}
        return {**result, "deduplicated": False}

    def _place_hold(self, trace_id: str, hotel_id: str, nights: int, travelers: int, idempotency_key: str) -> dict[str, Any]:
        if not idempotency_key:
            raise ToolArgumentError("idempotency_key required")
        existing = self.store.get_side_effect(idempotency_key)
        if existing:
            return {**(existing["result"] or {}), "deduplicated": True}
        result = {"hold_id": f"hold-{idempotency_key[-12:]}", "hotel_id": hotel_id, "nights": nights, "travelers": travelers,
                  "created_at": utc_now_iso()}
        created = self.store.put_side_effect(
            {"idempotency_key": idempotency_key, "trace_id": trace_id, "tool": "place_hold", "request":
             {"hotel_id": hotel_id, "nights": nights, "travelers": travelers}, "result": result}
        )
        if not created:  # raced with another writer
            existing = self.store.get_side_effect(idempotency_key)
            return {**(existing["result"] or {}), "deduplicated": True}
        return {**result, "deduplicated": False}
