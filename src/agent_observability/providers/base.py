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
    pass
