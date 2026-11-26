"""D-052: work payload depth/size is limited explicitly; the earlier protection depended on the JSON parser's
recursion limit and a 3000-level payload was accepted on Linux (Python 3.12.16) while rejected on Windows."""

from __future__ import annotations

import pytest

from agent_observability.api.app import json_shape_problem
from tests.security.test_v14_security import Env


@pytest.fixture()
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.close()


def _nested(n: int) -> dict:
    v: object = "x"
    for _ in range(n):
        v = {"a": v}
    return {"request": "Plan a trip", "extra": v}


def test_depth_limit_is_enforced_independently_of_the_parser(env):
    h = env.h("acme:operator")
    assert env.client.post("/api/v2/work", json={"kind": "run_task", "payload": _nested(40)}, headers=h).status_code == 422
    assert env.client.post("/api/v2/work", json={"kind": "run_task", "payload": _nested(10)}, headers=h).status_code == 200


def test_node_limit_and_iterative_check():
    assert json_shape_problem({"a": list(range(30_000))}, max_depth=32, max_nodes=20_000)
    assert json_shape_problem(_nested(5000), max_depth=32, max_nodes=20_000)  # no RecursionError
    assert json_shape_problem(_nested(5), max_depth=32, max_nodes=20_000) is None


def test_validation_errors_do_not_echo_the_input(env):
    marker = "do-not-echo-" + "q" * 20
    r = env.client.post("/api/v2/work", json={"kind": "run_task", "priority": marker}, headers=env.h("acme:operator"))
    assert r.status_code == 422 and marker not in r.text
    assert r.json()["error"]["code"] == "validation_error" and r.json()["detail"][0]["loc"][-1] == "priority"


def test_extremely_deep_payload_is_rejected_not_500(env):
    deep = '{"kind": "run_task", "payload": ' + '{"a": ' * 3000 + "null" + "}" * 3000 + "}"
    r = env.client.post("/api/v2/work", content=deep, headers=env.h("acme:operator", **{"content-type": "application/json"}))
    assert r.status_code in (400, 422), r.status_code
