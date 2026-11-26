"""Label isolation: attribution never sees ground truth; samples carry no fault labels; no span markers."""

from __future__ import annotations

import json

from agent_observability.benchmark import datasets
from agent_observability.benchmark.audit import FAULT_KEYS, _keys, attribution_import_violations, run_audit
from agent_observability.fault_injection.injector import FaultInjector, FaultSpec
from agent_observability.runtime.contracts import TaskInput
from agent_observability.runtime.runner import RunOptions, run_task


def test_attribution_has_no_ground_truth_imports():
    assert attribution_import_violations() == []


def test_audit_detects_planted_violation(tmp_path):
    (tmp_path / "bad.py").write_text("from ..storage.store import GroundTruthStore\n", encoding="utf-8")
    assert attribution_import_violations(tmp_path)


def test_samples_have_no_fault_keys():
    for split in ("dev", "calibration", "test"):
        assert not (_keys(datasets.load_samples(split)) & FAULT_KEYS)


def test_full_audit_passes():
    assert run_audit()["passed"]


async def test_injected_faults_leave_no_markers_in_traces(ctx, mock):
    plans = datasets.load_fault_plans("dev")
    for sample in datasets.load_samples("dev"):
        specs = [FaultSpec.from_dict(f) for f in plans[sample["sample_id"]]]
        if not specs:
            continue
        inj = FaultInjector(specs, seed=3, gt_store=ctx.gt_store)
        res = await run_task(ctx.tel, ctx.store, TaskInput(task_id=sample["sample_id"], request=sample["request"]),
                             RunOptions(provider=mock, interceptor=inj))
        blob = json.dumps({"t": ctx.store.get_trace(res.trace_id), "s": ctx.store.get_spans(res.trace_id),
                           "e": ctx.store.get_events(res.trace_id), "m": ctx.store.get_messages(res.trace_id)},
                          default=str).lower()
        for marker in ("fault", "inject", "ground_truth"):
            assert marker not in blob, (sample["sample_id"], marker)
        assert ctx.gt_store.get(res.trace_id), "ground truth must be written to the isolated store"
