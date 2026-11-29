"""Process-wide wiring of settings, stores and telemetry."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from .config import Settings
from .storage.store import GroundTruthStore, Store
from .telemetry.core import Telemetry


@dataclass
class AppContext:
    settings: Settings
    store: Store
    gt_store: GroundTruthStore
    tel: Telemetry


def build_context(settings: Settings | None = None) -> AppContext:
    settings = settings or Settings.from_env()
    from .utils import set_capture_mode

    set_capture_mode(settings.capture_payloads)
    store = Store(settings.db_url, auto_migrate=settings.auto_migrate)
    gt = GroundTruthStore(settings.ground_truth_db_url)
    tel = Telemetry(store, otlp_endpoint=settings.otlp_endpoint or None,
                    max_spans_per_trace=settings.max_spans_per_trace)
    return AppContext(settings, store, gt, tel)


@lru_cache(maxsize=1)
def default_context() -> AppContext:
    return build_context()
