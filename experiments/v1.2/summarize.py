"""Quick per-method summary of a v3 run (development use; the formal report is report_v12.py).

    python experiments/v1.2/summarize.py experiments/v1.2/runs/<run>.json [method ...]
"""

from __future__ import annotations

import json
import sys
from collections import Counter

from agent_observability.benchmark.v3.stats import summarize

KEYS = ("n_faulty_identifiable", "top1", "top3", "rc_precision", "rc_recall", "coverage", "selective_risk",
        "clean_fpr", "nonfatal_misattribution", "env_root_top1", "unidentifiable_abstain")


def main() -> None:
    row = json.loads(open(sys.argv[1], encoding="utf-8").read())
    recs = row["samples"]
    print("task classes:", dict(Counter(r["gt"]["task_class"] for r in recs)))
    print("category x class:", dict(Counter((r["category"], r["gt"]["task_class"]) for r in recs)))
    methods = sys.argv[2:] or sorted({m for r in recs for m in r["scores"]})
    print(f"{'method':34s}" + "".join(f"{k[:11]:>12s}" for k in KEYS))
    for m in methods:
        s = summarize(recs, m)
        print(f"{m:34s}" + "".join(f"{(s[k] if s[k] is not None else float('nan')):12.3f}" for k in KEYS))


if __name__ == "__main__":
    main()
