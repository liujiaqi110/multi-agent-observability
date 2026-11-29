"""Summarise a py-spy raw (collapsed) profile: where does the sampled thread spend its time?

    python experiments/rc2/perf/analyze_pyspy.py <pyspy_*.txt> [--top 25]

Prints (a) the share of samples per category (DB wait in psycopg, SQLAlchemy, our modules, JSON, OTel, idle loop),
(b) the top leaf functions, (c) the top frames inside agent_observability (inclusive).
"""

from __future__ import annotations

import argparse
import re
from collections import Counter


def parse(path: str):
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.rstrip("\n")
        if not line:
            continue
        stack, _, n = line.rpartition(" ")
        try:
            yield stack.split(";"), int(n)
        except ValueError:
            continue


CATS = [
    ("idle: event loop select/epoll", re.compile(r"select \(selectors|_run_once.*select|epoll")),
    ("DB: waiting on PostgreSQL (psycopg wait/recv)", re.compile(r"psycopg/.*(wait|_wait|recv|execute)|pq_|PQ")),
    ("DB: pool checkout / lock", re.compile(r"pool/impl\.py|queue\.py.*get|_do_get|threading\.py.*wait")),
    ("SQLAlchemy (compile, execute, rows)", re.compile(r"sqlalchemy/")),
    ("JSON / serialisation", re.compile(r"json/|orjson|_json|dumps|loads|jsonable")),
    ("OpenTelemetry SDK", re.compile(r"opentelemetry/")),
    ("our code (agent_observability)", re.compile(r"agent_observability/")),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("profile")
    ap.add_argument("--top", type=int, default=25)
    a = ap.parse_args()
    total = 0
    cat, leaf, ours = Counter(), Counter(), Counter()
    for frames, n in parse(a.profile):
        total += n
        leaf[frames[-1]] += n
        for name, rx in CATS:  # first matching category on the deepest relevant frame wins
            if any(rx.search(f) for f in reversed(frames[-6:])):
                cat[name] += n
                break
        else:
            cat["other"] += n
        seen = set()
        for f in frames:
            if "agent_observability/" in f:
                key = re.sub(r":\d+\)$", ")", f)
                if key not in seen:
                    ours[key] += n
                    seen.add(key)
    print(f"samples: {total}")
    print("\n== category (by the deepest 6 frames) ==")
    for k, v in cat.most_common():
        print(f"{v / total:6.1%}  {k}")
    print("\n== top leaf frames ==")
    for k, v in leaf.most_common(a.top):
        print(f"{v / total:6.1%}  {k[:150]}")
    print("\n== agent_observability frames (inclusive) ==")
    for k, v in ours.most_common(a.top):
        print(f"{v / total:6.1%}  {k[:150]}")


if __name__ == "__main__":
    main()
