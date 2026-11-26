"""Blind annotation (v1.2): what annotators may see, label validation and inter-annotator agreement.

Annotators see: the request, spans (agent, operation, kind, status, error, inputs/outputs), events, messages,
timeline and — if the item has a reference snapshot — the independent fact records for entities that occur in
span outputs. They never see: injected-fault labels / ground truth, attribution output, evaluation results,
other annotators' labels, trace attributes or experiment identifiers. ``blind_view`` builds the payload from an
explicit allowlist so new trace fields are not leaked by default.

Agreement is computed only between real annotators; with fewer than two annotators on common items the result is
``NOT RUN`` (never a synthetic kappa).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from typing import Any

from ..storage.store import Store
from ..world.facts import SnapshotFactProvider

STATUSES = ("single_root", "multi_root", "non_fatal", "environment", "no_fault", "insufficient")
SPAN_FIELDS = ("span_id", "parent_span_id", "agent_id", "operation", "span_kind", "started_at", "ended_at", "duration_ms",
               "status", "error_type", "error_message", "input", "output", "depends_on")
EVENT_FIELDS = ("span_id", "event_type", "timestamp", "sequence", "attributes")
MESSAGE_FIELDS = ("message_id", "sender_agent_id", "receiver_agent_id", "send_span_id", "receive_span_id",
                  "message_type", "sent_at", "payload")


def _records(obj: Any) -> list[dict[str, Any]]:
    out = []
    if isinstance(obj, dict):
        if isinstance(obj.get("id"), str):
            out.append(obj)
        for v in obj.values():
            out.extend(_records(v))
    elif isinstance(obj, list):
        for v in obj:
            out.extend(_records(v))
    return out


def blind_view(store: Store, item: dict[str, Any]) -> dict[str, Any]:
    t = store.get_trace(item["trace_id"])
    if t is None:
        raise KeyError(item["item_id"])
    spans = [{k: s.get(k) for k in SPAN_FIELDS} for s in store.get_spans(item["trace_id"]) if s["span_kind"] != "run"]
    events = [{k: e.get(k) for k in EVENT_FIELDS} for e in store.get_events(item["trace_id"])]
    msgs = [{k: m.get(k) for k in MESSAGE_FIELDS} for m in store.get_messages(item["trace_id"])]
    refs = []
    if item.get("reference_path") and Path(item["reference_path"]).exists():
        fp = SnapshotFactProvider(Path(item["reference_path"]))
        seen = set()
        for s in spans:
            for rec in _records(s.get("output")):
                for k in rec:
                    if k != "id" and (rec["id"], k) not in seen:
                        seen.add((rec["id"], k))
                        fr = fp.get(rec["id"], k)
                        if fr:
                            refs.append(fr.as_dict())
    return {"item_id": item["item_id"], "request": (t.get("input") or {}).get("request"),
            "workflow": t.get("workflow"), "final_status": t.get("status"), "final_output": t.get("output"),
            "spans": spans, "events": events, "messages": msgs, "fact_reference": refs,
            "fact_reference_note": "synthetic independent reference; may be missing, stale, uncertain or conflicting"}


def validate_label(body: dict[str, Any], span_ids: set[str]) -> dict[str, Any]:
    if body["status"] not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    if not 1 <= int(body["confidence"]) <= 5:
        raise ValueError("confidence must be 1..5")
    for key in ("root_span_ids", "non_fatal_span_ids", "evidence_span_ids"):
        bad = [x for x in body.get(key) or [] if x not in span_ids]
        if bad:
            raise ValueError(f"{key} contains spans not in this item: {bad[:3]}")
    roots = body.get("root_span_ids") or []
    if body["status"] == "single_root" and len(roots) != 1:
        raise ValueError("single_root needs exactly one root span")
    if body["status"] == "multi_root" and len(roots) < 2:
        raise ValueError("multi_root needs at least two root spans")
    if body["status"] in ("no_fault", "insufficient", "non_fatal") and roots:
        raise ValueError(f"{body['status']} must not name root spans")
    if not (body.get("rationale") or "").strip():
        raise ValueError("rationale is required")
    return body


def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    n = len(a)
    if n == 0:
        return None
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in set(a) | set(b)) / (n * n)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def jaccard(x: set[str], y: set[str]) -> float:
    return 1.0 if not x and not y else len(x & y) / len(x | y)


def agreement(labels: list[dict[str, Any]]) -> dict[str, Any]:
    by_item: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for lab in labels:
        by_item[lab["item_id"]][lab["annotator"]] = lab
    annotators = sorted({lab["annotator"] for lab in labels})
    pairs = []
    for a, b in combinations(annotators, 2):
        common = [i for i, d in by_item.items() if a in d and b in d]
        if not common:
            continue
        sa = [by_item[i][a]["status"] for i in common]
        sb = [by_item[i][b]["status"] for i in common]
        jac = [jaccard(set(by_item[i][a]["root_span_ids"] or []), set(by_item[i][b]["root_span_ids"] or []))
               for i in common]
        pairs.append({"annotators": [a, b], "n_common": len(common), "status_kappa": cohen_kappa(sa, sb),
                      "status_agreement": sum(x == y for x, y in zip(sa, sb, strict=True)) / len(common),
                      "root_set_mean_jaccard": sum(jac) / len(jac),
                      "root_set_exact": sum(j == 1.0 for j in jac) / len(jac),
                      "disagreements": [i for i, x, y in zip(common, sa, sb, strict=True) if x != y][:50]})
    if not pairs:
        return {"status": "NOT RUN", "reason": "fewer than two annotators with common items",
                "n_annotators": len(annotators), "n_labels": len(labels)}
    return {"status": "computed", "n_annotators": len(annotators), "pairs": pairs,
            "note": "single-label status: Cohen's kappa; root sets: Jaccard (multi-label set agreement)"}
