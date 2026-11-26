"""Regression gate: paired comparison of a candidate benchmark run against a baseline run.

* Pairing unit is the independent TASK (sample_id). Multiple seeds of one task are averaged
  first and never counted as extra samples (IR-007).
* Thresholds live in a gates YAML frozen before formal runs; both runs must have been produced
  under the same gates hash, dataset version, seeds and sample limit (IR-019).
* An improvement is only claimed when the paired bootstrap 95% CI lower bound is > 0.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from ..config import PROJECT_ROOT
from .stats import mcnemar_exact, paired_bootstrap, percentile

GATES_PATH = PROJECT_ROOT / "experiments" / "gates.yaml"


def gates_hash(path: Path = GATES_PATH) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load_gates(path: Path = GATES_PATH) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _value(record: dict[str, Any], metric: str) -> float | None:
    if metric.startswith("attribution."):
        _, method, fld = metric.split(".")
        s = record["attribution"].get(method)
        if not s or not s.get("has_fault"):
            return None
        return float(s[fld])
    v = record["metrics"].get(metric)
    verdict = v["verdict"] if isinstance(v, dict) else v
    if verdict not in ("pass", "fail"):
        return None
    return 1.0 if verdict == "pass" else 0.0


def _per_task(run: dict[str, Any], fn) -> dict[str, float]:
    acc: dict[str, list[float]] = defaultdict(list)
    for r in run["samples"]:
        v = fn(r)
        if v is not None:
            acc[r["sample_id"]].append(v)
    return {k: sum(v) / len(v) for k, v in acc.items()}


def compare_runs(baseline: dict[str, Any], candidate: dict[str, Any], gates: dict[str, Any],
                 expected_gates_hash: str | None = None) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    fatal: list[str] = []
    bc, cc = baseline.get("config") or {}, candidate.get("config") or {}
    if baseline["dataset_version"] != candidate["dataset_version"]:
        fatal.append(f"dataset version differs: {baseline['dataset_version']} vs {candidate['dataset_version']}")
    if sorted(bc.get("seeds") or []) != sorted(cc.get("seeds") or []):
        fatal.append("seed sets differ")
    if bc.get("limit") != cc.get("limit"):
        fatal.append("sample limits differ")
    for name, cfg in (("baseline", bc), ("candidate", cc)):
        gh = cfg.get("gates_sha256")
        if expected_gates_hash and gh != expected_gates_hash:
            fatal.append(f"{name} was produced under different or unrecorded gate thresholds ({(gh or 'none')[:12]})")
    tasks_b = {r["sample_id"] for r in baseline["samples"]}
    tasks_c = {r["sample_id"] for r in candidate["samples"]}
    common_tasks = sorted(tasks_b & tasks_c)
    if len(common_tasks) < gates.get("min_paired_samples", 20):
        fatal.append(f"only {len(common_tasks)} paired independent tasks (< {gates.get('min_paired_samples', 20)})")
    for g in gates.get("metrics", []):
        metric = g["metric"]
        pb_, pc_ = _per_task(baseline, lambda r, m=metric: _value(r, m)), _per_task(candidate, lambda r, m=metric: _value(r, m))
        keys = sorted(set(pb_) & set(pc_))
        if not keys:
            checks.append({"metric": metric, "role": g["role"], "status": "NOT_APPLICABLE", "n": 0})
            continue
        a, b = [pb_[k] for k in keys], [pc_[k] for k in keys]
        pb = paired_bootstrap(a, b, seed=gates.get("bootstrap_seed", 11), n_boot=gates.get("n_boot", 2000))
        mc = mcnemar_exact([x >= 0.5 for x in a], [y >= 0.5 for y in b]) if not metric.endswith(".rr") else None
        max_drop = g.get("max_regression", 0.0)
        passed = pb["lo"] >= -max_drop if g["role"] in ("target", "non_target") else True
        checks.append({"metric": metric, "role": g["role"], "n": len(keys), "unit": "task",
                       "baseline_mean": sum(a) / len(a), "candidate_mean": sum(b) / len(b), "diff": pb, "mcnemar": mc,
                       "max_regression": max_drop, "status": "PASS" if passed else "FAIL",
                       "significant_improvement": pb["lo"] > 0 and (mc is None or mc["p_value"] < 0.05)})
    lat = gates.get("latency")
    if lat:
        bl = list(_per_task(baseline, lambda r: r["duration_ms"]).values())
        cl = list(_per_task(candidate, lambda r: r["duration_ms"]).values())
        bp, cp = percentile(bl, 0.95), percentile(cl, 0.95)
        ratio = (cp / bp) if bp else None
        checks.append({"metric": "latency_p95_ms", "role": "budget", "baseline": bp, "candidate": cp, "ratio": ratio,
                       "max_ratio": lat["max_p95_ratio"], "unit": "task (mean over seeds)",
                       "status": "PASS" if ratio is not None and ratio <= lat["max_p95_ratio"] else "FAIL"})
    cost = gates.get("cost")
    if cost:
        cb = _per_task(baseline, lambda r: r.get("cost"))
        ccst = _per_task(candidate, lambda r: r.get("cost"))
        keys = sorted(set(cb) & set(ccst))  # IR-019: only tasks where BOTH runs know the cost
        if not keys:
            checks.append({"metric": "cost", "role": "budget", "status": "NOT_APPLICABLE",
                           "reason": "cost unknown (no pricing configured) in at least one run"})
        else:
            sb, sc = sum(cb[k] for k in keys), sum(ccst[k] for k in keys)
            ratio = sc / sb if sb else None
            checks.append({"metric": "cost", "role": "budget", "n": len(keys), "baseline": sb, "candidate": sc,
                           "ratio": ratio, "status": "PASS" if ratio is not None and ratio <= cost["max_ratio"] else "FAIL"})
    failed = [c for c in checks if c["status"] == "FAIL"]
    return {
        "baseline": baseline["id"], "candidate": candidate["id"], "paired_tasks": len(common_tasks),
        "fatal": fatal, "checks": checks, "passed": not fatal and not failed,
        "claims": [c["metric"] for c in checks if c.get("significant_improvement")],
        "note": "Pairing unit = independent task (seeds averaged). Improvement claimed only if the paired bootstrap "
                "95% CI lower bound > 0 and exact McNemar p < 0.05 (binary metrics).",
    }
