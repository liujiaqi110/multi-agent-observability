"""Three explicitly different replay modes + counterfactual verification.

* ``event``      read-only: re-emits the stored spans/events in order. Nothing is executed.
* ``recorded``   re-runs the agent logic but serves EVERY tool / model / message output from
                 the recording (strict). No model call, no tool call, no side effect.
* ``reexecute``  real re-execution with live tools/model (optionally resuming from a
                 checkpoint). Side-effecting tools are protected by idempotency keys.
* ``counterfactual``  intervene on one span (force it live), replay the rest when inputs
                 are unchanged and re-execute what diverges. This IS real re-execution of the
                 affected calls; it is reported as such.
"""

from __future__ import annotations

from typing import Any

from ..providers.base import ModelProvider, ModelResponse
from ..runtime.contracts import TaskInput
from ..runtime.orchestrator import RuntimeConfig
from ..runtime.runner import RunOptions, run_task
from ..storage.aio_runtime import ThreadedStore
from ..storage.store import Store
from ..telemetry.core import Telemetry
from ..tools.executor import Recording
from ..utils import new_id, stable_hash


class NoModelProvider:
    """Provider used in strict recorded replay: any call is a bug (would be an external call)."""

    name = "replay-recorded"
    model = "none"
    is_mock = True

    async def complete(self, **_: Any) -> ModelResponse:  # pragma: no cover - must never run
        raise RuntimeError("recorded replay attempted a live model call")


def event_replay(store: Store, trace_id: str) -> dict[str, Any]:
    trace = store.get_trace(trace_id)
    if trace is None:
        raise KeyError(trace_id)
    spans = store.get_spans(trace_id)
    events = store.get_events(trace_id)
    t0 = trace["start_ns"]
    steps: list[dict[str, Any]] = []
    for s in spans:
        steps.append({"ts_ns": s["start_ns"], "order": 0, "kind": "span.start", "span_id": s["span_id"],
                      "agent_id": s["agent_id"], "operation": s["operation"], "span_kind": s["span_kind"]})
        if s["end_ns"]:
            steps.append({"ts_ns": s["end_ns"], "order": 2, "kind": "span.end", "span_id": s["span_id"],
                          "agent_id": s["agent_id"], "operation": s["operation"], "span_kind": s["span_kind"],
                          "status": s["status"], "error_type": s["error_type"]})
    agent_of = {s["span_id"]: s["agent_id"] for s in spans}
    for e in events:
        steps.append({"ts_ns": e["ts_ns"], "order": 1, "kind": "event", "span_id": e["span_id"],
                      "agent_id": agent_of.get(e["span_id"]), "event_type": e["event_type"], "sequence": e["sequence"],
                      "attributes": e["attributes"]})
    steps.sort(key=lambda x: (x["ts_ns"], x["order"], x.get("sequence") or 0))
    for i, st in enumerate(steps):
        st["step"] = i + 1
        st["t_ms"] = round((st["ts_ns"] - t0) / 1e6, 3)
    return {"mode": "event", "trace_id": trace_id, "executes_anything": False, "steps": steps}


def _task_of(trace: dict[str, Any]) -> TaskInput:
    return TaskInput.model_validate(trace["input"])


def _cfg_of(trace: dict[str, Any]) -> RuntimeConfig:
    cfg = ((trace.get("attributes") or {}).get("runtime_config") or {})
    return RuntimeConfig(**{k: v for k, v in cfg.items() if k in RuntimeConfig.__dataclass_fields__})


def _fingerprint(output: dict[str, Any] | None) -> str:
    out = dict(output or {})
    plan = dict(out.get("plan") or {})
    plan.pop("summary", None)  # free text excluded from structural comparison
    out["plan"] = plan or None
    hold = dict(out.get("hold") or {})
    hold.pop("created_at", None)
    hold.pop("deduplicated", None)
    out["hold"] = hold or None
    return stable_hash(out)


async def _symptoms(ts, trace_id: str) -> dict[str, Any]:
    spans = await ts.get_spans(trace_id)
    events = await ts.get_events(trace_id)
    t = (await ts.get_trace(trace_id)) or {}
    return {
        "error_spans": sum(1 for s in spans if s["status"] == "error" and s["span_kind"] != "run"),
        "fact_mismatch": sum(1 for e in events if e["event_type"] == "fact.mismatch"),
        "validation_failed": sum(1 for e in events if e["event_type"] == "validation.failed"),
        "retries": sum(1 for e in events if e["event_type"] == "retry"),
        "status": t.get("status"),
        "outcome": t.get("outcome"),
        "iterations": (t.get("output") or {}).get("iterations"),
    }


def _owner(src: dict[str, Any]) -> dict[str, Any]:
    """D-054: a replay belongs to the source trace's tenant/project (it used to be written to tenant 'default';
    PostgreSQL RLS refused the row, so replay failed with a 500 in production)."""
    return {"tenant_id": src.get("tenant_id") or "default", "project_id": src.get("project_id")}


async def recorded_replay(tel: Telemetry, store: Store, trace_id: str) -> dict[str, Any]:
    ts = ThreadedStore(store)  # ADR-003: synchronous store I/O off the event loop
    src = await ts.get_trace(trace_id)
    if src is None:
        raise KeyError(trace_id)
    rec = Recording.from_spans(await ts.get_spans(trace_id), mode="strict")
    side_effects_before = await ts.count_side_effects()
    res = await run_task(tel, store, _task_of(src), RunOptions(
        provider=NoModelProvider(), config=_cfg_of(src), seed=src.get("seed"), recording=rec,
        replay_of=trace_id, replay_mode="recorded", **_owner(src)))
    new = await ts.get_trace(res.trace_id) or {}
    result = {
        "mode": "recorded", "source_trace_id": trace_id, "new_trace_id": res.trace_id,
        "live_calls": 0, "external_side_effects": await ts.count_side_effects() - side_effects_before,
        "source_outcome": src.get("outcome"), "replay_outcome": new.get("outcome"),
        "outputs_equal": _fingerprint(src.get("output")) == _fingerprint(new.get("output")),
        "unconsumed_recorded_calls": res.unconsumed_recorded,
        "divergence": (f"ReplayDivergence: {rec.divergences[0]}" if rec.divergences else None) or new.get("error") or next(
            (r for r in [(new.get("output") or {}).get("reason") or ""] if "ReplayDivergence" in r), None),
    }
    await ts.insert_replay({"id": new_id(), "source_trace_id": trace_id, "mode": "recorded", "new_trace_id": res.trace_id,
                         "result": result})
    return result


async def reexecute(tel: Telemetry, store: Store, trace_id: str, provider: ModelProvider,
                    checkpoint_id: str | None = None) -> dict[str, Any]:
    ts = ThreadedStore(store)  # ADR-003: synchronous store I/O off the event loop
    src = await ts.get_trace(trace_id)
    if src is None:
        raise KeyError(trace_id)
    resume = None
    if checkpoint_id:
        cp = next((c for c in await ts.get_checkpoints(trace_id) if c["checkpoint_id"] == checkpoint_id), None)
        if cp is None:
            raise KeyError(f"checkpoint {checkpoint_id}")
        from ..runtime.orchestrator import RESUMABLE_CHECKPOINT_VERSIONS

        ver = cp.get("schema_version") or 1
        if ver not in RESUMABLE_CHECKPOINT_VERSIONS:
            raise ValueError(f"checkpoint_incompatible: schema_version {ver} not in {sorted(RESUMABLE_CHECKPOINT_VERSIONS)}")
        if cp["stage"] not in ("parse", "research"):
            raise ValueError("resume is supported from 'parse' or 'research' checkpoints")
        resume = {"stage": cp["stage"], "iteration": cp["iteration"], "state": cp["state"], "checkpoint_id": checkpoint_id}
    side_effects_before = await ts.count_side_effects()
    res = await run_task(tel, store, _task_of(src), RunOptions(
        provider=provider, config=_cfg_of(src), seed=src.get("seed"), replay_of=trace_id,
        replay_mode="reexecute" + ("_from_checkpoint" if resume else ""), resume=resume, **_owner(src)))
    new = await ts.get_trace(res.trace_id) or {}
    hold = (new.get("output") or {}).get("hold") or {}
    result = {
        "mode": "reexecute", "source_trace_id": trace_id, "new_trace_id": res.trace_id, "from_checkpoint": checkpoint_id,
        "real_reexecution": True, "provider": provider.name, "model": provider.model,
        "source_outcome": src.get("outcome"), "replay_outcome": new.get("outcome"),
        "outputs_equal": _fingerprint(src.get("output")) == _fingerprint(new.get("output")),
        "new_side_effects": await ts.count_side_effects() - side_effects_before,
        "hold_deduplicated": hold.get("deduplicated"),
        "source_symptoms": await _symptoms(ts, trace_id), "replay_symptoms": await _symptoms(ts, res.trace_id),
    }
    await ts.insert_replay({"id": new_id(), "source_trace_id": trace_id, "mode": "reexecute", "new_trace_id": res.trace_id,
                         "from_checkpoint": checkpoint_id, "result": result})
    return result


def _symptom_total(sym: dict[str, Any]) -> int:
    return sym["error_spans"] + sym["fact_mismatch"] + sym["validation_failed"]


async def counterfactual(tel: Telemetry, store: Store, trace_id: str, span_id: str, provider: ModelProvider,
                         persist: bool = True, environment: Any = None) -> dict[str, Any]:
    ts = ThreadedStore(store)  # ADR-003: synchronous store I/O off the event loop
    """``environment`` = interceptor modelling conditions that persist in the world (e.g. a permanently
    broken tool). Without it the counterfactual assumes every fault was transient (IR-001)."""
    """Intervene on ``span_id`` (re-execute it live) and check whether the symptoms disappear."""
    src = await ts.get_trace(trace_id)
    spans = await ts.get_spans(trace_id)
    target = next((s for s in spans if s["span_id"] == span_id), None)
    if src is None or target is None:
        raise KeyError(span_id)
    if not target.get("call_key"):
        return {"mode": "counterfactual", "span_id": span_id, "applicable": False,
                "reason": "span has no replayable call (agent/run span)"}
    rec = Recording.from_spans(spans, mode="counterfactual", forced={target["call_key"]})
    res = await run_task(tel, store, _task_of(src), RunOptions(
        provider=provider, config=_cfg_of(src), seed=src.get("seed"), recording=rec, replay_of=trace_id,
        replay_mode="counterfactual", interceptor=environment, **_owner(src)))
    before, after = await _symptoms(ts, trace_id), await _symptoms(ts, res.trace_id)
    improved = _symptom_total(after) < _symptom_total(before) or (
        before["status"] == "failed" and after["status"] != "failed")
    resolved = _symptom_total(after) == 0 and after["status"] != "failed"
    result = {"mode": "counterfactual", "applicable": True, "real_reexecution": True, "span_id": span_id,
              "call_key": target["call_key"], "new_trace_id": res.trace_id, "live_calls": rec.live_keys,
              "before": before, "after": after, "symptoms_improved": improved, "symptoms_resolved": resolved,
              "provider": provider.name}
    if persist:
        await ts.insert_replay({"id": new_id(), "source_trace_id": trace_id, "mode": "counterfactual",
                             "new_trace_id": res.trace_id, "result": result})
    return result
