"""Scenario framework: shared traced primitives + a declarative scenario description.

A scenario provides:
  * roles, tools (deterministic fixtures), prompts, MOCK behaviour per prompt purpose
  * ``run(sr, task)`` orchestration written with the primitives of ``ScenarioRun``
  * a canonical ``lookup(item_id)`` (trusted verification source, e.g. a catalog or KB)
  * label-free semantic checks used by the semantic-aware attributor:
      - ``coverage(request, parsed)``: request facts missing from an extraction output
      - ``validate(spans)``: scenario-specific recomputation checks
  * ``artifact_ok(result, expected)`` used ONLY by evaluation (expected = task label, not fault label)

Convention (relied on by the hop-consistency signal): an agent records as its output the
object it then forwards, so ``agent output ⊆ message payload`` for forwarding hops.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from ..runtime.contracts import FinalResult, TaskInput
from ..runtime.llm import parse_json
from ..runtime.messaging import Envelope
from ..runtime.orchestrator import TravelWorkflow, WorkflowFailure
from ..telemetry.core import SpanHandle


@dataclass
class Finding:
    """Semantic anomaly observed in a span output (no ground truth involved)."""

    kind: str  # fact_mismatch | ungrounded | omission | recompute_mismatch | hop_alteration
    span_id: str
    item_id: str | None = None
    field: str | None = None
    observed: Any = None
    truth: Any = None
    detail: str = ""


@dataclass
class ScenarioSpec:
    name: str
    roles: list[str]
    tools: dict[str, Callable[..., Any]]
    prompts: dict[str, dict[str, str]]
    mock: dict[str, Callable[[Any], str]]
    run: Callable[[ScenarioRun, TaskInput], Awaitable[FinalResult]]
    lookup: Callable[[str], dict[str, Any] | None]
    allowed_edges: set[tuple[str, str]]
    required_tools: set[str]
    extraction_purposes: set[str]
    coverage: Callable[[str, dict[str, Any]], list[str]]
    artifact_ok: Callable[[dict[str, Any], dict[str, Any]], bool]
    validate: Callable[[list[dict[str, Any]]], list[Finding]] = lambda spans: []
    outcomes_ok: set[str] = field(default_factory=set)  # successful terminal outcomes


class ScenarioRun(TravelWorkflow):
    """Primitives for writing scenario orchestration (inherits tool retry + checkpoint logic)."""

    @contextmanager
    def agent(self, role: str, operation: str, input: Any = None) -> Iterator[SpanHandle]:
        with self.tel.span(f"agent:{role}", agent_id=role, operation=operation, kind="agent", input=input) as sp:
            yield sp

    async def tool(self, agent: SpanHandle, name: str, args: dict[str, Any], deps: list[str] | None = None):
        return await self.call_tool(agent, name, args, depends_on=deps)

    async def llm_json(self, agent: SpanHandle, purpose: str, payload: Any, deps: list[str] | None = None,
                       attempts: int = 2) -> tuple[dict[str, Any], str]:
        last = "invalid_json"
        for attempt in range(1, attempts + 1):
            text, sid = await self.llm.call(agent, purpose, payload, json_mode=True, depends_on=deps)
            obj, status = parse_json(text)
            if obj is not None:
                return obj, sid
            last = status
            agent.event("validation.failed", contract=f"llm:{purpose}", parse_status=status, attempt=attempt)
            if attempt < attempts:
                agent.event("retry", tool=f"llm:{purpose}", next_attempt=attempt + 1, reason=status)
        raise WorkflowFailure(f"llm_output_unparseable:{purpose}:{last}")

    async def llm_text(self, agent: SpanHandle, purpose: str, payload: Any, deps: list[str] | None = None):
        text, sid = await self.llm.call(agent, purpose, payload, json_mode=False, depends_on=deps)
        return text.strip(), sid

    def send(self, agent: SpanHandle, to: str, mtype: str, payload: Any, corr: str,
             deps: list[str] | None = None) -> Envelope:
        return self.msg.send(agent, to, mtype, payload, correlation_id=corr, depends_on=deps)

    def receive(self, agent: SpanHandle, env: Envelope) -> tuple[Any, str]:
        return self.msg.receive(agent, env)

    @staticmethod
    def require(agent: SpanHandle, payload: Any, keys: list[str], contract: str) -> dict[str, Any]:
        if not isinstance(payload, dict) or any(k not in payload for k in keys):
            missing = [k for k in keys if not isinstance(payload, dict) or k not in payload]
            agent.event("validation.failed", contract=contract, missing=missing)
            raise WorkflowFailure(f"contract_violation:{contract}")
        return payload


def find_numbers(obj: Any) -> list[float]:
    """All numbers in a JSON-like object or text (strings are scanned too)."""
    import re

    out: list[float] = []
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        return [float(obj)]
    if isinstance(obj, str):
        # numbers embedded in identifiers (doc-co-021-f, row-00012) are not quantities
        for m in re.finditer(r"(?<![\w.\-])\d[\d,]*(?:\.\d+)?(?![\w\-])", obj):
            try:
                out.append(float(m.group(0).replace(",", "")))
            except ValueError:
                pass
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k) in ("id", "call_key") or str(k).endswith("_id"):
                continue
            out.extend(find_numbers(v))
    elif isinstance(obj, list):
        for v in obj:
            out.extend(find_numbers(v))
    return out


def grounded(value: float, pool: list[float]) -> bool:
    """A number is grounded if it (or a common percent / factor transform of it) appears in the input."""
    if (abs(value) <= 12 and float(value).is_integer()) or value == 100:
        return True  # small ordinals / counts and the percent divisor are too ambiguous to judge
    for n in pool:
        for cand in (n, n / 100, 1 - n / 100, 1 + n / 100, n * 100):
            if abs(cand - value) <= max(1e-6, 0.005 * abs(cand)):
                return True
    return False
