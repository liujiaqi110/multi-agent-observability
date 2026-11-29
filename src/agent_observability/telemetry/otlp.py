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


def tx_record_messages(rows: list[dict[str, Any]]):
    """Explicit communication edges from external traces (MAO schema: message.send with ``mao.message_id`` and
    ``mao.receiver_agent_id``; message.receive with the same ``mao.message_id``). Nothing is inferred from timing.
    One transaction for the batch, a savepoint per message (a duplicate export of a message is skipped).
    R3-004: a receipt may only complete a message of its OWN trace."""
    from sqlalchemy import and_, insert, select, update

    from ..storage import schema as sch

    for row in rows:
        a = row.get("attributes") or {}
        mid = a.get("message_id")
        if not isinstance(mid, str) or not mid:
            continue
        if row["span_kind"] == "message.send" and a.get("receiver_agent_id"):
            sp = yield ("savepoint", None)
            try:
                yield ("none", insert(sch.messages).values(
                    message_id=mid, trace_id=row["trace_id"], sender_agent_id=row["agent_id"] or "",
                    receiver_agent_id=str(a["receiver_agent_id"]), send_span_id=row["span_id"], correlation_id=mid,
                    message_type=a.get("message_type"), sent_at=row["started_at"], payload=row.get("output")))
                yield ("sp_commit", sp)
            except IntegrityError:
                yield ("sp_rollback", sp)
                continue
            # out-of-order delivery: the receive span may have been ingested before the send span
            recv = yield ("all", select(sch.spans.c.span_id, sch.spans.c.started_at, sch.spans.c.attributes).where(
                and_(sch.spans.c.trace_id == row["trace_id"], sch.spans.c.span_kind == "message.receive")))
            for r in recv:
                if (r["attributes"] or {}).get("message_id") == mid:
                    yield ("none", update(sch.messages).where(and_(sch.messages.c.message_id == mid,
                                                                   sch.messages.c.trace_id == row["trace_id"]))
                           .values(receive_span_id=r["span_id"], received_at=r["started_at"]))
                    break
        elif row["span_kind"] == "message.receive":
            yield ("none", update(sch.messages).where(and_(sch.messages.c.message_id == mid,
                                                           sch.messages.c.trace_id == row["trace_id"]))
                   .values(receive_span_id=row["span_id"], received_at=row["started_at"]))


def _prepare(body: bytes, source: str, tenant_id: str, project_id: str | None):
    rows = parse_otlp(body)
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

    def new_trace(row: dict[str, Any]) -> dict[str, Any]:
        return {"trace_id": row["trace_id"], "task_id": f"{source}:{row['trace_id'][:8]}", "session_id": source,
                "run_id": source, "scenario_id": "external", "status": "completed", "start_ns": row["start_ns"],
                "started_at": ns_to_iso(row["start_ns"]), "config_version": source,
                "attributes": {"ingested_via": "otlp_http"}, "tenant_id": tenant_id, "project_id": project_id}

    return rows, new_trace


def _has_messages(rows) -> bool:
    return any(isinstance((r.get("attributes") or {}).get("message_id"), str) for r in rows)


def _summary(rows, outcomes) -> tuple[dict[str, int], list[dict[str, Any]]]:
    n = {"received": len(rows), "inserted": 0, "duplicates": 0, "rejected": 0, "over_limit": 0}
    inserted = []
    for (row, _), res in zip(rows, outcomes, strict=True):
        key = {"inserted": "inserted", "duplicate": "duplicates"}.get(res, "rejected")
        n[key] += 1
        if res == "over_limit":  # counted as rejected AND reported separately (quota, not an ownership conflict)
            n["over_limit"] += 1
        if res == "inserted":
            inserted.append(row)
    return n, inserted


def ingest_otlp(store: Store, body: bytes, *, source: str = "otlp", tenant_id: str = "default",
                project_id: str | None = None) -> dict[str, int]:
    """Persist OTLP spans for ONE tenant (derived from the authenticated principal, never from the payload).
    Unknown traces get a placeholder trace row (scenario 'external'). Spans addressed to a trace of another
    tenant, or reusing a span id that exists elsewhere, are rejected (v1.4: no cross-tenant injection); the
    response does not say which of the two happened. D-035: an RLS-invisible conflict is a rejection, never an
    error that would act as an existence oracle. D-048: the whole batch in one transaction."""
    from ..storage.dual import run_sync

    rows, new_trace = _prepare(body, source, tenant_id, project_id)
    outcomes = store.ingest_external_batch(rows, tenant_id=tenant_id, new_trace=new_trace)
    n, inserted = _summary(rows, outcomes)
    if _has_messages(inserted):
        run_sync(store.engine, tx_record_messages(inserted))
    return n


async def ingest_otlp_async(db, body: bytes, *, source: str = "otlp", tenant_id: str = "default",
                            project_id: str | None = None, max_spans_per_trace: int | None = None) -> dict[str, int]:
    """ADR-003: the same ingest on the asynchronous driver (API event loop; nothing blocks it)."""
    from ..storage.dual import run_async
    from .ingest_tx import tx_ingest_batch

    rows, new_trace = _prepare(body, source, tenant_id, project_id)
    if max_spans_per_trace is None:
        import os

        from .core import DEFAULT_MAX_SPANS_PER_TRACE

        max_spans_per_trace = int(os.environ.get("MAO_MAX_SPANS_PER_TRACE") or DEFAULT_MAX_SPANS_PER_TRACE)
    outcomes, _dups = await run_async(db, tx_ingest_batch(rows, tenant_id, new_trace, db.dialect == "postgresql",
                                                          max_spans_per_trace))
    n, inserted = _summary(rows, outcomes)
    if _has_messages(inserted):
        await run_async(db, tx_record_messages(inserted))
    return n
