"""Runtime configuration loaded from environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (does not override already-set variables)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def _default_sqlite(name: str) -> str:
    data_dir = PROJECT_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{(data_dir / name).as_posix()}"


def _opt_float(name: str) -> float | None:
    raw = os.environ.get(name, "").strip()
    return float(raw) if raw else None


@dataclass(frozen=True)
class Settings:
    db_url: str
    ground_truth_db_url: str
    model_provider: str = "mock"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    openai_base_url: str = ""
    openai_api_key: str = field(default="", repr=False)
    openai_model: str = ""
    openai_price_in_per_1k: float | None = None
    openai_price_out_per_1k: float | None = None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_api_key: str = field(default="", repr=False)
    deepseek_model: str = "deepseek-chat"
    deepseek_price_in_per_1k: float | None = None
    deepseek_price_out_per_1k: float | None = None
    otlp_endpoint: str = ""
    api_token: str = field(default="", repr=False)
    retention_days: float | None = None
    retention_mode: str = "payloads"
    config_version: str = "runtime-v1"
    # R-001: injected-fault labels are only served when explicitly enabled (never during blind annotation)
    expose_ground_truth: bool = False

    @classmethod
    def from_env(cls) -> Settings:
        _load_dotenv(PROJECT_ROOT / ".env")
        env = os.environ
        return cls(
            db_url=env.get("MAO_DB_URL") or _default_sqlite("mao.db"),
            ground_truth_db_url=env.get("MAO_GROUND_TRUTH_DB_URL") or _default_sqlite("ground_truth.db"),
            model_provider=env.get("MAO_MODEL_PROVIDER", "mock") or "mock",
            ollama_base_url=env.get("MAO_OLLAMA_BASE_URL", "http://localhost:11434"),
            ollama_model=env.get("MAO_OLLAMA_MODEL", "qwen2.5:7b"),
            openai_base_url=env.get("MAO_OPENAI_BASE_URL", ""),
            openai_api_key=env.get("MAO_OPENAI_API_KEY", ""),
            openai_model=env.get("MAO_OPENAI_MODEL", ""),
            openai_price_in_per_1k=_opt_float("MAO_OPENAI_PRICE_IN_PER_1K"),
            openai_price_out_per_1k=_opt_float("MAO_OPENAI_PRICE_OUT_PER_1K"),
            deepseek_base_url=env.get("MAO_DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            deepseek_api_key=env.get("MAO_DEEPSEEK_API_KEY") or env.get("DEEPSEEK_API_KEY", ""),
            deepseek_model=env.get("MAO_DEEPSEEK_MODEL", "deepseek-chat"),
            deepseek_price_in_per_1k=_opt_float("MAO_DEEPSEEK_PRICE_IN_PER_1K"),
            deepseek_price_out_per_1k=_opt_float("MAO_DEEPSEEK_PRICE_OUT_PER_1K"),
            otlp_endpoint=env.get("MAO_OTLP_ENDPOINT", ""),
            api_token=env.get("MAO_API_TOKEN", ""),
            expose_ground_truth=env.get("MAO_EXPOSE_GROUND_TRUTH", "").lower() in ("1", "true", "yes"),
            retention_days=_opt_float("MAO_RETENTION_DAYS"),
            retention_mode=env.get("MAO_RETENTION_MODE", "payloads"),
            config_version=env.get("MAO_CONFIG_VERSION", "runtime-v1"),
        )
