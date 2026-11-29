"""Platform self-observability: Prometheus metrics (v1.6).

Cardinality rule: labels are bounded enumerations only (route template, method, status class, queue status, kind,
outcome). Tenant, user, trace and item ids are NEVER labels. Process-local counters/histograms come from the API
process; queue/worker state is read from the database at scrape time, so it reflects all worker processes.

D-045: with ``MAO_API_WORKERS > 1`` every API process keeps its own values; ``PROMETHEUS_MULTIPROC_DIR`` (set by
``mao serve``) switches prometheus_client to multiprocess mode and ``render`` aggregates all processes: counters and
histograms are summed, DB-derived gauges take the most recent value, per-process gauges are summed over live
processes.
"""

from __future__ import annotations

import os
import time
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest, multiprocess
from sqlalchemy import func, select

from ..storage import schema as s


class PlatformMetrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        r = self.registry
        self.multiprocess = bool(os.environ.get("PROMETHEUS_MULTIPROC_DIR"))
        recent = {"multiprocess_mode": "mostrecent"} if self.multiprocess else {}
        livesum = {"multiprocess_mode": "livesum"} if self.multiprocess else {}
        self.http_requests = Counter("mao_http_requests_total", "HTTP requests", ["method", "route", "status_class"],
                                     registry=r)
        self.http_latency = Histogram("mao_http_request_duration_seconds", "HTTP request latency", ["method", "route"],
                                      buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10), registry=r)
        self.otlp_spans = Counter("mao_otlp_spans_total", "OTLP spans by result", ["result"], registry=r)
        # rc.2 resource quotas
        self.api_overload = Counter("mao_api_overload_rejections_total",
                                    "Requests refused with 503 because the in-flight limit was reached", registry=r)
        self.api_inflight = Gauge("mao_api_inflight_requests", "API requests in flight (this process)", registry=r,
                                  **livesum)
        self.span_limit_rejections = Counter("mao_span_limit_rejections_total",
                                             "Spans refused by MAO_MAX_SPANS_PER_TRACE", registry=r)
        self.auth_denials = Counter("mao_auth_denials_total", "Authentication/authorization denials", ["kind"],
                                    registry=r)
        self.queue_items = Gauge("mao_queue_items", "Work items by status (all workers)", ["status"], registry=r, **recent)
        self.queue_oldest_age = Gauge("mao_queue_oldest_queued_age_seconds", "Age of the oldest claimable item",
                                      registry=r, **recent)
        self.expired_leases = Gauge("mao_queue_running_with_expired_lease", "Running items whose lease expired",
                                    registry=r, **recent)
        self.db_pool_checked_out = Gauge("mao_db_pool_checked_out", "DB connections checked out (sum over API processes)",
                                         registry=r, **livesum)
        self.db_up = Gauge("mao_db_up", "1 if the database answered the scrape query", registry=r, **recent)
        self.span_persist_failures = Gauge("mao_span_persistence_failures", "Span persistence failures (sum over API processes)",
                                           registry=r, **livesum)
        self.scrape_duration = Gauge("mao_metrics_scrape_seconds", "Time to collect DB-derived metrics", registry=r, **recent)
        # ADR-003: asynchronous trace persistence and event-loop health (per process; summed / max across processes)
        self.writer_pending = Gauge("mao_trace_writer_pending", "Trace operations buffered, not yet committed",
                                    registry=r, **livesum)
        self.writer_committed = Counter("mao_trace_writer_committed_total", "Trace operations committed", registry=r)
        self.writer_batches = Counter("mao_trace_writer_batches_total", "Trace write batches (one transaction each)",
                                      registry=r)
        self.writer_retries = Counter("mao_trace_writer_retries_total", "Batch retries after transient DB errors",
                                      registry=r)
        self.writer_poisoned = Counter("mao_trace_writer_rejected_total", "Trace operations rejected (isolated)",
                                       registry=r)
        maxmode = {"multiprocess_mode": "livemax"} if self.multiprocess else {}
        self.loop_lag = Gauge("mao_event_loop_lag_seconds", "Most recent event-loop lag sample", registry=r, **maxmode)

    def observe_request(self, method: str, route: str, status: int, seconds: float) -> None:
        self.http_requests.labels(method, route, f"{status // 100}xx").inc()
        self.http_latency.labels(method, route).observe(seconds)

    def collect_db(self, store: Any, tel: Any = None) -> None:
        t0 = time.perf_counter()
        try:
            with store.engine.connect() as c:
                counts = dict(c.execute(select(s.work_items.c.status, func.count()).group_by(s.work_items.c.status)).all())
                oldest = c.execute(select(func.min(s.work_items.c.created_ns)).where(
                    s.work_items.c.status.in_(("queued", "retry_wait")))).scalar_one()
                expired = c.execute(select(func.count()).select_from(s.work_items).where(
                    s.work_items.c.status == "running", s.work_items.c.lease_expires_ns < time.time_ns())).scalar_one()
            for st in ("queued", "running", "retry_wait", "succeeded", "failed", "cancelled", "timed_out",
                       "dead_letter"):
                self.queue_items.labels(st).set(int(counts.get(st, 0)))
            self.queue_oldest_age.set((time.time_ns() - oldest) / 1e9 if oldest else 0.0)
            self.expired_leases.set(int(expired))
            self.db_up.set(1)
        except Exception:
            self.db_up.set(0)
        pool = getattr(store.engine, "pool", None)
        if pool is not None and hasattr(pool, "checkedout"):
            self.db_pool_checked_out.set(pool.checkedout())
        if tel is not None:
            self.span_persist_failures.set(len(tel.store_processor.failures))
        self.scrape_duration.set(time.perf_counter() - t0)

    def render(self) -> bytes:
        if self.multiprocess:
            agg = CollectorRegistry()
            multiprocess.MultiProcessCollector(agg)
            return generate_latest(agg)
        return generate_latest(self.registry)
