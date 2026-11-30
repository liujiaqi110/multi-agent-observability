"""rc.2 P5: soak-runner mechanics with a FAKE load module (no stack): segments are recorded, a resume after a gap is
recorded as an interruption (never as continuous), STOP stops safely and is consumed on resume, guards exit 3, and a
failing segment is a recorded fault exit. This is a self-test of the runner, not a soak result."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _runner():
    spec = importlib.util.spec_from_file_location("soak_runner", ROOT / "experiments" / "rc2" / "soak" / "soak_runner.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)  # type: ignore[union-attr]
    return m


class FakeLT(types.SimpleNamespace):
    def __init__(self, *, e5=0, stored_frac=1.0, fail=False):
        super().__init__(URL="http://fake", e5=e5, stored_frac=stored_frac, fail=fail, accepted=0)

    class Recorder:
        def __init__(self):
            self.otlp = [("a" * 32, 20)]
            self.work_ids = ["w1"]

    def sample_resources(self, stop, res):
        res.append({"cpu": 1})

    async def run_phase(self, c, rec, name, seconds, mult):
        if self.fail:
            raise RuntimeError("load generator failed")
        await asyncio.sleep(seconds)

    def summarize(self, rec):
        return {"soak": {"list_traces": {"sent": 1000, "5xx": self.e5, "p95_ms": 10}}}

    def psql(self, q):
        return "{}" if "json_object_agg" in q else str(int(20 * self.stored_frac))


def run(m, tmp, lt, **kw):
    m.load_loadtest = lambda: lt

    async def ready(_url):
        return True

    m.ready = ready
    a = types.SimpleNamespace(out=str(tmp), hours=kw.get("hours", 0.3 / 3600 * 3), segment_minutes=0.3 / 60,
                              max_5xx_rate=0.001, min_completeness=0.999, min_free_gb=0.0, max_unready_s=5)
    return asyncio.run(m.main_async(a))


def state(tmp):
    return json.loads((Path(tmp) / "state.json").read_text(encoding="utf-8"))


def test_segments_are_recorded_and_completion_is_continuous(tmp_path):
    m = _runner()
    assert run(m, tmp_path, FakeLT()) == 0
    st = state(tmp_path)
    segs = (tmp_path / "segments.ndjson").read_text(encoding="utf-8").splitlines()
    assert st["stopped_reason"] == "completed" and st["continuous"] is True
    assert st["segments"] == len(segs) >= 1 and json.loads(segs[0])["completeness"] == 1.0
    assert st["accumulated_s"] >= st["target_hours"] * 3600  # wall time actually run, not segment count x length


def test_resume_after_a_gap_is_an_interruption_and_stop_is_consumed(tmp_path):
    m = _runner()
    (tmp_path / "STOP").write_text("", encoding="utf-8")
    assert run(m, tmp_path, FakeLT()) == 0  # STOP present at start: consumed, run proceeds
    assert not (tmp_path / "STOP").exists() and list(tmp_path.glob("STOP.consumed-*"))
    st = state(tmp_path)
    st["last_end"] -= 3600  # pretend the previous run ended an hour ago
    st["target_hours"] = st["accumulated_s"] / 3600 + 0.3 / 3600
    (tmp_path / "state.json").write_text(json.dumps(st), encoding="utf-8")
    assert run(m, tmp_path, FakeLT(), hours=st["target_hours"]) == 0
    st2 = state(tmp_path)
    assert st2["interruptions"] and st2["interruptions"][0]["gap_s"] >= 3600
    assert st2["continuous"] is False  # never reported as continuous


@pytest.mark.parametrize(("lt", "guard"), [(FakeLT(e5=5), "5xx_rate"), (FakeLT(stored_frac=0.5), "completeness"),
                                           (FakeLT(fail=True), "segment_error")])
def test_guards_and_faults_exit_3_with_state(tmp_path, lt, guard):
    m = _runner()
    assert run(m, tmp_path, lt) == 3
    st = state(tmp_path)
    assert guard in st["stopped_reason"] and st["guard_trips"]


def test_d074_a_short_gap_and_any_restart_are_not_continuous(tmp_path):
    m = _runner()
    assert run(m, tmp_path, FakeLT()) == 0
    st = state(tmp_path)
    st["last_end"] -= 20  # a 20 s pause between two runs (the real-stack self-test case)
    (tmp_path / "state.json").write_text(json.dumps(st), encoding="utf-8")
    assert run(m, tmp_path, FakeLT(), hours=st["accumulated_s"] / 3600 + 0.3 / 3600) == 0
    st2 = state(tmp_path)
    assert st2["resumes"] and st2["interruptions"] and st2["interruptions"][0]["gap_s"] >= 20
    assert st2["continuous"] is False
