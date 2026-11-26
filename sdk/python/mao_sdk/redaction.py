"""Client-side redaction applied to every exported attribute value (defence before data leaves the application;
the platform redacts again on ingest)."""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"
KEY_RE = re.compile(r"(api[_-]?key|password|passwd|secret|token|authorization|credit[_-]?card)", re.I)
VALUE_RE = re.compile(
    r"(Bearer\s+[A-Za-z0-9._~+/=-]{10,})|(sk-[A-Za-z0-9_-]{16,})|(mao_[0-9a-f]{16}_[A-Za-z0-9_-]{20,})"
    r"|(eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})|(AKIA[0-9A-Z]{16})"
    r"|([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: (REDACTED if KEY_RE.search(str(k)) and "tokens" not in str(k) else redact(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return VALUE_RE.sub(REDACTED, obj)
    return obj
