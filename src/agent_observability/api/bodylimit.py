"""Bounded request bodies for requests WITHOUT Content-Length (chunked transfer). R3-006: the header-based check alone
let a chunked body of any size through, and ``await request.body()`` read it fully into memory.

Pure ASGI: the body is buffered up to ``limit + 1`` bytes before the application runs; over the limit -> 413 without
reading further; otherwise the buffered body is replayed to the application unchanged."""

from __future__ import annotations

import json


class BodyLimitMiddleware:
    def __init__(self, app, default_limit: int, path_limits: dict[str, int] | None = None):
        self.app = app
        self.default_limit = default_limit
        self.path_limits = path_limits or {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        headers = {k.lower(): v for k, v in scope.get("headers") or []}
        limit = self.path_limits.get(scope.get("path", ""), self.default_limit)
        if b"content-length" in headers:
            return await self.app(scope, receive, send)  # length-framed: checked by the header-based middleware
        chunks, total, more = [], 0, True
        while more:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            body = msg.get("body", b"")
            total += len(body)
            if total > limit:
                payload = json.dumps({"error": {"code": "request_too_large",
                                                "message": f"body exceeds {limit} bytes"}}).encode()
                await send({"type": "http.response.start", "status": 413,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(payload)).encode())]})
                await send({"type": "http.response.body", "body": payload})
                return
            chunks.append(body)
            more = msg.get("more_body", False)
        buffered = b"".join(chunks)
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": buffered, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)
