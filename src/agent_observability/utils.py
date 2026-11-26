"""Small shared helpers: time, ids, hashing, JSON-safe conversion, redaction."""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

SENSITIVE_KEY_RE = re.compile(r"(api[_-]?key|password|passwd|secret|token|authorization|email|phone|passport|credit[_-]?card)", re.I)
REDACTED = "[REDACTED]"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
MAX_PAYLOAD_CHARS = 20_000


def now_ns() -> int:
    return time.time_ns()


def ns_to_iso(ns: int | None) -> str | None:
    if ns is None:
        return None
    dt = datetime.fromtimestamp(ns / 1e9, tz=UTC)
    return dt.isoformat(timespec="microseconds").replace("+00:00", "Z")


def utc_now_iso() -> str:
    return ns_to_iso(now_ns())  # type: ignore[return-value]


def new_id() -> str:
    return str(uuid.uuid4())


def stable_hash(obj: Any) -> str:
    data = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def to_jsonable(obj: Any) -> Any:
    """Convert pydantic models / dataclasses / sets into JSON-compatible structures."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if hasattr(obj, "model_dump"):
        return to_jsonable(obj.model_dump(mode="json"))
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_jsonable(v) for v in obj]
    if hasattr(obj, "__dict__"):
        return to_jsonable(vars(obj))
    return str(obj)


def redact(obj: Any) -> Any:
    """Recursively redact sensitive keys and e-mail addresses in values."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if SENSITIVE_KEY_RE.search(str(k)):
                out[k] = REDACTED
            else:
                out[k] = redact(v)
        return out
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return EMAIL_RE.sub(REDACTED, obj)
    return obj


def safe_payload(obj: Any) -> Any:
    """JSON-able, redacted and size-limited payload for storage."""
    data = redact(to_jsonable(obj))
    text = json.dumps(data, ensure_ascii=False, default=str)
    if len(text) > MAX_PAYLOAD_CHARS:
        return {"_truncated": True, "_original_chars": len(text), "preview": text[:MAX_PAYLOAD_CHARS]}
    return data
