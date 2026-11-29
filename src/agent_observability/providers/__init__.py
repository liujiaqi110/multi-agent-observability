"""Model providers: mock (default), ollama, openai_compatible."""

from __future__ import annotations

from ..config import Settings
from .base import ModelProvider, ModelResponse, ProviderError
from .mock import MockProvider
from .real import OllamaProvider, OpenAICompatibleProvider


def make_provider(settings: Settings, name: str | None = None) -> ModelProvider:
    """rc.2: real providers are wrapped by the per-(provider, model) concurrency quota (providers/limits.py)."""
    from .limits import limit_model_concurrency

    return limit_model_concurrency(_make_provider(settings, name), settings.model_max_concurrency,
                                   db_url=settings.db_url)


def _make_provider(settings: Settings, name: str | None = None) -> ModelProvider:
    name = (name or settings.model_provider or "mock").lower()
    if name == "mock":
        return MockProvider()
    if name == "ollama":
        return OllamaProvider(settings.ollama_base_url, settings.ollama_model)
    if name == "openai_compatible":
        return OpenAICompatibleProvider(
            settings.openai_base_url,
            settings.openai_api_key,
            settings.openai_model,
            settings.openai_price_in_per_1k,
            settings.openai_price_out_per_1k,
        )
    if name == "deepseek":
        if not settings.deepseek_api_key:
            raise ProviderError("deepseek provider requires DEEPSEEK_API_KEY (or MAO_DEEPSEEK_API_KEY)")
        p = OpenAICompatibleProvider(
            settings.deepseek_base_url,
            settings.deepseek_api_key,
            settings.deepseek_model,
            settings.deepseek_price_in_per_1k,
            settings.deepseek_price_out_per_1k,
        )
        p.name = "deepseek"
        return p
    raise ProviderError(f"unknown provider {name}")


__all__ = ["ModelProvider", "ModelResponse", "ProviderError", "MockProvider", "OllamaProvider",
           "OpenAICompatibleProvider", "make_provider"]
