"""API in-flight request limit (rc.2 resource quota, ADR-003 §2.5).

Pure ASGI, outermost: when ``limit`` requests are already being served by this process, a new request is refused
immediately with ``503`` + ``Retry-After`` instead of queueing without bound inside the event loop (which turns
overload into unbounded latency and memory). Health/readiness probes and ``/metrics`` are exempt so that
orchestrators can still observe an overloaded process. ``limit <= 0`` disables the check.

The counter is per process (each API replica protects itself); it is not a tenant quota -- tenant fairness is the
queue's per-tenant running limit and the OTLP per-credential rate limit.
"""

from __future__ import annotations

import json

EXEMPT = frozenset({"/api/health", "/api/ready", "/metrics"})


class InflightLimitMiddleware:
    def __init__(self, app, limit: int, *, retry_after_s: int = 1, metrics=None):
        self.app = app
        self.limit = limit
        self.retry_after_s = retry_after_s
        self.metrics = metrics
        self.inflight = 0
        self.max_seen = 0
        self.rejected = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or self.limit <= 0 or scope.get("path", "") in EXEMPT:
            return await self.app(scope, receive, send)
        if self.inflight >= self.limit:  # single-threaded event loop: check + increment cannot interleave
            self.rejected += 1
            if self.metrics is not None:
                self.metrics.api_overload.inc()
            body = json.dumps({"error": {"code": "overloaded",
                                         "message": f"server busy ({self.limit} requests in flight); retry later"}}
                              ).encode()
            await send({"type": "http.response.start", "status": 503,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode()),
                                    (b"retry-after", str(self.retry_after_s).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        self.inflight += 1
        self.max_seen = max(self.max_seen, self.inflight)
        if self.metrics is not None:
            self.metrics.api_inflight.set(self.inflight)
        try:
            await self.app(scope, receive, send)
        finally:
            self.inflight -= 1
            if self.metrics is not None:
                self.metrics.api_inflight.set(self.inflight)
