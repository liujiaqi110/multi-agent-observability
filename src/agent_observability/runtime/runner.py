"""Run one task end-to-end: root span + trace row + workflow + integrity bookkeeping."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from ..providers.base import ModelProvider
from ..storage.store import Store
from ..telemetry.core import Telemetry
from ..tools.executor import Recording, ToolExecutor
from ..utils import new_id, now_ns, safe_payload, to_jsonable
from .contracts import FinalResult, TaskInput
from .llm import LLMClient
from .messaging import Messenger
from .orchestrator import RuntimeConfig, TravelWorkflow


@dataclass
class RunOptions:
    provider: ModelProvider
    config: RuntimeConfig = field(default_factory=RuntimeConfig)
    seed: int | None = None
    experiment_id: str | None = None
    interceptor: Any = None  # FaultInjector (tool + message hooks); never stored with the trace
    recording: Recording | None = None
    replay_of: str | None = None
    replay_mode: str | None = None
    resume: dict[str, Any] | None = None
    run_id: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass
class RunResult:
    trace_id: str
    result: FinalResult
    status: str
    duration_ms: float
    unconsumed_recorded: list[str] = field(default_factory=list)


def _status(result: FinalResult) -> str:
    return "failed" if result.outcome == "failed" else "completed"


async def run_task(tel: Telemetry, store: Store, task: TaskInput, opts: RunOptions) -> RunResult:
    tools = ToolExecutor(tel, store, interceptor=opts.interceptor, recording=opts.recording,
                         default_timeout_s=opts.config.tool_timeout_s)
    llm = LLMClient(tel, opts.provider, recording=opts.recording, seed=opts.seed if opts.seed is not None else 7)
    messenger = Messenger(tel, store, interceptor=opts.interceptor, recording=opts.recording)
    wf = TravelWorkflow(tel, store, tools, llm, messenger, opts.config)
    mono0 = time.perf_counter_ns()
    status = "running"
    result: FinalResult | None = None
    err: str | None = None
    trace_id: str | None = None
    try:
        with tel.span("run", agent_id="orchestrator", operation="run", kind="run", new_trace=True,
                      input={"task_id": task.task_id, "scenario_id": task.scenario_id}) as root:
            trace_id = root.trace_id
            store.create_trace({
                "trace_id": trace_id,
                "task_id": task.task_id,
                "session_id": task.session_id or task.task_id,
                "run_id": opts.run_id or new_id(),
                "scenario_id": task.scenario_id,
                "status": "running",
                "start_ns": now_ns(),
                "config_version": opts.config.version,
                "provider": opts.provider.name,
                "model": opts.provider.model,
                "seed": opts.seed,
                "experiment_id": opts.experiment_id,
                "replay_of": opts.replay_of,
                "replay_mode": opts.replay_mode,
                "input": safe_payload(task),
                "attributes": {"runtime_config": opts.config.as_dict(), "mock_provider": opts.provider.is_mock,
                               **opts.attributes},
            })
            if opts.interceptor is not None and hasattr(opts.interceptor, "bind_trace"):
                opts.interceptor.bind_trace(trace_id)
            try:
                result = await wf.run(task, resume=opts.resume)
                status = _status(result)
                root.set_output(result)
                if status == "failed":
                    root.fail("WorkflowFailure", result.reason or "failed")
            except asyncio.CancelledError:
                status, err = "cancelled", "cancelled"
                raise
            except Exception as exc:  # unexpected crash: recorded, trace marked failed
                status, err = "failed", f"{type(exc).__name__}: {exc}"
                result = FinalResult(outcome="failed", reason=f"crash:{type(exc).__name__}")
                root.fail(type(exc).__name__, str(exc))
            finally:
                leftovers = tel.close_unfinished(trace_id, exclude={root.span_id})
                if leftovers:
                    err = (err or "") + f" unclosed_spans={leftovers}"
    finally:
        duration = (time.perf_counter_ns() - mono0) / 1e6
        if trace_id is not None:
            store.finish_trace(
                trace_id,
                status=status,
                outcome=result.outcome if result else None,
                end_ns=now_ns(),
                duration_ms=duration,
                output=safe_payload(to_jsonable(result)) if result else None,
                error=err,
            )
    tel.forget_trace(trace_id)
    if opts.interceptor is not None and hasattr(opts.interceptor, "finalize"):
        opts.interceptor.finalize(trace_id)
    return RunResult(trace_id, result or FinalResult(outcome="failed", reason="cancelled"), status, duration,
                     opts.recording.unconsumed() if opts.recording else [])
