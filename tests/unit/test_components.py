"""Unit tests: tools, mock provider, JSON parsing, stats, calibration, injector, gate."""

from __future__ import annotations

import pytest

from agent_observability.benchmark import datasets
from agent_observability.benchmark.gate import compare_runs
from agent_observability.benchmark.stats import bootstrap_ci, mcnemar_exact, paired_bootstrap, percentile
from agent_observability.evaluation.calibration import cohen_kappa, weighted_kappa
from agent_observability.providers.mock import parse_request
from agent_observability.runtime.contracts import Constraints
from agent_observability.runtime.llm import parse_json
from agent_observability.tools import travel
from agent_observability.utils import MAX_PAYLOAD_CHARS, safe_payload


def test_calc_budget_and_validation():
    b = travel.calc_budget(300, 2, 100, 3, 1, [10, 0], 35)
    assert b == {"flights": 600, "lodging": 300, "activities": 20, "food": 280, "total": 1200}
    with pytest.raises(travel.ToolArgumentError):
        travel.calc_budget(300, 2, 100, -1, 1, [], 35)
    with pytest.raises(travel.ToolArgumentError):
        travel.search_hotels("Kyoto", min_stars=9)


def test_search_is_deterministic_and_sorted():
    a = travel.search_hotels("kyoto", min_stars=3)["hotels"]
    assert a == travel.search_hotels("Kyoto", min_stars=3)["hotels"]
    assert [h["price_per_night"] for h in a] == sorted(h["price_per_night"] for h in a)
    assert travel.search_hotels("Reykjavik")["hotels"] == []
    assert travel.search_flights("London", "Ushuaia")["flights"] == []


def test_verify_fact():
    h = travel.search_hotels("Paris")["hotels"][0]
    assert travel.verify_fact("hotel", h["id"])["record"] == h
    assert travel.verify_fact("flight", "nope")["found"] is False


def test_mock_parser_dev_templates():
    for s in datasets.load_samples("dev"):
        got = parse_request(s["request"])
        exp = s["expected"]["constraints"]
        for k in ("origin", "destination", "days", "budget"):
            e = exp[k]
            g = got[k]
            assert (g is None) == (e is None), (s["sample_id"], k, g, e)
            if e is not None:
                assert str(g).lower() == str(e if k != "budget" else int(e)).lower(), (s["sample_id"], k)


def test_constraints_missing():
    assert Constraints(destination="Kyoto").missing() == ["origin", "days", "budget"]


def test_parse_json_variants():
    assert parse_json('{"a": 1}') == ({"a": 1}, "ok")
    assert parse_json('Sure: {"a": 1} done')[1] == "ok_extracted"
    assert parse_json("```json\n{\"a\": 2}\n```")[0] == {"a": 2}
    assert parse_json("no json") == (None, "invalid_json")
    assert parse_json("[1]") == (None, "not_an_object")


def test_payload_truncation():
    out = safe_payload({"x": "y" * (MAX_PAYLOAD_CHARS + 10)})
    assert out["_truncated"] is True


def test_stats():
    ci = bootstrap_ci([1.0] * 10)
    assert ci["mean"] == ci["lo"] == ci["hi"] == 1.0
    assert bootstrap_ci([0, 1] * 20, seed=1) == bootstrap_ci([0, 1] * 20, seed=1)
    pb = paired_bootstrap([0] * 30, [1] * 30)
    assert pb["lo"] == 1.0
    assert mcnemar_exact([False] * 10, [True] * 10)["p_value"] < 0.01
    assert mcnemar_exact([True, False], [True, False])["p_value"] == 1.0
    assert percentile([1, 2, 3, 4], 0.5) == 2.5


def test_kappa_known_values():
    # classic example: po=0.7, pe=0.5 -> kappa 0.4
    a = ["y"] * 25 + ["y"] * 25 + ["n"] * 25 + ["n"] * 25
    b = ["y"] * 25 + ["n"] * 25 + ["y"] * 5 + ["n"] * 45
    k = cohen_kappa(a, b)
    po = (25 + 45) / 100
    pe = 0.5 * 0.3 + 0.5 * 0.7
    assert abs(k - (po - pe) / (1 - pe)) < 1e-9
    assert cohen_kappa([], []) is None
    assert cohen_kappa(["y", "y"], ["y", "y"]) is None
    assert weighted_kappa([0, 1, 2], [0, 1, 2], 3) == 1.0


def _run(id_, version, samples, seeds=(1,)):
    return {"id": id_, "dataset_version": version, "config": {"seeds": list(seeds)}, "samples": samples}


def _rec(i, success, top1=True):
    return {"sample_id": f"s{i}", "seed": 1, "duration_ms": 10.0, "cost": None,
            "metrics": {"task_success": {"verdict": "pass" if success else "fail"}},
            "attribution": {"graph": {"has_fault": True, "top1": top1, "rr": 1.0 if top1 else 0.0}}}


GATES = {"min_paired_samples": 20, "metrics": [{"metric": "task_success", "role": "non_target", "max_regression": 0.05},
                                               {"metric": "attribution.graph.top1", "role": "target",
                                                "max_regression": 0.05}],
         "latency": {"max_p95_ratio": 1.5}, "cost": {"max_ratio": 1.2}}


def test_gate_detects_regression_and_refuses_mismatch():
    base = _run("a", "v1", [_rec(i, True) for i in range(30)])
    same = _run("b", "v1", [_rec(i, True) for i in range(30)])
    worse = _run("c", "v1", [_rec(i, i % 3 != 0) for i in range(30)])
    ok = compare_runs(base, same, GATES)
    assert ok["passed"] and ok["claims"] == []  # no improvement claimed for identical runs
    bad = compare_runs(base, worse, GATES)
    assert not bad["passed"]
    assert any(c["metric"] == "task_success" and c["status"] == "FAIL" for c in bad["checks"])
    mismatch = compare_runs(base, _run("d", "v2", base["samples"]), GATES)
    assert not mismatch["passed"] and mismatch["fatal"]
    small = compare_runs(_run("e", "v1", base["samples"][:5]), _run("f", "v1", base["samples"][:5]), GATES)
    assert not small["passed"]


def test_gate_claims_improvement_only_with_ci():
    base = _run("a", "v1", [_rec(i, i % 2 == 0) for i in range(40)])
    better = _run("b", "v1", [_rec(i, True) for i in range(40)])
    res = compare_runs(base, better, GATES)
    assert "task_success" in res["claims"]
    one_flip = _run("c", "v1", [_rec(i, i % 2 == 0 or i == 1) for i in range(40)])
    assert "task_success" not in compare_runs(base, one_flip, GATES)["claims"]
