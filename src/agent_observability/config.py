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


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    return default if not raw else raw in ("1", "true", "yes")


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
    # D-056: interactive API docs and the OpenAPI schema are unauthenticated; off by default in production
    expose_api_docs: bool = True
    # v1.3 runtime profile
    env: str = "development"  # development | production
    auto_migrate: bool = True
    inprocess_worker: bool = True
    max_request_bytes: int = 1_048_576
    # v1.4 security
    auth_mode: str = ""  # "" = legacy (static MAO_API_TOKEN if set, else dev anonymous) | token | oidc
    allow_fault_injection: bool = True  # False in production: fault injection only on isolated instances
    oidc_issuer: str = ""
    oidc_audience: str = ""
    oidc_jwks_url: str = ""
    capture_payloads: str = "redacted"  # redacted | metadata
    # v1.5 OTLP ingress limits (per credential, per API process)
    otlp_rate_per_s: float = 50.0
    otlp_burst: float = 200.0
    # rc.2 resource quotas (0 disables)
    api_max_inflight: int = 512
    max_spans_per_trace: int = 5000
    model_max_concurrency: int = 8

    def production_problems(self) -> list[str]:
        """Configuration errors that make a production start unsafe (refused at start-up)."""
        p = []
        if self.env != "production":
            return p
        if not self.db_url.startswith("postgresql"):
            p.append("MAO_DB_URL must be PostgreSQL in production (SQLite is development-only)")
        if self.auth_mode not in ("token", "oidc"):
            p.append("MAO_AUTH_MODE must be 'token' or 'oidc' in production (per-principal credentials)")
        if self.api_token:
            p.append("the legacy shared MAO_API_TOKEN is not allowed in production; issue per-principal tokens")
        if self.auth_mode == "oidc" and not (self.oidc_issuer and self.oidc_audience and self.oidc_jwks_url):
            p.append("MAO_OIDC_ISSUER, MAO_OIDC_AUDIENCE and MAO_OIDC_JWKS_URL are required for oidc mode")
        if self.allow_fault_injection:
            p.append("MAO_ALLOW_FAULT_INJECTION must be 0 in production")
        if self.expose_ground_truth:
            p.append("MAO_EXPOSE_GROUND_TRUTH must be off in production")
        if self.auto_migrate:
            p.append("MAO_AUTO_MIGRATE must be 0 in production (run `mao db migrate` as a separate step)")
        if self.inprocess_worker:
            p.append("MAO_INPROCESS_WORKER must be 0 in production (run `mao worker` processes)")
        if self.api_token in ("docker-e2e-token", "ui-test-token", "s3cret", "changeme"):
            p.append("a known test token is configured")
        return p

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
            expose_api_docs=_flag("MAO_EXPOSE_API_DOCS", env.get("MAO_ENV", "development") != "production"),
            env=env.get("MAO_ENV", "development"),
            auto_migrate=_flag("MAO_AUTO_MIGRATE", env.get("MAO_ENV", "development") != "production"),
            inprocess_worker=_flag("MAO_INPROCESS_WORKER", env.get("MAO_ENV", "development") != "production"),
            max_request_bytes=int(env.get("MAO_MAX_REQUEST_BYTES") or 1_048_576),
            auth_mode=env.get("MAO_AUTH_MODE", ""),
            allow_fault_injection=_flag("MAO_ALLOW_FAULT_INJECTION", env.get("MAO_ENV", "development") != "production"),
            oidc_issuer=env.get("MAO_OIDC_ISSUER", ""),
            oidc_audience=env.get("MAO_OIDC_AUDIENCE", ""),
            oidc_jwks_url=env.get("MAO_OIDC_JWKS_URL", ""),
            capture_payloads=env.get("MAO_CAPTURE_PAYLOADS", "redacted"),
            otlp_rate_per_s=float(env.get("MAO_OTLP_RATE_PER_S") or 50),
            otlp_burst=float(env.get("MAO_OTLP_BURST") or 200),
            api_max_inflight=int(env.get("MAO_API_MAX_INFLIGHT") or 512),
            max_spans_per_trace=int(env.get("MAO_MAX_SPANS_PER_TRACE") or 5000),
            model_max_concurrency=int(env.get("MAO_MODEL_MAX_CONCURRENCY") or 8),
            retention_days=_opt_float("MAO_RETENTION_DAYS"),
            retention_mode=env.get("MAO_RETENTION_MODE", "payloads"),
            config_version=env.get("MAO_CONFIG_VERSION", "runtime-v1"),
        )
