"""Tool execution with tracing, timeouts, interception (fault injection) and recorded replay."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..storage.store import Store
from ..telemetry.core import SpanHandle, Telemetry
from ..utils import safe_payload, stable_hash, utc_now_iso
from . import travel
from .travel import DatabaseUnavailable, ToolArgumentError, ToolRateLimited, ToolUpstreamError

SIDE_EFFECT_TOOLS = {"place_hold", "send_notification"}


class IdempotencyConflict(ToolArgumentError):
    """An idempotency key was reused for a different request."""


class EnvironmentNoise:
    """Unlabeled environmental perturbations (robustness condition, IR-005).

    With probability ``rate`` the first attempt of a tool call fails exactly like an injected fault would
    (same exception type and message, or a timeout of the same length). Decisions are a deterministic
    function of (seed, task key, call key), so a clean twin run sees identical noise. Fired events are
    logged to the ground-truth store as ``environment_noise`` so the scorer can tell them apart.
    """

    def __init__(self, rate: float, seed: int, gt_store: Any = None, delay_s: float = 1.0):
        self.rate, self.seed, self.gt_store, self.delay_s = rate, seed, gt_store, delay_s
        self.fired: list[dict[str, Any]] = []

    def _u(self, key: str) -> float:
        return int(hashlib.sha256(f"{self.seed}|{key}".encode()).hexdigest()[:12], 16) / 16 ** 12

    async def maybe_fail(self, task_key: str, call_key: str, span_id: str, trace_id: str) -> None:
        u = self._u(f"{task_key}|{call_key}")
        if u >= self.rate:
            return
        kind = "timeout" if self._u(f"kind|{task_key}|{call_key}") < 0.5 else "tool_error"
        self.fired.append({"trace_id": trace_id, "span_id": span_id, "call_key": call_key, "kind": kind})
        if kind == "timeout":
            await asyncio.sleep(self.delay_s)
        raise ToolUpstreamError("upstream service returned HTTP 503")

    def flush(self, trace_id: str) -> None:
        rows = [f for f in self.fired if f["trace_id"] == trace_id]
        if self.gt_store is not None and rows:
            self.gt_store.insert([{"trace_id": trace_id, "fault_id": f"noise-{i}", "fault_type": "environment_noise",
                                   "target_agent": None, "target_operation": r["call_key"],
                                   "injected_span_ids": [r["span_id"]], "root_span_id": r["span_id"],
                                   "params": {"kind": r["kind"]}, "seed": self.seed} for i, r in enumerate(rows)])
        self.fired = [f for f in self.fired if f["trace_id"] != trace_id]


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
    divergences: list[str] = field(default_factory=list)  # first entry = root divergence

    @classmethod
    def from_spans(cls, spans: list[dict[str, Any]], *, mode: str = "strict", forced: set[str] | None = None) -> Recording:
        rec = cls(mode=mode, forced=set(forced or ()))
        for s in spans:
            if s.get("call_key"):
                rec.calls[s["call_key"]] = RecordedCall(
                    s["status"], s.get("output"), s.get("error_type"), s.get("error_message"), s["span_id"], s.get("input")
                )
        return rec

    def _diverge(self, msg: str) -> None:
        self.divergences.append(msg)
        raise ReplayDivergence(msg)

    def take(self, call_key: str) -> RecordedCall:
        if call_key not in self.calls:
            self._diverge(f"no recorded output for {call_key}")
        rc = self.calls[call_key]
        if isinstance(rc.output, dict) and rc.output.get("_truncated"):
            self._diverge(f"recording for {call_key} was truncated; cannot replay faithfully")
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
        if (current_input is not None and stable_hash(safe_payload(current_input)) != stable_hash(rc.input)) or                 (isinstance(rc.output, dict) and rc.output.get("_truncated")):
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
    "ToolRateLimited": ToolRateLimited,
    "DatabaseUnavailable": DatabaseUnavailable,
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
        noise: Any = None,
        noise_key: str = "",
        tenant_id: str = "default",
    ):
        self.tenant_id = tenant_id
        self.noise = noise
        self.noise_key = noise_key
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
                ctx = CallContext(agent.trace_id, agent.agent_id, tool, call_key, dict(args), sp, attempt)  # copy: IR-002

                async def run() -> Any:
                    if self.noise is not None and attempt == 1:
                        await self.noise.maybe_fail(self.noise_key, call_key, sp.span_id, sp.trace_id)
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
                        res = fn(agent.trace_id, **ctx.args)
                        return await res if inspect.isawaitable(res) else res  # ADR-003: async side-effect store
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
    def _ns(self, key: str) -> str:
        """Idempotency keys are namespaced per tenant (v1.4): another tenant can neither collide with nor read a
        cached side-effect result. 'default' keeps the pre-v1.4 key format."""
        return key if self.tenant_id == "default" else f"{self.tenant_id}::{key}"

    def _send_notification(self, trace_id: str, recipient: str, message: str, idempotency_key: str):
        if not idempotency_key or not recipient:
            raise ToolArgumentError("recipient and idempotency_key required")
        key = self._ns(idempotency_key)
        request = {"recipient": recipient, "message": message[:500]}
        result = {"notification_id": "ntf-" + hashlib.sha256(key.encode()).hexdigest()[:16], "recipient": recipient,
                  "created_at": utc_now_iso()}
        return self._idempotent(trace_id, "send_notification", key, request, result)

    def _place_hold(self, trace_id: str, hotel_id: str, nights: int, travelers: int, idempotency_key: str):
        if not idempotency_key:
            raise ToolArgumentError("idempotency_key required")
        key = self._ns(idempotency_key)
        request = {"hotel_id": hotel_id, "nights": nights, "travelers": travelers}
        result = {"hold_id": "hold-" + hashlib.sha256(key.encode()).hexdigest()[:16], "hotel_id": hotel_id,
                  "nights": nights, "travelers": travelers, "created_at": utc_now_iso()}
        return self._idempotent(trace_id, "place_hold", key, request, result)

    def _idempotent(self, trace_id: str, tool: str, key: str, request: dict[str, Any], result: dict[str, Any]):
        """Insert-once side effect keyed by ``key`` (IR-016: same key with a different request is a conflict).
        Inside an event loop with a TraceWriter: async database access (returns a coroutine, awaited by ``run``);
        otherwise the synchronous store (no event loop to block)."""
        row = {"idempotency_key": key, "trace_id": trace_id, "tool": tool, "request": request, "result": result}
        w = self.tel.writer()
        if w is not None:
            return self._idempotent_async(w.db, key, request, result, row)
        existing = self.store.get_side_effect(key)
        if existing:
            if existing["request"] != request:
                raise IdempotencyConflict(f"idempotency key {key} reused with a different request")
            return {**(existing["result"] or {}), "deduplicated": True}
        if not self.store.put_side_effect(row):  # raced with another writer
            existing = self.store.get_side_effect(key)
            return {**(existing["result"] or {}), "deduplicated": True}
        return {**result, "deduplicated": False}

    @staticmethod
    async def _idempotent_async(db, key: str, request: dict[str, Any], result: dict[str, Any],
                                row: dict[str, Any]) -> dict[str, Any]:
        from ..storage import aio_runtime

        existing = await aio_runtime.get_side_effect(db, key)
        if existing:
            if existing["request"] != request:
                raise IdempotencyConflict(f"idempotency key {key} reused with a different request")
            return {**(existing["result"] or {}), "deduplicated": True}
        if not await aio_runtime.put_side_effect(db, row):  # raced with another writer
            existing = await aio_runtime.get_side_effect(db, key)
            return {**(existing["result"] or {}), "deduplicated": True}
        return {**result, "deduplicated": False}
