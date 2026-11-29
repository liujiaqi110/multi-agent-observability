"""Real model providers: Ollama (local) and OpenAI-compatible HTTP APIs."""

from __future__ import annotations

import ssl
import threading
from typing import Any

import httpx

from .base import ModelResponse, ProviderError, classify_http_error

_SSL: ssl.SSLContext | None = None
_SSL_LOCK = threading.Lock()


def _ssl_context() -> ssl.SSLContext:
    """D-065: ``httpx.AsyncClient()`` builds a new SSLContext and loads the CA bundle synchronously (~0.25 s of CPU on
    the event loop per model call, measured). Build it once per process and share it (SSLContext is thread-safe)."""
    global _SSL
    if _SSL is None:
        with _SSL_LOCK:
            if _SSL is None:
                _SSL = httpx.create_ssl_context()
    return _SSL


async def _client(timeout: float) -> httpx.AsyncClient:
    if _SSL is None:  # first call of the process: build the context off the event loop
        import asyncio

        await asyncio.to_thread(_ssl_context)
    return httpx.AsyncClient(timeout=timeout, verify=_ssl_context())


class OllamaProvider:
    name = "ollama"
    is_mock = False

    def __init__(self, base_url: str, model: str, timeout_s: float = 180.0):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self._digest: str | None = None

    async def model_version(self) -> str:
        if self._digest is None:
            async with await _client(10) as c:
                r = await c.get(f"{self.base_url}/api/tags")
                r.raise_for_status()
                for m in r.json().get("models", []):
                    if m.get("name") == self.model or m.get("model") == self.model:
                        self._digest = m.get("digest", "unknown")[:12]
                        break
                else:
                    raise ProviderError(f"model {self.model} not found in ollama")
        return f"{self.model}@{self._digest}"

    async def complete(self, *, purpose, system, user, json_mode=False, temperature=0.0, seed=None) -> ModelResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "options": {"temperature": temperature, **({"seed": seed} if seed is not None else {})},
        }
        if json_mode:
            body["format"] = "json"
        try:
            async with await _client(self.timeout_s) as c:
                r = await c.post(f"{self.base_url}/api/chat", json=body)
                r.raise_for_status()
                data = r.json()
        except httpx.HTTPError as exc:
            raise classify_http_error(exc, "ollama") from exc
        version = await self.model_version()
        return ModelResponse(
            text=data.get("message", {}).get("content", ""),
            model=version,
            input_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            cost=None,  # local inference: no pricing configured
            raw={"total_duration_ns": data.get("total_duration"), "done_reason": data.get("done_reason")},
        )


class OpenAICompatibleProvider:
    name = "openai_compatible"
    is_mock = False

    def __init__(self, base_url: str, api_key: str, model: str, price_in_per_1k: float | None = None,
                 price_out_per_1k: float | None = None, timeout_s: float = 120.0):
        if not base_url or not model:
            raise ProviderError("openai_compatible provider requires MAO_OPENAI_BASE_URL and MAO_OPENAI_MODEL")
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model = model
        self.price_in = price_in_per_1k
        self.price_out = price_out_per_1k
        self.timeout_s = timeout_s

    async def complete(self, *, purpose, system, user, json_mode=False, temperature=0.0, seed=None) -> ModelResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": temperature,
        }
        if seed is not None:
            body["seed"] = seed
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        try:
            async with await _client(self.timeout_s) as c:
                r = await c.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                r.raise_for_status()
                data = r.json()
        except httpx.HTTPError as exc:  # message never includes the API key (headers are not echoed)
            raise classify_http_error(exc, "openai-compatible") from exc
        usage = data.get("usage") or {}
        tin, tout = usage.get("prompt_tokens"), usage.get("completion_tokens")
        cost = None
        if self.price_in is not None and self.price_out is not None and tin is not None and tout is not None:
            cost = round(tin / 1000 * self.price_in + tout / 1000 * self.price_out, 8)
        return ModelResponse(
            text=data["choices"][0]["message"]["content"] or "",
            model=data.get("model", self.model),
            input_tokens=tin,
            output_tokens=tout,
            cost=cost,
        )
