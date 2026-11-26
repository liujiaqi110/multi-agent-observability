"""Model provider abstraction."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ModelResponse:
    text: str
    model: str
    input_tokens: int | None = None  # None when the provider does not report usage
    output_tokens: int | None = None
    cost: float | None = None  # None when no pricing is configured
    raw: dict[str, Any] = field(default_factory=dict)


class ModelProvider(Protocol):
    name: str
    model: str
    is_mock: bool

    async def complete(
        self,
        *,
        purpose: str,
        system: str,
        user: str,
        json_mode: bool = False,
        temperature: float = 0.0,
        seed: int | None = None,
    ) -> ModelResponse: ...


class ProviderError(RuntimeError):
    """Structured provider failure (v1.5). ``retryable`` is True for timeouts, connection errors, HTTP 429 and 5xx;
    False for 4xx (bad request, auth) and configuration errors."""

    def __init__(self, message: str, *, code: str = "provider_error", retryable: bool = False,
                 status: int | None = None):
        super().__init__(message)
        self.code, self.retryable, self.status = code, retryable, status


def classify_http_error(exc: Exception, provider: str) -> ProviderError:
    import httpx

    if isinstance(exc, httpx.TimeoutException):
        return ProviderError(f"{provider} timed out", code="timeout", retryable=True)
    if isinstance(exc, httpx.HTTPStatusError):
        st = exc.response.status_code
        retry = st == 429 or st >= 500
        return ProviderError(f"{provider} returned HTTP {st}", code="rate_limited" if st == 429 else
                             ("upstream_error" if st >= 500 else "bad_request"), retryable=retry, status=st)
    if isinstance(exc, httpx.TransportError):
        return ProviderError(f"{provider} connection failed: {type(exc).__name__}", code="connection_error",
                             retryable=True)
    return ProviderError(f"{provider} request failed: {type(exc).__name__}", code="provider_error")
