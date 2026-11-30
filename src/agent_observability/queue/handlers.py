"""Built-in queue handlers.

``run_task``   one multi-agent task (payload: request, workflow, provider, seed, budget{llm_calls,tokens})
``benchmark``  legacy v1/v2 benchmark job (same parameters as POST /api/benchmarks)
``evaluate``   evaluate one trace (payload: trace_id, judge, judge_provider); rc.2: evaluation decoupled from the run
               and from the API request. ``run_task`` with ``evaluate_after: true`` enqueues it for its own trace.
``diag.*``     diagnostic handlers for recovery drills; registered only with MAO_ENABLE_DIAGNOSTIC_HANDLERS=1
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from ..context import AppContext
from ..providers.base import ModelProvider, ModelResponse
from .store import Claimed
from .worker import Control, PermanentError, RetryableError, SideEffectUnknown


class SpanLimitFailure(PermanentError):
    code = "span_limit_exceeded"


class BudgetedProvider:
    """Charges every model call against the work item's budget BEFORE calling the provider."""

    def __init__(self, inner: ModelProvider, ctl: Control):
        self.inner, self.ctl = inner, ctl
        self.name, self.model, self.is_mock = inner.name, inner.model, inner.is_mock

    async def complete(self, **kw: Any) -> ModelResponse:
        self.ctl.charge("llm_calls", 1)
        resp = await self.inner.complete(**kw)
        if resp.input_tokens is not None or resp.output_tokens is not None:
            self.ctl.charge("tokens", (resp.input_tokens or 0) + (resp.output_tokens or 0))
        return resp


def make_handlers(ctx: AppContext) -> dict[str, Any]:
    from ..providers import ProviderError, make_provider
    from ..runtime.contracts import TaskInput
    from ..runtime.runner import RunOptions, run_task

    async def h_run_task(item: Claimed, ctl: Control) -> dict[str, Any]:
        p = item.payload
        if not p.get("request"):
            raise PermanentError("payload.request is required")
        try:
            provider = make_provider(ctx.settings, p.get("provider", "mock"))
        except ProviderError as exc:
            raise PermanentError(str(exc)) from exc
        task = TaskInput(task_id=p.get("task_id") or f"wq-{item.id[:12]}", scenario_id=p.get("scenario_id", "queue"),
                         request=p["request"], workflow=p.get("workflow", "travel"))
        res = await run_task(ctx.tel, ctx.store, task, RunOptions(provider=BudgetedProvider(provider, ctl),
                                                                 seed=p.get("seed", 1),
                                                                 # D-050: which attempt produced this trace
                                                                 attributes={"work_item_id": item.id,
                                                                             "work_attempt": item.attempts,
                                                                             "fencing_token": item.fencing_token},
                                                                 tenant_id=item.tenant_key,
                                                                 project_id=p.get("project_id")))
        if res.result.reason and "BudgetExceeded" in res.result.reason:
            raise PermanentError(f"budget exhausted inside the run: {res.result.reason}")
        if res.result.reason and res.result.reason.startswith("span_limit_exceeded"):
            # D-067: a platform quota stopped the run -> the work item fails explicitly (not "succeeded" with a failed
            # trace); not retried, a re-run would hit the same limit. The (failed, persisted) trace id is kept.
            raise SpanLimitFailure(f"trace {res.trace_id}: {res.result.reason}"[:500])
        out = {"trace_id": res.trace_id, "status": res.status, "outcome": res.result.outcome, "usage": ctl.used}
        if p.get("evaluate_after"):
            # follow-up job, not inline: the run's lease is not held by evaluation work; the idempotency key keeps a
            # re-executed run (lease takeover) from enqueueing a second evaluation of the same trace
            from .store import QueueStore

            ev = await asyncio.to_thread(QueueStore(ctx.store).enqueue, "evaluate",
                                         {"trace_id": res.trace_id, "judge": bool(p.get("judge", False)),
                                          "judge_provider": p.get("judge_provider", "mock")},
                                         tenant_key=item.tenant_key, idempotency_key=f"evaluate-after:{res.trace_id}",
                                         actor=f"work:{item.id}")
            out["evaluation_work_id"] = ev["id"]
        return out

    async def h_evaluate(item: Claimed, ctl: Control) -> dict[str, Any]:
        from ..evaluation.engine import evaluate_trace, summarize
        from ..evaluation.judge import PlanQualityJudge
        from ..security.context import tenant_scope

        p = item.payload
        tid = p.get("trace_id")
        if not tid:
            raise PermanentError("payload.trace_id is required")
        with tenant_scope(item.tenant_key):  # RLS: the item's tenant only (a foreign trace is invisible -> permanent)
            t = await asyncio.to_thread(ctx.store.get_trace, tid)
            if not t or (t.get("tenant_id") or "default") != item.tenant_key:
                raise PermanentError("trace not found in this tenant")
            judges = []
            if p.get("judge"):
                try:
                    judges = [PlanQualityJudge(BudgetedProvider(make_provider(ctx.settings,
                                                                              p.get("judge_provider", "mock")), ctl))]
                except ProviderError as exc:
                    raise PermanentError(str(exc)) from exc
            res = await evaluate_trace(ctx.store, tid, p.get("expected"), judges=judges)
        external = t.get("scenario_id") == "external"  # OTLP-ingested: the platform cannot know when it is complete
        final = None if external else (t.get("status") in ("completed", "failed", "cancelled")
                                       and t.get("ended_at") is not None)
        out = {"trace_id": tid, "evaluation_run_id": res["evaluation_run_id"], "summary": summarize(res["results"]),
               "trace_status": t.get("status"), "trace_final": final}
        if external:  # review finding: say "unknown" instead of wrongly calling a finished external trace unfinished
            out["warning"] = ("external (OTLP) trace: completeness is unknown to the platform; spans exported later "
                              "are not included in this evaluation")
        elif not final:  # AGENTS.md 4.1: never evaluate an unfinished trace without saying so
            out["warning"] = "trace not finished: evaluation is provisional and based on a partial trace"
        return out

    async def h_benchmark(item: Claimed, ctl: Control) -> dict[str, Any]:
        from ..benchmark.gate import gates_hash
        from ..benchmark.runner import run_benchmark

        if not ctx.settings.allow_fault_injection:  # defence in depth (R3-003): never inject on a production worker
            raise PermanentError("benchmarks inject faults: disabled on this instance")
        p = item.payload
        provider = make_provider(ctx.settings, p["provider"])
        from ..security.context import tenant_scope

        async def bench() -> dict[str, Any]:
            with tenant_scope(item.tenant_key):  # RLS context inside the benchmark's own loop
                if p["split"].endswith("2"):
                    from ..benchmark.runner_v2 import run_v2

                    return await run_v2(ctx.store, ctx.gt_store, ctx.tel, split=p["split"], provider=provider,
                                        seed=(p.get("seeds") or [1])[0], name=p.get("name") or f"ui-{p['split']}",
                                        with_cf=p.get("counterfactual", False), limit=p.get("limit"), progress=False,
                                        tenant_id=item.tenant_key)
                return await run_benchmark(ctx.store, ctx.gt_store, ctx.tel, split=p["split"], provider=provider,
                                           seeds=p["seeds"], name=p.get("name") or f"ui-{p['split']}-{provider.name}",
                                           with_counterfactual=p.get("counterfactual", False), limit=p.get("limit"),
                                           gates_hash=gates_hash(), tenant_id=item.tenant_key)

        # ADR-003 §2.4: a benchmark (many runs + synchronous ground-truth writes) runs on its own thread with its own
        # event loop and TraceWriter, so the worker loop keeps heart-beating every other item it owns
        row = await asyncio.to_thread(asyncio.run, bench())
        ctx.store.set_benchmark_tenant(row["id"], item.tenant_key)
        return {"run_id": row["id"]}

    handlers: dict[str, Any] = {"run_task": h_run_task, "benchmark": h_benchmark, "evaluate": h_evaluate}
    if os.environ.get("MAO_ENABLE_DIAGNOSTIC_HANDLERS") == "1":
        handlers.update(diagnostic_handlers(ctx))
    return handlers


def diagnostic_handlers(ctx: AppContext) -> dict[str, Any]:
    """For recovery drills only. ``diag.sleep`` sleeps then records an idempotent side effect keyed by the item id,
    so duplicate executions are visible as idempotent hits rather than duplicate rows."""

    async def h_sleep(item: Claimed, ctl: Control) -> dict[str, Any]:
        await asyncio.sleep(float(item.payload.get("seconds", 1.0)))
        if item.payload.get("fail_times", 0) >= item.attempts:
            raise RetryableError(f"planned transient failure on attempt {item.attempts}")
        if item.payload.get("permanent"):
            raise PermanentError("planned permanent failure")
        if item.payload.get("unknown_side_effect"):
            raise SideEffectUnknown("downstream timed out after the request was sent")
        # synchronous store -> thread (never a synchronous statement on the worker's event loop)
        created = await asyncio.to_thread(ctx.store.put_side_effect,
                                          {"idempotency_key": f"diag:{item.id}", "trace_id": "diag",
                                           "tool": "diag.sleep", "request": {"item": item.id},
                                           "result": {"attempt": item.attempts}})
        return {"attempt": item.attempts, "side_effect_created": bool(created)}

    async def h_model(item: Claimed, ctl: Control) -> dict[str, Any]:
        """rc.2 P1: ``calls`` model calls through make_provider (i.e. through the model concurrency quota)."""
        from ..providers import make_provider

        provider = make_provider(ctx.settings, item.payload.get("provider", "openai_compatible"))
        n = 0
        for _ in range(int(item.payload.get("calls", 1))):
            await provider.complete(purpose="diag", system="diag", user=f"item {item.id}")
            n += 1
        return {"calls": n}

    async def h_spend(item: Claimed, ctl: Control) -> dict[str, Any]:
        for _ in range(int(item.payload.get("calls", 1))):
            ctl.charge("llm_calls", 1)
            await asyncio.sleep(0)
        return {"used": ctl.used}

    return {"diag.sleep": h_sleep, "diag.spend": h_spend, "diag.model": h_model}
