"""Regression gate: paired comparison of a candidate benchmark run against a baseline run.

Thresholds live in ``experiments/gates.yaml`` and are frozen before formal test runs
(its sha256 is recorded in every benchmark run config). The gate refuses to compare
runs on different dataset versions or seeds, and never reports an "improvement" unless
the paired bootstrap CI lower bound is above zero.
"""

from __future__ import annotations

import hashlib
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


def _binary(record: dict[str, Any], metric: str) -> float | None:
    if metric.startswith("attribution."):
        _, method, field = metric.split(".")
        s = record["attribution"].get(method)
        if not s or not s.get("has_fault"):
            return None
        return float(s[field]) if field != "rr" else float(s["rr"])
    v = record["metrics"].get(metric)
    if not v or v["verdict"] not in ("pass", "fail"):
        return None
    return 1.0 if v["verdict"] == "pass" else 0.0


def compare_runs(baseline: dict[str, Any], candidate: dict[str, Any], gates: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    fatal: list[str] = []
    if baseline["dataset_version"] != candidate["dataset_version"]:
        fatal.append(f"dataset version differs: {baseline['dataset_version']} vs {candidate['dataset_version']}")
    if sorted(baseline["config"]["seeds"]) != sorted(candidate["config"]["seeds"]):
        fatal.append("seed sets differ")
    key = lambda r: (r["sample_id"], r["seed"])  # noqa: E731
    bmap = {key(r): r for r in baseline["samples"]}
    cmap = {key(r): r for r in candidate["samples"]}
    common = sorted(set(bmap) & set(cmap))
    if len(common) < gates.get("min_paired_samples", 20):
        fatal.append(f"only {len(common)} paired samples (< {gates.get('min_paired_samples', 20)})")
    for g in gates.get("metrics", []):
        metric = g["metric"]
        pairs = [(bmap[k], cmap[k]) for k in common]
        vals = [(_binary(b, metric), _binary(c, metric)) for b, c in pairs]
        vals = [(a, b) for a, b in vals if a is not None and b is not None]
        if not vals:
            checks.append({"metric": metric, "role": g["role"], "status": "NOT_APPLICABLE", "n": 0})
            continue
        a, b = [x for x, _ in vals], [y for _, y in vals]
        pb = paired_bootstrap(a, b, seed=gates.get("bootstrap_seed", 11), n_boot=gates.get("n_boot", 2000))
        mc = mcnemar_exact([x >= 0.5 for x in a], [y >= 0.5 for y in b]) if metric.split(".")[-1] != "rr" else None
        max_drop = g.get("max_regression", 0.0)
        passed = pb["lo"] >= -max_drop if g["role"] in ("target", "non_target") else True
        improvement = pb["lo"] > 0
        checks.append({"metric": metric, "role": g["role"], "n": len(vals), "baseline_mean": sum(a) / len(a),
                       "candidate_mean": sum(b) / len(b), "diff": pb, "mcnemar": mc, "max_regression": max_drop,
                       "status": "PASS" if passed else "FAIL",
                       "significant_improvement": improvement})
    lat = gates.get("latency")
    if lat:
        bl = [bmap[k]["duration_ms"] for k in common]
        cl = [cmap[k]["duration_ms"] for k in common]
        bp, cp = percentile(bl, 0.95), percentile(cl, 0.95)
        ratio = (cp / bp) if bp else None
        checks.append({"metric": "latency_p95_ms", "role": "budget", "baseline": bp, "candidate": cp, "ratio": ratio,
                       "max_ratio": lat["max_p95_ratio"],
                       "status": "PASS" if ratio is not None and ratio <= lat["max_p95_ratio"] else "FAIL"})
    cost = gates.get("cost")
    if cost:
        bc = [bmap[k]["cost"] for k in common if bmap[k]["cost"] is not None]
        cc = [cmap[k]["cost"] for k in common if cmap[k]["cost"] is not None]
        if not bc or not cc:
            checks.append({"metric": "cost", "role": "budget", "status": "NOT_APPLICABLE",
                           "reason": "cost unknown (no pricing configured) in at least one run"})
        else:
            ratio = sum(cc) / sum(bc) if sum(bc) else None
            checks.append({"metric": "cost", "role": "budget", "baseline": sum(bc), "candidate": sum(cc), "ratio": ratio,
                           "status": "PASS" if ratio is not None and ratio <= cost["max_ratio"] else "FAIL"})
    failed = [c for c in checks if c["status"] == "FAIL"]
    return {
        "baseline": baseline["id"], "candidate": candidate["id"], "paired_samples": len(common),
        "fatal": fatal, "checks": checks,
        "passed": not fatal and not failed,
        "claims": [c["metric"] for c in checks if c.get("significant_improvement")],
        "note": "An improvement is only claimed when the paired bootstrap 95% CI lower bound is > 0.",
    }
