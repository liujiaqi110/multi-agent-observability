"""Positive (planted leak) and negative controls for the v1.2 benchmark-v3 audit."""

from __future__ import annotations

from pathlib import Path

from agent_observability.benchmark.v3 import audit


def test_label_keys_planted_and_clean():
    clean = [{"sample_id": "s1", "request": "x", "expected": {"outcome": "reported"}}]
    leak = [{"sample_id": "s2", "request": "x", "category": "omission", "expected": {"outcome": "x"}},
            {"sample_id": "s3", "request": "x", "expected": {"outcome": "x", "roots": ["f1"]}}]
    assert audit.check_label_keys(clean) == []
    assert len(audit.check_label_keys(leak)) == 2


def test_label_words_in_requests():
    assert audit.check_label_words([{"sample_id": "a", "request": "Total revenue of Aurora Lamp in Q1"}]) == []
    hits = audit.check_label_words([{"sample_id": "b", "request": "the stale cache made this fail"},
                                    {"sample_id": "c", "request": "inject a fault here"}])
    assert len(hits) == 2


def test_entity_partition_and_foreign_mentions():
    assert audit.check_entity_partition({"dev3": {"row-1"}, "eval3": {"row-2"}}) == {}
    assert audit.check_entity_partition({"dev3": {"row-1", "x"}, "eval3": {"x"}}) == {"dev3~eval3": ["x"]}
    samples = {"dev3": [{"sample_id": "d", "request": "Revenue of Ridge Boots in Q1"}],
               "eval3": [{"sample_id": "e", "request": "Revenue of Cedar Desk"}]}
    names = {"dev3": {"Cedar Desk"}, "eval3": {"Ridge Boots"}}
    hits = audit.check_foreign_mentions(samples, names)
    assert sorted(h.split(":")[0] for h in hits) == ["d", "e"]
    # whole-word matching: "Sales" must not match "sales tax" (case-sensitive word boundary, v1.1 D-025 lesson)
    assert audit.check_foreign_mentions({"a": [{"sample_id": "x", "request": "add 8% sales tax"}]},
                                        {"a": set(), "b": {"Sales"}}) == []


def test_template_overlap_exact_and_near():
    r = audit.check_template_overlap({"a": ["Total {metric} of {product} in {period}."],
                                      "b": ["total {metric} of {product} in {period}.", "Something else entirely"]})
    assert len(r["exact"]) == 1
    r2 = audit.check_template_overlap({"a": ["What is the total revenue of the product in the region today"],
                                       "b": ["What is the total revenue of the product in the region now"]})
    assert r2["exact"] == [] and len(r2["near"]) == 1


def test_crossover():
    a = [{"request": "q1", "task_id": "t1"}]
    assert audit.check_crossover({"dev3": a, "eval3": [{"request": "q2", "task_id": "t2"}]}) == {}
    assert audit.check_crossover({"dev3": a, "eval3": [{"request": "q1", "task_id": "t9"}]}) == {"dev3~eval3": 1}


def test_generator_isolation_detects_planted_parser_use(tmp_path: Path):
    good = tmp_path / "good.py"
    good.write_text("from ..scenarios import data as da\nx = da.load_rows('A')\n", encoding="utf-8")
    bad1 = tmp_path / "bad1.py"
    bad1.write_text("from ..scenarios.data import parse_question\n", encoding="utf-8")
    bad2 = tmp_path / "bad2.py"
    bad2.write_text("from ...attribution import robust\n", encoding="utf-8")
    bad3 = tmp_path / "bad3.py"
    bad3.write_text("import x\ny = x.coverage('r', {})\n", encoding="utf-8")
    assert audit.check_generator_isolation([good]) == []
    assert len(audit.check_generator_isolation([bad1, bad2, bad3])) == 3


def test_attributor_same_source_detects_lookup(tmp_path: Path):
    bad = tmp_path / "m.py"
    bad.write_text("def f(spec, i):\n    return spec.lookup(i)\n", encoding="utf-8")
    good = tmp_path / "g.py"
    good.write_text("def f(facts, i):\n    return facts.get(i, 'x')\n", encoding="utf-8")
    assert audit.check_attributor_sources([good]) == []
    assert audit.check_attributor_sources([bad]) != []


def test_transitive_import_check_positive_and_negative():
    assert audit.check_transitive_imports("agent_observability.attribution.robust") == []
    # positive control: the benchmark runner necessarily loads the injector
    assert "agent_observability.fault_injection.injector" in \
        audit.check_transitive_imports("agent_observability.benchmark.v3.runner")


def test_trace_attribute_check():
    ok = [{"trace_id": "a", "scenario_id": "dataset:dev3", "attributes": {"split": "dev3", "runtime_config": {}}}]
    bad = [{"trace_id": "b", "scenario_id": "dataset:dev3", "attributes": {"sample_id": "dev3-data-001"}},
           {"trace_id": "c", "scenario_id": "omission-test", "attributes": {}}]
    assert audit.check_trace_attributes(ok) == []
    assert len(audit.check_trace_attributes(bad)) == 2


def test_repository_audit_passes_on_real_generator_and_attributor():
    r = audit.run_audit()
    for k in ("generator_isolation", "attributor_same_source_calls", "attributor_transitive_imports",
              "label_keys_in_samples", "task_crossover"):
        assert r["checks"][k] in ([], {}), (k, r["checks"][k])
    # known, documented finding (commit 9fa0fb2): the hard-coded unidentifiable-task mechanism occurs in both splits.
    # Any additional overlap is a new defect.
    assert set(r["checks"]["mechanism_overlap_dev_eval"]) <= {"wrong_fact|budget|get_budget|scale_number|remaining"}
