"""Additional baselines (v1.1). Same observable signal set as earliest/last-error: error status,
``validation.failed`` and ``fact.mismatch`` events. No semantic checks, no lineage."""

from __future__ import annotations

from collections import defaultdict, deque

from .methods import ANOMALY_EVENTS, Attribution, Candidate, TraceData, build_graph

VERSION = "baselines-v1.1"


def _anomalous(d: TraceData) -> set[str]:
    flagged = {e["span_id"] for e in d.events if e["event_type"] in ANOMALY_EVENTS}
    return flagged | {s["span_id"] for s in d.spans if s["status"] == "error"}


def _symptoms(d: TraceData) -> set[str]:
    sym = {e["span_id"] for e in d.events if e["event_type"] in ("validation.failed", "fact.mismatch")}
    if d.trace.get("status") == "failed":
        sym |= {s["span_id"] for s in d.spans if s["parent_span_id"] is None}
    return sym | {s["span_id"] for s in d.spans if s["status"] == "error"}


def _reverse(g: dict[str, set[str]]) -> dict[str, set[str]]:
    rev: dict[str, set[str]] = defaultdict(set)
    for a, bs in g.items():
        for b in bs:
            rev[b].add(a)
    return rev


def dependency_backtrack(d: TraceData) -> Attribution:
    """From every symptom walk the dependency graph backwards; rank the most upstream anomalous
    spans (no anomalous ancestor) by how many symptoms reach them."""
    anomalous, symptoms = _anomalous(d), _symptoms(d)
    if not anomalous and not symptoms:
        return Attribution("dep_backtrack", VERSION, "no_fault", [])
    rev = _reverse(build_graph(d))
    reach: dict[str, int] = defaultdict(int)
    for s0 in symptoms:
        seen, q = {s0}, deque([s0])
        while q:
            cur = q.popleft()
            for p in rev.get(cur, ()):
                if p not in seen:
                    seen.add(p)
                    q.append(p)
        for a in seen & anomalous:
            reach[a] += 1

    def upstream(sid: str) -> bool:
        seen, q = {sid}, deque([sid])
        while q:
            cur = q.popleft()
            for p in rev.get(cur, ()):
                if p in anomalous and p != sid:
                    return False
                if p not in seen:
                    seen.add(p)
                    q.append(p)
        return True

    by_id = {s["span_id"]: s for s in d.spans}
    cands = [Candidate(sid, by_id[sid]["agent_id"], by_id[sid]["operation"],
                       (1.0 if upstream(sid) else 0.3) + 0.01 * n, ["backtrack"]) for sid, n in reach.items()]
    cands.sort(key=lambda c: (-c.score, by_id[c.span_id]["start_ns"], c.span_id))
    return Attribution("dep_backtrack", VERSION, "fault" if cands else "unknown", cands)


def error_propagation(d: TraceData, damping: float = 0.85, iters: int = 60) -> Attribution:
    """Personalised PageRank on the reversed dependency graph, restarting at symptoms
    (random-walk root-cause localisation). Anomalous spans get a x2 prior."""
    anomalous, symptoms = _anomalous(d), _symptoms(d)
    if not symptoms:
        return Attribution("error_propagation", VERSION, "no_fault", [])
    rev = _reverse(build_graph(d))
    nodes = [s["span_id"] for s in d.spans]
    restart = {n: (1.0 / len(symptoms) if n in symptoms else 0.0) for n in nodes}
    pr = dict(restart)
    for _ in range(iters):
        nxt = {n: (1 - damping) * restart[n] for n in nodes}
        for n in nodes:
            outs = rev.get(n) or set()
            if not outs:
                nxt[n] += damping * pr[n]  # dangling: stay
                continue
            share = damping * pr[n] / len(outs)
            for m in outs:
                nxt[m] = nxt.get(m, 0.0) + share
        pr = nxt
    by_id = {s["span_id"]: s for s in d.spans}
    scored = [(n, pr[n] * (2.0 if n in anomalous else 1.0)) for n in nodes if by_id[n]["span_kind"] not in ("run",)]
    scored.sort(key=lambda x: (-x[1], by_id[x[0]]["start_ns"]))
    cands = [Candidate(n, by_id[n]["agent_id"], by_id[n]["operation"], round(sc, 6), ["ppr"]) for n, sc in scored[:20]]
    return Attribution("error_propagation", VERSION, "fault", cands)
