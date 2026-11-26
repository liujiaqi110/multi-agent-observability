"""Trace integrity checks (AGENTS.md §7): id uniqueness, parent/child, orphans, sequences."""

from __future__ import annotations

from collections import Counter
from typing import Any

from ..storage.store import Store


def validate_trace(store: Store, trace_id: str) -> dict[str, Any]:
    trace = store.get_trace(trace_id)
    spans = store.get_spans(trace_id)
    events = store.get_events(trace_id)
    messages = store.get_messages(trace_id)
    problems: list[str] = []
    if trace is None:
        return {"trace_id": trace_id, "valid": False, "problems": ["trace row missing"]}

    ids = [s["span_id"] for s in spans]
    dup = [k for k, v in Counter(ids).items() if v > 1]
    if dup:
        problems.append(f"duplicate span ids: {dup}")
    idset = set(ids)
    roots = [s for s in spans if s["parent_span_id"] is None]
    if trace.get("status") != "running" and len(roots) != 1:
        problems.append(f"expected exactly 1 root span, found {len(roots)}")
    for s in spans:
        if s["parent_span_id"] and s["parent_span_id"] not in idset:
            problems.append(f"orphan span {s['span_id']} (missing parent {s['parent_span_id']})")
        if s["end_ns"] is None:
            problems.append(f"span {s['span_id']} never ended")
        elif s["end_ns"] < s["start_ns"]:
            problems.append(f"span {s['span_id']} ends before it starts")
        for dep in s.get("depends_on") or []:
            if dep not in idset:
                problems.append(f"span {s['span_id']} depends on unknown span {dep}")
    by_id = {s["span_id"]: s for s in spans}
    for s in spans:
        p = by_id.get(s["parent_span_id"] or "")
        if p and p["trace_id"] != s["trace_id"]:
            problems.append(f"span {s['span_id']} parent in different trace")
    for e in events:
        if e["span_id"] not in idset:
            problems.append(f"orphan event {e['event_id']} (span {e['span_id']})")
    seqs = [e["sequence"] for e in events]
    if len(seqs) != len(set(seqs)):
        problems.append("duplicate event sequence numbers")
    if seqs and sorted(seqs) != list(range(1, len(seqs) + 1)):
        problems.append("event sequence has gaps")
    for m in messages:
        if m["send_span_id"] not in idset:
            problems.append(f"message {m['message_id']} send span missing")
        if m["receive_span_id"] and m["receive_span_id"] not in idset:
            problems.append(f"message {m['message_id']} receive span missing")
        rs = by_id.get(m["receive_span_id"] or "")
        if rs is not None:
            linked = {lk["span_id"] for lk in (rs.get("links") or [])}
            if m["send_span_id"] not in linked:
                problems.append(f"message {m['message_id']} receive span lacks link to send span")
    return {
        "trace_id": trace_id,
        "valid": not problems,
        "problems": problems,
        "span_count": len(spans),
        "event_count": len(events),
        "message_count": len(messages),
    }
