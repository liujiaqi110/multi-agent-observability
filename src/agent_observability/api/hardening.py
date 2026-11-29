"""Request sanity and security response headers (rc.2, found by OWASP ZAP; D-057). Pure ASGI, one layer.

* NUL characters cannot be stored by PostgreSQL text columns; a NUL in the path, the query string or a JSON body used to
  reach the database and come back as a 500 (internal error exposed, cheap error amplification). They are rejected
  with 400 before any handler runs. JSON bodies are only inspected up to ``json_limit`` bytes (larger bodies are
  refused by the body-size limits anyway); protobuf (OTLP) bodies are binary and are not inspected here.
* Every response gets ``X-Content-Type-Options: nosniff``, ``Cross-Origin-Resource-Policy: same-origin``,
  ``X-Frame-Options: DENY`` and ``Referrer-Policy: no-referrer``; API responses additionally ``Cache-Control:
  no-store`` (tenant data must not be cached by intermediaries) and the web UI a restrictive Content-Security-Policy.
"""

from __future__ import annotations

import json
import re
from urllib.parse import unquote_to_bytes

API_PREFIXES = ("/api", "/v1", "/metrics")
_NUL_ESCAPE = re.compile(rb"\\u0000", re.IGNORECASE)
COMMON = [(b"x-content-type-options", b"nosniff"), (b"cross-origin-resource-policy", b"same-origin"),
          (b"x-frame-options", b"DENY"), (b"referrer-policy", b"no-referrer")]
API_ONLY = [(b"cache-control", b"no-store")]
UI_CSP = (b"content-security-policy", b"default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                                      b"frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'")


def _has_nul(raw: bytes) -> bool:
    return b"\x00" in raw or b"\x00" in unquote_to_bytes(raw)


class HardeningMiddleware:
    def __init__(self, app, json_limit: int):
        self.app = app
        self.json_limit = json_limit

    async def _reject(self, send, msg: str) -> None:
        body = json.dumps({"error": {"code": "invalid_input", "message": msg}}).encode()
        await send({"type": "http.response.start", "status": 400,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                *COMMON, *API_ONLY]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        raw_path = scope.get("raw_path") or path.encode()
        if "\x00" in path or _has_nul(raw_path) or _has_nul(scope.get("query_string") or b""):
            return await self._reject(send, "NUL characters are not allowed in the path or query")
        is_api = path.startswith(API_PREFIXES)
        extra = COMMON + (API_ONLY if is_api else [UI_CSP])

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                have = {k.lower() for k, _ in message.get("headers", [])}
                message = {**message, "headers": [*message.get("headers", []),
                                                  *[(k, v) for k, v in extra if k not in have]]}
            await send(message)

        headers = {k.lower(): v for k, v in scope.get("headers") or []}
        ctype = headers.get(b"content-type", b"").lower()
        clen = headers.get(b"content-length")
        inspect = (scope.get("method") in ("POST", "PUT", "PATCH") and b"json" in ctype
                   and (clen is None or int(clen) <= self.json_limit))
        if not inspect:
            return await self.app(scope, receive, send_with_headers)
        chunks, total = [], 0
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            chunks.append(msg.get("body", b""))
            total += len(chunks[-1])
            more = msg.get("more_body", False)
            if total > self.json_limit or not more:
                break
        body = b"".join(chunks)
        if b"\x00" in body or _NUL_ESCAPE.search(body):
            return await self._reject(send, "NUL characters are not allowed in JSON bodies")
        # D-061: "more body follows" is the flag of the LAST chunk read. It used to be "total > limit", which made the
        # application wait forever for a body that had already ended when the last chunk crossed the limit.
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": more}
            return await receive()

        await self.app(scope, replay, send_with_headers)
