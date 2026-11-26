"""Platform self-observability: Prometheus metrics (v1.6).

Cardinality rule: labels are bounded enumerations only (route template, method, status class, queue status, kind,
outcome). Tenant, user, trace and item ids are NEVER labels. Process-local counters/histograms come from the API
process; queue/worker state is read from the database at scrape time, so it reflects all worker processes.
"""

from __future__ import annotations

import time
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from sqlalchemy import func, select

from ..storage import schema as s


class PlatformMetrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        r = self.registry
        self.http_requests = Counter("mao_http_requests_total", "HTTP requests", ["method", "route", "status_class"],
                                     registry=r)
        self.http_latency = Histogram("mao_http_request_duration_seconds", "HTTP request latency", ["method", "route"],
                                      buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10), registry=r)
        self.otlp_spans = Counter("mao_otlp_spans_total", "OTLP spans by result", ["result"], registry=r)
        self.auth_denials = Counter("mao_auth_denials_total", "Authentication/authorization denials", ["kind"],
                                    registry=r)
        self.queue_items = Gauge("mao_queue_items", "Work items by status (all workers)", ["status"], registry=r)
        self.queue_oldest_age = Gauge("mao_queue_oldest_queued_age_seconds", "Age of the oldest claimable item",
                                      registry=r)
        self.expired_leases = Gauge("mao_queue_running_with_expired_lease", "Running items whose lease expired",
                                    registry=r)
        self.db_pool_checked_out = Gauge("mao_db_pool_checked_out", "DB connections checked out (API process)",
                                         registry=r)
        self.db_up = Gauge("mao_db_up", "1 if the database answered the scrape query", registry=r)
        self.span_persist_failures = Gauge("mao_span_persistence_failures", "Span persistence failures (API process)",
                                           registry=r)
        self.scrape_duration = Gauge("mao_metrics_scrape_seconds", "Time to collect DB-derived metrics", registry=r)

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
        return generate_latest(self.registry)
