"""Judge calibration: agreement statistics against independent human labels, and bias probes."""

from __future__ import annotations

from collections import Counter
from typing import Any

from ..storage.store import Store


def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    """Unweighted Cohen's kappa. Returns None when undefined (n=0 or expected agreement == 1)."""
    if len(a) != len(b):
        raise ValueError("label lists differ in length")
    n = len(a)
    if n == 0:
        return None
    labels = sorted(set(a) | set(b))
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum((ca[lab] / n) * (cb[lab] / n) for lab in labels)
    if pe == 1.0:
        return None
    return (po - pe) / (1 - pe)


def weighted_kappa(a: list[int], b: list[int], k: int, weights: str = "linear") -> float | None:
    """Weighted kappa for ordinal labels in [0, k)."""
    n = len(a)
    if n == 0 or len(b) != n:
        return None
    obs = [[0.0] * k for _ in range(k)]
    for x, y in zip(a, b, strict=True):
        obs[x][y] += 1
    ra = [sum(obs[i]) for i in range(k)]
    rb = [sum(obs[i][j] for i in range(k)) for j in range(k)]

    def w(i: int, j: int) -> float:
        d = abs(i - j) / (k - 1) if k > 1 else 0.0
        return d if weights == "linear" else d * d

    num = sum(w(i, j) * obs[i][j] for i in range(k) for j in range(k))
    den = sum(w(i, j) * ra[i] * rb[j] / n for i in range(k) for j in range(k))
    if den == 0:
        return None
    return 1 - num / den


def agreement_report(store: Store, metric: str, trace_ids: list[str] | None = None) -> dict[str, Any]:
    """Compare latest automatic verdicts against human annotations for one metric."""
    anns = [a for a in store.get_annotations() if a["metric"] == metric and (trace_ids is None or a["trace_id"] in trace_ids)]
    pairs = []
    for a in anns:
        evs = [e for e in store.get_evaluations(a["trace_id"]) if e["metric"] == metric]
        if not evs:
            continue
        auto = evs[-1]
        pairs.append({"trace_id": a["trace_id"], "human": a["label"], "auto": auto["verdict"]})
    usable = [p for p in pairs if p["auto"] in ("pass", "fail")]
    human = [p["human"] for p in usable]
    auto = [p["auto"] for p in usable]
    confusion = Counter((h, x) for h, x in zip(human, auto, strict=True))
    return {
        "metric": metric,
        "n_annotations": len(anns),
        "n_paired": len(pairs),
        "n_usable": len(usable),
        "n_inconclusive_auto": len(pairs) - len(usable),
        "accuracy": (sum(h == x for h, x in zip(human, auto, strict=True)) / len(usable)) if usable else None,
        "cohen_kappa": cohen_kappa(human, auto),
        "confusion": {f"human={h}|auto={x}": c for (h, x), c in sorted(confusion.items())},
        "status": "computed" if usable else "NOT RUN (no human annotations)",
    }


VERBOSE_PADDING = (
    " This carefully curated, wonderful and truly unforgettable journey has been crafted with great attention to "
    "every possible detail so that every traveller enjoys an exceptional, memorable and delightful experience."
)


async def verbosity_bias_probe(judge, bundles_with_expected: list[tuple[Any, dict | None]]) -> dict[str, Any]:
    """Judge the same summary with and without semantically empty padding; count verdict flips."""
    flips, n, inconclusive = 0, 0, 0
    details = []
    for b, expected in bundles_with_expected:
        if b.trace.get("outcome") != "plan":
            continue
        base = judge.build_input(b, expected)
        padded = judge.build_input(b, expected, summary_override=base["summary"] + VERBOSE_PADDING * 3)
        _, o1, _, _ = await judge.judge_payload(base)
        _, o2, _, _ = await judge.judge_payload(padded)
        if o1 is None or o2 is None:
            inconclusive += 1
            continue
        n += 1
        flipped = o1["verdict"] != o2["verdict"]
        flips += flipped
        details.append({"trace_id": b.trace["trace_id"], "base": o1["verdict"], "padded": o2["verdict"],
                        "score_delta": round(o2["score"] - o1["score"], 4)})
    return {"probe": "verbosity", "n": n, "flips": flips, "flip_rate": (flips / n) if n else None,
            "inconclusive": inconclusive, "details": details}
