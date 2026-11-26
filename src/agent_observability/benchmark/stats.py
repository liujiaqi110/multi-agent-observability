"""Statistics for benchmark reporting: bootstrap CIs and paired comparisons (stdlib only)."""

from __future__ import annotations

import math
import random
from typing import Any


def mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def percentile(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] if lo == hi else s[lo] + (s[hi] - s[lo]) * (k - lo)


def wilson_ci(xs: list[float], z: float = 1.959964) -> dict[str, Any]:
    """Wilson score interval for a proportion (IR-008: no zero-width interval at 0% / 100%)."""
    n = len(xs)
    if n == 0:
        return {"mean": None, "lo": None, "hi": None, "n": 0, "method": "wilson"}
    p = sum(1 for x in xs if x) / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return {"mean": p, "lo": max(0.0, centre - half), "hi": min(1.0, centre + half), "n": n, "method": "wilson"}


def bootstrap_ci(xs: list[float], *, n_boot: int = 2000, alpha: float = 0.05, seed: int = 0) -> dict[str, Any]:
    if not xs:
        return {"mean": None, "lo": None, "hi": None, "n": 0}
    rng = random.Random(seed)
    n = len(xs)
    means = sorted(sum(xs[rng.randrange(n)] for _ in range(n)) / n for _ in range(n_boot))
    return {"mean": sum(xs) / n, "lo": means[int(alpha / 2 * n_boot)], "hi": means[int((1 - alpha / 2) * n_boot) - 1],
            "n": n}


def paired_bootstrap(a: list[float], b: list[float], *, n_boot: int = 2000, alpha: float = 0.05,
                     seed: int = 0) -> dict[str, Any]:
    """CI of mean(b - a) over paired observations."""
    if len(a) != len(b):
        raise ValueError("paired lists must have equal length")
    diffs = [y - x for x, y in zip(a, b, strict=True)]
    ci = bootstrap_ci(diffs, n_boot=n_boot, alpha=alpha, seed=seed)
    return {"mean_diff": ci["mean"], "lo": ci["lo"], "hi": ci["hi"], "n": ci["n"]}


def mcnemar_exact(a: list[bool], b: list[bool]) -> dict[str, Any]:
    """Exact two-sided McNemar test on paired binary outcomes."""
    b01 = sum(1 for x, y in zip(a, b, strict=True) if not x and y)  # improved
    b10 = sum(1 for x, y in zip(a, b, strict=True) if x and not y)  # regressed
    n = b01 + b10
    if n == 0:
        return {"improved": 0, "regressed": 0, "p_value": 1.0}
    k = min(b01, b10)
    p = sum(math.comb(n, i) for i in range(0, k + 1)) / 2 ** n
    return {"improved": b01, "regressed": b10, "p_value": min(1.0, 2 * p)}
