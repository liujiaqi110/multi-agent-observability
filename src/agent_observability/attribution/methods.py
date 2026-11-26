"""Root-cause attribution over observable trace data.

IMPORTANT: this module must never import the label store or the code that
injects faults (enforced by tests/unit/test_isolation.py and the leakage audit). It sees only spans, events,
messages and the trace row.

Methods
-------
* ``earliest_error`` (baseline): earliest span carrying an error status or an anomaly event.
* ``last_error`` (baseline): latest such span.
* ``graph`` (v1): builds a cause->effect dependency graph from parent/child structure,
  explicit data dependencies (``depends_on``) and message span links; derives local
  anomaly signals (errors, duplicate calls, wrong-value lineage origins found by
  diffing recorded outputs against reviewer verification events); suppresses
  anomalies explained by an anomalous ancestor (propagated symptoms); ranks the rest.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from ..storage.store import Store
from ..utils import stable_hash

GRAPH_VERSION = "graph-v1"
BASELINE_VERSION = "baseline-v1"
ANOMALY_EVENTS = {"error", "validation.failed", "fact.mismatch"}


@dataclass
class Candidate:
    span_id: str
    agent_id: str | None
    operation: str | None
    score: float
    signals: list[str] = field(default_factory=list)
    propagated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"span_id": self.span_id, "agent_id": self.agent_id, "operation": self.operation,
                "score": round(self.score, 4), "signals": self.signals, "propagated": self.propagated}


@dataclass
class Attribution:
    method: str
    version: str
    verdict: str  # fault | no_fault | unknown
    candidates: list[Candidate]
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"method": self.method, "method_version": self.version, "verdict": self.verdict,
                "candidates": [c.as_dict() for c in self.candidates], "details": self.details}


@dataclass
class TraceData:
    trace: dict[str, Any]
    spans: list[dict[str, Any]]
    events: list[dict[str, Any]]
    messages: list[dict[str, Any]]

    @classmethod
    def load(cls, store: Store, trace_id: str) -> TraceData:
        t = store.get_trace(trace_id)
        if t is None:
            raise KeyError(trace_id)
        return cls(t, store.get_spans(trace_id), store.get_events(trace_id), store.get_messages(trace_id))


# ------------------------------------------------------------------------ baselines


def _anomaly_times(d: TraceData) -> dict[str, int]:
    """span_id -> time of its first observable anomaly (error / validation / mismatch event)."""
    times: dict[str, int] = {}
    for e in d.events:
        if e["event_type"] in ANOMALY_EVENTS:
            times[e["span_id"]] = min(times.get(e["span_id"], e["ts_ns"]), e["ts_ns"])
    for s in d.spans:
        if s["status"] == "error" and s["span_id"] not in times:
            times[s["span_id"]] = s["end_ns"] or s["start_ns"]
    return times


def _baseline(d: TraceData, method: str, pick_last: bool) -> Attribution:
    """Order anomalous spans by the time their anomaly was observed (not by span start)."""
    times = _anomaly_times(d)
    if not times:
        return Attribution(method, BASELINE_VERSION, "no_fault", [])
    by_id = {s["span_id"]: s for s in d.spans}
    ordered = sorted(times, key=lambda sid: (times[sid], sid), reverse=pick_last)
    n = len(ordered)
    cands = [Candidate(sid, by_id[sid]["agent_id"], by_id[sid]["operation"], 1.0 - i / max(n, 1),
                       ["error_or_anomaly_event"]) for i, sid in enumerate(ordered)]
    return Attribution(method, BASELINE_VERSION, "fault", cands)


def earliest_error(d: TraceData) -> Attribution:
    return _baseline(d, "earliest_error", pick_last=False)


def last_error(d: TraceData) -> Attribution:
    return _baseline(d, "last_error", pick_last=True)


# --------------------------------------------------------------------- graph method


def build_graph(d: TraceData) -> dict[str, set[str]]:
    """cause -> effects adjacency."""
    ids = {s["span_id"] for s in d.spans}
    g: dict[str, set[str]] = defaultdict(set)
    for s in d.spans:
        sid = s["span_id"]
        if s["parent_span_id"] in ids:
            g[sid].add(s["parent_span_id"])  # child outcome affects parent
        for dep in s.get("depends_on") or []:
            if dep in ids:
                g[dep].add(sid)
        for lk in s.get("links") or []:
            if lk.get("span_id") in ids:
                g[lk["span_id"]].add(sid)
    return g


def _ancestors(g: dict[str, set[str]], target: str) -> set[str]:
    rev: dict[str, set[str]] = defaultdict(set)
    for a, effects in g.items():
        for b in effects:
            rev[b].add(a)
    seen: set[str] = set()
    q = deque([target])
    while q:
        cur = q.popleft()
        for p in rev.get(cur, ()):
            if p not in seen:
                seen.add(p)
                q.append(p)
    return seen


def _descendants(g: dict[str, set[str]], src: str) -> set[str]:
    seen: set[str] = set()
    q = deque([src])
    while q:
        cur = q.popleft()
        for n in g.get(cur, ()):
            if n not in seen:
                seen.add(n)
                q.append(n)
    return seen


def _find_records(obj: Any, item_id: str) -> list[dict[str, Any]]:
    out = []
    if isinstance(obj, dict):
        if obj.get("id") == item_id:
            out.append(obj)
        for v in obj.values():
            out.extend(_find_records(v, item_id))
    elif isinstance(obj, list):
        for v in obj:
            out.extend(_find_records(v, item_id))
    return out


def _lineage_origins(d: TraceData, g: dict[str, set[str]]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """For each fact.mismatch event, find spans whose recorded output carries the wrong value and
    keep the upstream-most carriers. Returns (origins -> signals, carriers -> signals)."""
    origins: dict[str, list[str]] = defaultdict(list)
    carriers_all: dict[str, list[str]] = defaultdict(list)
    for e in d.events:
        if e["event_type"] != "fact.mismatch":
            continue
        a = e.get("attributes") or {}
        item, fld, truth = a.get("item_id"), a.get("field"), a.get("verified")
        if not item or not fld or fld == "id":
            continue
        carriers = []
        for s in d.spans:
            if s["span_kind"] == "agent" and s["agent_id"] == "reviewer":
                continue  # the detector itself
            recs = _find_records(s.get("output"), item)
            if any(fld in r and r[fld] != truth for r in recs):
                carriers.append(s["span_id"])
        cset = set(carriers)
        for c in carriers:
            carriers_all[c].append(f"wrong_value:{fld}")
            if not (_ancestors(g, c) & cset):
                origins[c].append(f"wrong_value_origin:{item}.{fld}")
    return origins, carriers_all


def _duplicates(d: TraceData) -> dict[str, list[str]]:
    seen: dict[tuple, str] = {}
    out: dict[str, list[str]] = {}
    for s in sorted((x for x in d.spans if x["span_kind"] == "tool" and x["status"] == "ok"),
                    key=lambda x: x["start_ns"]):
        key = (s["parent_span_id"], s["operation"], stable_hash(s.get("input")))
        if key in seen:
            out[s["span_id"]] = [f"duplicate_of:{seen[key]}"]
        else:
            seen[key] = s["span_id"]
    return out


BASE_SCORES = {"wrong_value_origin": 1.0, "error_leaf": 0.9, "contract_violation_upstream": 0.8,
               "duplicate": 0.6, "error_agent": 0.4}


def graph_attribution(d: TraceData) -> Attribution:
    g = build_graph(d)
    by_id = {s["span_id"]: s for s in d.spans}
    signals: dict[str, list[str]] = defaultdict(list)
    base: dict[str, float] = {}

    def add(sid: str, kind: str, label: str) -> None:
        signals[sid].append(label)
        base[sid] = max(base.get(sid, 0.0), BASE_SCORES[kind])

    origins, carriers = _lineage_origins(d, g)
    for sid, labs in origins.items():
        for lab in labs:
            add(sid, "wrong_value_origin", lab)
    for sid, labs in _duplicates(d).items():
        for lab in labs:
            add(sid, "duplicate", lab)
    for s in d.spans:
        if s["status"] != "error":
            continue
        if s["span_kind"] in ("tool", "llm", "message.send", "message.receive"):
            add(s["span_id"], "error_leaf", f"error:{s['error_type']}")
        else:
            add(s["span_id"], "error_agent", f"error:{s['error_type']}")
    # contract violations on a receiving agent point at the message sender's send span
    for e in d.events:
        if e["event_type"] == "validation.failed" and (e.get("attributes") or {}).get("contract") not in (
                "ReviewChecks", "ParsedConstraints"):
            recv = [x for x in d.spans if x["parent_span_id"] == e["span_id"] and x["span_kind"] == "message.receive"]
            for r in recv:
                for lk in r.get("links") or []:
                    if lk["span_id"] in by_id:
                        add(lk["span_id"], "contract_violation_upstream",
                            f"contract_violation:{(e.get('attributes') or {}).get('contract')}")

    symptoms = {e["span_id"] for e in d.events if e["event_type"] in ("fact.mismatch", "validation.failed")}
    trace_failed = d.trace.get("status") == "failed"
    anomalous = set(base)
    if not anomalous:
        verdict = "unknown" if (trace_failed or symptoms) else "no_fault"
        return Attribution("graph", GRAPH_VERSION, verdict, [], {"symptom_spans": sorted(symptoms),
                                                                  "trace_failed": trace_failed})
    cands: list[Candidate] = []
    for sid in anomalous:
        anc = _ancestors(g, sid) & anomalous
        # an agent-level error is explained by any anomalous descendant-in-hierarchy (child) cause;
        # a carrier/leaf is propagated only if an anomalous ancestor exists in the dependency graph.
        propagated = bool(anc)
        desc = _descendants(g, sid)
        coverage = len(desc & (anomalous | symptoms)) / max(len(anomalous | symptoms), 1)
        score = base[sid] * (0.2 if propagated else 1.0) + 0.1 * coverage
        s = by_id[sid]
        cands.append(Candidate(sid, s["agent_id"], s["operation"], score, sorted(set(signals[sid])), propagated))
    cands.sort(key=lambda c: (-c.score, by_id[c.span_id]["start_ns"], c.span_id))
    top = cands[0]
    verdict = "fault" if (not top.propagated and top.score >= 0.3) else "unknown"
    return Attribution("graph", GRAPH_VERSION, verdict, cands,
                       {"n_anomalous": len(anomalous), "symptom_spans": sorted(symptoms), "trace_failed": trace_failed,
                        "carriers": {k: v for k, v in carriers.items()}})


METHODS = {"graph": graph_attribution, "earliest_error": earliest_error, "last_error": last_error}


def attribute(store: Store, trace_id: str, method: str = "graph", persist: bool = True) -> Attribution:
    d = TraceData.load(store, trace_id)
    res = METHODS[method](d)
    if persist:
        store.insert_attribution({"trace_id": trace_id, "method": res.method, "method_version": res.version,
                                  "verdict": res.verdict, "candidates": [c.as_dict() for c in res.candidates],
                                  "details": res.details})
    return res
