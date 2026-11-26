"""Benchmark v3 statistics: metric aggregation, paired cluster bootstrap, McNemar, Holm, power.

Cluster unit = request template (``template_id``); bootstrap resamples whole clusters with replacement.
"""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from collections.abc import Callable
from typing import Any


def wilson(k: int, n: int, z: float = 1.959964) -> list[float]:
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [max(0.0, c - h), min(1.0, c + h)]


def mcnemar_exact(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def usable(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in records if r["gt"]["task_class"] != "unstable"]


def pop(records, cls: str, identifiable: bool | None = None):
    out = [r for r in usable(records) if r["gt"]["task_class"] == cls]
    if identifiable is not None:
        out = [r for r in out if r["gt"]["designed_identifiable"] == identifiable]
    return out


def mean(xs) -> float | None:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


def summarize(records: list[dict[str, Any]], m: str) -> dict[str, Any]:
    fa = [r for r in pop(records, "faulty", True) if r["scores"].get(m)]
    fa_all = [r for r in pop(records, "faulty") if r["scores"].get(m)]
    un = [r for r in pop(records, "faulty", False) if r["scores"].get(m)]
    cl = [r for r in pop(records, "clean") if r["scores"].get(m)]
    nf = [r for r in pop(records, "nonfatal") if r["scores"].get(m)]
    s = lambda r: r["scores"][m]  # noqa: E731
    claims = [r for r in fa if s(r)["claim"]]
    att = [r for r in fa if s(r)["status"] == "ATTRIBUTED"]
    n_pred = sum(s(r)["n_pred"] for r in fa)
    env = [r for r in fa if s(r)["gt_top_origin"] == "environment"]
    k1 = sum(s(r)["hit1"] for r in fa)
    return {
        "n_faulty_identifiable": len(fa), "n_faulty_all": len(fa_all), "n_unidentifiable": len(un),
        "n_clean": len(cl), "n_nonfatal": len(nf),
        "top1": mean(s(r)["hit1"] for r in fa), "top1_wilson": wilson(k1, len(fa)) if fa else None,
        "top1_all_faulty": mean(s(r)["hit1"] for r in fa_all),
        "top3": mean(s(r)["top3"] for r in fa), "mrr": mean(s(r)["rr"] for r in fa),
        "rc_precision": (sum(s(r)["pred_hits"] for r in fa) / n_pred) if n_pred else None,
        "rc_recall": mean(s(r)["recall"] for r in fa),
        "abstention_rate": mean(s(r)["abstain"] for r in fa), "coverage": mean(s(r)["claim"] for r in fa),
        "selective_risk": (1 - sum(s(r)["hit1"] for r in att) / len(att)) if att else None,
        "effective_coverage": (sum(s(r)["hit1"] for r in claims) / len(fa)) if fa else None,
        "clean_fpr": mean(s(r)["fp"] for r in cl),
        "nonfatal_misattribution": mean(s(r)["misattr"] for r in nf),
        "nonfatal_localised": mean(s(r)["localised"] for r in nf),
        "env_root_top1": mean(s(r)["hit1"] for r in env), "n_env_root": len(env),
        "class_accuracy": mean(s(r)["top_class"] == s(r)["gt_top_class"] for r in claims) if claims else None,
        "unidentifiable_confident_error": mean(s(r)["status"] == "ATTRIBUTED" and not s(r)["hit1"] for r in un),
        "unidentifiable_abstain": mean(s(r)["abstain"] for r in un),
    }


def confusion(records, m: str) -> dict[str, dict[str, int]]:
    out: dict[str, Counter] = defaultdict(Counter)
    for r in pop(records, "faulty"):
        sc = r["scores"].get(m)
        if not sc:
            continue
        row = f"{sc['gt_top_origin']}:{sc['gt_top_class']}"
        col = sc["top_class"] if sc["claim"] else f"({sc['status']})"
        out[row][col] += 1
    return {k: dict(v) for k, v in sorted(out.items())}


def coverage_risk(records, m: str, steps: int = 11) -> list[dict[str, Any]]:
    fa = [r for r in pop(records, "faulty", True) if r["scores"].get(m)]
    rows = []
    for i in range(steps):
        t = i / (steps - 1)
        cov = [r for r in fa if r["scores"][m]["status"] == "ATTRIBUTED" and (r["scores"][m]["confidence"] or 0) >= t]
        rows.append({"threshold": round(t, 2), "coverage": len(cov) / len(fa) if fa else None,
                     "risk": (1 - sum(r["scores"][m]["hit1"] for r in cov) / len(cov)) if cov else None})
    return rows


def calibration(records, m: str, bins: int = 5) -> dict[str, Any]:
    fa = [r for r in pop(records, "faulty", True) if r["scores"].get(m) and r["scores"][m]["status"] == "ATTRIBUTED"]
    out, ece = [], 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        xs = [r for r in fa if lo <= (r["scores"][m]["confidence"] or 0) < hi or (b == bins - 1 and r["scores"][m]["confidence"] == 1)]
        if xs:
            acc = mean(r["scores"][m]["hit1"] for r in xs)
            conf = mean(r["scores"][m]["confidence"] for r in xs)
            ece += len(xs) / len(fa) * abs(acc - conf)
            out.append({"bin": f"[{lo:.1f},{hi:.1f})", "n": len(xs), "accuracy": acc, "mean_confidence": conf})
    return {"bins": out, "ece": ece if fa else None}


def paired_cluster_bootstrap(rows: list[dict[str, Any]], a: Callable[[dict], float], b: Callable[[dict], float],
                             reps: int = 10000, seed: int = 20261126) -> dict[str, Any]:
    """rows: task records; a/b: per-task metric of method A/B. Returns mean diff (a-b), 95% CI, p."""
    by: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        by[r["template_id"]].append(a(r) - b(r))
    clusters = list(by.values())
    n = sum(len(c) for c in clusters)
    obs = sum(sum(c) for c in clusters) / n if n else float("nan")
    rng = random.Random(seed)
    diffs = []
    for _ in range(reps):
        pick = [clusters[rng.randrange(len(clusters))] for _ in clusters]
        tot = sum(len(c) for c in pick)
        diffs.append(sum(sum(c) for c in pick) / tot if tot else 0.0)
    diffs.sort()
    lo, hi = diffs[int(0.025 * reps)], diffs[int(0.975 * reps) - 1]
    p = min(1.0, 2 * min(sum(d <= 0 for d in diffs), sum(d >= 0 for d in diffs)) / reps)
    disc_ab = sum(1 for r in rows if a(r) > b(r))
    disc_ba = sum(1 for r in rows if b(r) > a(r))
    return {"n_tasks": n, "n_clusters": len(clusters), "diff": obs, "ci95": [lo, hi], "p_cluster_bootstrap": p,
            "only_a": disc_ab, "only_b": disc_ba, "p_mcnemar_exact": mcnemar_exact(disc_ab, disc_ba)}


def holm(pvals: dict[str, float]) -> dict[str, float]:
    items = sorted(pvals.items(), key=lambda x: x[1])
    m, out, run = len(items), {}, 0.0
    for i, (k, p) in enumerate(items):
        run = max(run, min(1.0, (m - i) * p))
        out[k] = run
    return out


def mcnemar_power_n(p_disc: float, delta: float, alpha: float = 0.05, power: float = 0.8) -> int:
    """Tasks needed for a paired binary comparison (Connor 1987 normal approximation)."""
    from statistics import NormalDist

    za, zb = NormalDist().inv_cdf(1 - alpha / 2), NormalDist().inv_cdf(power)
    num = za * math.sqrt(p_disc) + zb * math.sqrt(max(p_disc - delta ** 2, 1e-9))
    return math.ceil((num / delta) ** 2)
