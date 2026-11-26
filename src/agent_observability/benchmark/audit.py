"""Data-isolation / leakage audit across dataset splits and code boundaries."""

from __future__ import annotations

import ast
import re
from itertools import combinations
from pathlib import Path
from typing import Any

from ..config import PROJECT_ROOT
from . import datasets

SPLITS = ["dev", "calibration", "test"]
FORBIDDEN_IN_ATTRIBUTION = ("ground_truth", "GroundTruthStore", "fault_injection", "injector", "faults.jsonl")
FAULT_KEYS = {"faults", "fault_type", "fault_id", "target_agent", "injected_span_ids", "root_span_id"}


def _norm(text: str) -> str:
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", text.lower())).strip()


def _shingles(text: str, n: int = 4) -> set[tuple[str, ...]]:
    w = _norm(text).split()
    return {tuple(w[i:i + n]) for i in range(max(len(w) - n + 1, 1))}


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _keys(obj: Any) -> set[str]:
    if isinstance(obj, dict):
        out = set(obj)
        for v in obj.values():
            out |= _keys(v)
        return out
    if isinstance(obj, list):
        out: set[str] = set()
        for v in obj:
            out |= _keys(v)
        return out
    return set()


def attribution_import_violations(root: Path | None = None) -> list[str]:
    root = root or (PROJECT_ROOT / "src" / "agent_observability" / "attribution")
    bad = []
    for py in root.rglob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [a.name for a in node.names]
            elif isinstance(node, ast.Name):
                names = [node.id]
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                names = [node.value]
            for n in names:
                if any(f in n for f in FORBIDDEN_IN_ATTRIBUTION):
                    bad.append(f"{py.name}:{getattr(node, 'lineno', '?')}: {n}")
    return bad


def run_audit(near_dup_threshold: float = 0.8) -> dict[str, Any]:
    data = {s: datasets.load_samples(s) for s in SPLITS}
    findings: list[dict[str, Any]] = []
    checks: dict[str, Any] = {}
    # 1. exact request overlap
    exact = []
    for a, b in combinations(SPLITS, 2):
        ra = {_norm(x["request"]) for x in data[a]}
        rb = {_norm(x["request"]) for x in data[b]}
        if ra & rb:
            exact.append({"splits": [a, b], "count": len(ra & rb)})
    checks["exact_request_overlap"] = exact
    # 2. near-duplicate requests between test and the other splits (4-gram Jaccard over number-masked text)
    near = []
    for other in ("dev", "calibration"):
        for t in data["test"]:
            st = _shingles(t["request"])
            for o in data[other]:
                j = _jaccard(st, _shingles(o["request"]))
                if j >= near_dup_threshold:
                    near.append({"test": t["sample_id"], "other": o["sample_id"], "jaccard": round(j, 3)})
    checks["near_duplicates_test_vs_other"] = near
    # 3. template and destination overlap with test
    tmpl = {s: {x["template_id"] for x in data[s]} for s in SPLITS}
    dests = {s: {x["expected"]["constraints"]["destination"] for x in data[s]} for s in SPLITS}
    checks["template_overlap_with_test"] = {s: sorted(tmpl[s] & tmpl["test"]) for s in ("dev", "calibration")}
    checks["destination_overlap_with_test"] = {s: sorted(dests[s] & dests["test"]) for s in ("dev", "calibration")}
    # 4. fault labels absent from evaluation inputs
    stress = datasets.load_samples("stress") if (datasets.dataset_dir("stress") / "samples.jsonl").exists() else []
    leaked = {s: sorted(_keys(data[s]) & FAULT_KEYS) for s in SPLITS}
    leaked["stress"] = sorted(_keys(stress) & FAULT_KEYS)
    checks["fault_keys_in_samples"] = leaked
    # 5. attribution code cannot reach ground truth
    checks["attribution_import_violations"] = attribution_import_violations()
    # 6. dataset versions
    checks["dataset_versions"] = {s: datasets.dataset_version(s) for s in SPLITS}
    if exact:
        findings.append({"severity": "high", "issue": "exact request overlap between splits"})
    if near:
        findings.append({"severity": "medium", "issue": f"{len(near)} near-duplicate test requests"})
    if any(checks["template_overlap_with_test"].values()):
        findings.append({"severity": "high", "issue": "test templates reused in other splits"})
    if any(checks["destination_overlap_with_test"].values()):
        findings.append({"severity": "medium", "issue": "test destinations reused in other splits"})
    if any(leaked.values()):
        findings.append({"severity": "high", "issue": "fault labels present in sample files"})
    if checks["attribution_import_violations"]:
        findings.append({"severity": "high", "issue": "attribution code references ground truth"})
    return {"passed": not any(f["severity"] == "high" for f in findings) and not findings, "findings": findings,
            "checks": checks,
            "limitations": ["The 'stress' split deliberately reuses the test world (cities/templates) and only varies "
                            "fault injection points; it is excluded from overlap checks.",
                            "Shared fixed catalog and shared origin cities across splits (by design: same world).",
                            "Synthetic template-generated requests; near-duplicate check is lexical only."]}
