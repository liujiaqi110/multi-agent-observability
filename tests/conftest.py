from __future__ import annotations

import pytest

from agent_observability.aio_compat import install_event_loop_policy
from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.providers import MockProvider

install_event_loop_policy()  # D-060: async psycopg cannot use the Windows ProactorEventLoop


@pytest.fixture()
def ctx(tmp_path):
    settings = Settings(db_url=f"sqlite:///{(tmp_path / 'mao.db').as_posix()}",
                        ground_truth_db_url=f"sqlite:///{(tmp_path / 'gt.db').as_posix()}")
    c = build_context(settings)
    yield c
    c.tel.shutdown()
    c.store.engine.dispose()
    c.gt_store.engine.dispose()


@pytest.fixture()
def mock():
    return MockProvider()


NORMAL_REQUEST = ("Plan a 4-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. "
                  "Interests: food and culture. Hotel at least 3 stars.")
