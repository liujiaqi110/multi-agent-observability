"""OTLP/HTTP (protobuf) ingestion: converts ExportTraceServiceRequest into platform rows."""

from __future__ import annotations

from typing import Any

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Status
from sqlalchemy.exc import IntegrityError

from ..storage.store import Store
from ..utils import ns_to_iso, redact, safe_payload
from .core import build_rows

_STATUS = {Status.STATUS_CODE_OK: "OK", Status.STATUS_CODE_ERROR: "ERROR", Status.STATUS_CODE_UNSET: "UNSET"}


def _any(v: AnyValue) -> Any:
    kind = v.WhichOneof("value")
    if kind == "string_value":
        return v.string_value
    if kind == "bool_value":
        return v.bool_value
    if kind == "int_value":
        return int(v.int_value)
    if kind == "double_value":
        return float(v.double_value)
    if kind == "array_value":
        return [_any(x) for x in v.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _any(kv.value) for kv in v.kvlist_value.values}
    if kind == "bytes_value":
        return v.bytes_value.hex()
    return None


def _attrs(kvs) -> dict[str, Any]:
    return {kv.key: _any(kv.value) for kv in kvs}


def parse_otlp(body: bytes) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    req = ExportTraceServiceRequest()
    req.ParseFromString(body)
    out = []
    for rs in req.resource_spans:
        for ss in rs.scope_spans:
            for sp in ss.spans:
                out.append(
                    build_rows(
                        trace_id=sp.trace_id.hex(),
                        span_id=sp.span_id.hex(),
                        parent_span_id=sp.parent_span_id.hex() or None,
                        name=sp.name,
                        start_ns=int(sp.start_time_unix_nano),
                        end_ns=int(sp.end_time_unix_nano) or None,
                        status_code=_STATUS.get(sp.status.code, "UNSET"),
                        status_message=sp.status.message or None,
                        attributes=_attrs(sp.attributes),
                        events=[(e.name, int(e.time_unix_nano), _attrs(e.attributes)) for e in sp.events],
                        links=[
                            {"trace_id": lk.trace_id.hex(), "span_id": lk.span_id.hex(), "attributes": _attrs(lk.attributes)}
                            for lk in sp.links
                        ],
                    )
                )
    return out


def _record_message(store: Store, row: dict[str, Any]) -> None:
    """Explicit communication edges from external traces (MAO schema: message.send with ``mao.message_id`` and
    ``mao.receiver_agent_id``; message.receive with the same ``mao.message_id``). Nothing is inferred from timing."""
    a = row.get("attributes") or {}
    mid = a.get("message_id")
    if not isinstance(mid, str) or not mid:
        return
    try:
        if row["span_kind"] == "message.send" and a.get("receiver_agent_id"):
            store.insert_message({"message_id": mid, "trace_id": row["trace_id"], "sender_agent_id": row["agent_id"] or "",
                                  "receiver_agent_id": str(a["receiver_agent_id"]), "send_span_id": row["span_id"],
                                  "correlation_id": mid, "message_type": a.get("message_type"),
                                  "sent_at": row["started_at"], "payload": row.get("output")})
            # out-of-order delivery: the receive span may have been ingested before the send span
            for s in store.get_spans(row["trace_id"]):
                if s["span_kind"] == "message.receive" and (s.get("attributes") or {}).get("message_id") == mid:
                    store.mark_message_received(mid, s["span_id"], s["started_at"], trace_id=row["trace_id"])
                    break
        elif row["span_kind"] == "message.receive":
            store.mark_message_received(mid, row["span_id"], row["started_at"], trace_id=row["trace_id"])
    except IntegrityError:
        pass  # duplicate export of the same message


def ingest_otlp(store: Store, body: bytes, *, source: str = "otlp", tenant_id: str = "default",
                project_id: str | None = None) -> dict[str, int]:
    """Persist OTLP spans for ONE tenant (derived from the authenticated principal, never from the payload).
    Unknown traces get a placeholder trace row (scenario 'external'). Spans addressed to a trace of another
    tenant, or reusing a span id that exists elsewhere, are rejected (v1.4: no cross-tenant injection); the
    response does not say which of the two happened."""
    rows = parse_otlp(body)
    inserted = duplicates = rejected = 0
    for row, evs in rows:
        # D-037: external payloads get the same redaction/size policy as native ones before storage
        for k in ("input", "output", "attributes"):
            if row.get(k) is not None:
                row[k] = safe_payload(row[k])
        for k in ("name", "operation", "error_message", "error_type", "agent_id", "model"):  # R3-005
            if isinstance(row.get(k), str):
                row[k] = redact(row[k])[:512]
        row["links"] = [{**lk, "attributes": safe_payload(lk.get("attributes"))} for lk in row.get("links") or []]
        for e in evs:
            e["attributes"] = safe_payload(e.get("attributes"))
        existing = store.get_trace(row["trace_id"])
        if existing is not None and existing.get("tenant_id", "default") != tenant_id:
            rejected += 1
            continue
        other = store.span_owner(row["span_id"])
        if other is not None and other != row["trace_id"]:
            rejected += 1
            continue
        # D-035: under PostgreSQL RLS another tenant's trace/span is INVISIBLE, so the checks above cannot see it and
        # the insert hits the primary key instead. That conflict is a rejection (same answer as the explicit check),
        # never an error response that would act as an existence oracle.
        try:
            if existing is None:
                store.create_trace(
                    {
                        "trace_id": row["trace_id"],
                        "task_id": f"{source}:{row['trace_id'][:8]}",
                        "session_id": source,
                        "run_id": source,
                        "scenario_id": "external",
                        "status": "completed",
                        "start_ns": row["start_ns"],
                        "started_at": ns_to_iso(row["start_ns"]),
                        "config_version": source,
                        "attributes": {"ingested_via": "otlp_http"},
                        "tenant_id": tenant_id,
                        "project_id": project_id,
                    }
                )
            ok = store.insert_span(row, evs)
        except IntegrityError:
            rejected += 1
            continue
        if ok:
            inserted += 1
            _record_message(store, row)
        else:
            duplicates += 1
    return {"received": len(rows), "inserted": inserted, "duplicates": duplicates, "rejected": rejected}
