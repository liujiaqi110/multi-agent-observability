"""v1.5 model gateway: routing, timeouts, retries, circuit breaker, boundary-safe fallback, atomic budgets."""

from __future__ import annotations

import asyncio
import random

import pytest

from agent_observability.gateway.core import (
    BudgetExhausted,
    BudgetLedger,
    CircuitBreaker,
    GatewayError,
    ModelGateway,
    Route,
)
from agent_observability.providers.base import ModelResponse, ProviderError


class Fake:
    is_mock = True

    def __init__(self, name: str, script: list, delay: float = 0.0, usage=(10, 5)):
        self.name, self.model, self.script, self.delay, self.usage, self.calls = name, f"{name}-m", list(script), delay, usage, 0

    async def complete(self, **kw) -> ModelResponse:
        self.calls += 1
        await asyncio.sleep(self.delay)
        step = self.script.pop(0) if self.script else "ok"
        if step == "ok":
            return ModelResponse(text="ok", model=self.model, input_tokens=self.usage[0], output_tokens=self.usage[1])
        if step == "nousage":
            return ModelResponse(text="ok", model=self.model)
        if step == "hang":
            await asyncio.sleep(10)
        raise step


R503 = ProviderError("503", code="upstream_error", retryable=True, status=503)
R400 = ProviderError("400", code="bad_request", retryable=False, status=400)
KW = {"purpose": "p", "system": "s", "user": "u"}


def route(name, prov, boundary="local", **kw):
    return Route(name, prov, boundary, backoff_s=0.001, **kw)


async def test_retry_then_success_and_no_retry_on_4xx():
    p = Fake("a", [R503, R503, "ok"])
    gw = ModelGateway({"a": route("a", p, max_retries=2)}, "a", rng=random.Random(1))
    r = await gw.complete(**KW)
    assert r.text == "ok" and p.calls == 3 and r.raw["gateway"]["attempts"] == 3
    q = Fake("b", [R400])
    gw2 = ModelGateway({"b": route("b", q, max_retries=5)}, "b")
    with pytest.raises(ProviderError) as e:
        await gw2.complete(**KW)
    assert e.value.code == "bad_request" and q.calls == 1


async def test_timeout_is_retryable_and_bounded():
    p = Fake("a", ["hang", "hang", "hang"])
    gw = ModelGateway({"a": route("a", p, timeout_s=0.05, max_retries=1)}, "a")
    with pytest.raises(GatewayError) as e:
        await gw.complete(**KW)
    assert e.value.code == "all_routes_failed" and p.calls == 2


async def test_fallback_only_within_the_same_data_boundary():
    local, local2, ext = Fake("l1", [R503] * 10), Fake("l2", []), Fake("ext", [])
    with pytest.raises(GatewayError) as e:  # cross-boundary fallback is a configuration error, never silent
        ModelGateway({"l1": route("l1", local), "ext": route("ext", ext, boundary="external:vendor")}, "l1", ["ext"])
    assert e.value.code == "config_error"
    gw = ModelGateway({"l1": route("l1", local, max_retries=0), "l2": route("l2", local2)}, "l1", ["l2"])
    r = await gw.complete(**KW)
    assert r.raw["gateway"]["route"] == "l2" and r.raw["gateway"]["fallback_used"] and ext.calls == 0


def test_circuit_breaker_states():
    t = [0.0]
    b = CircuitBreaker(threshold=2, reset_s=10, clock=lambda: t[0])
    assert b.allow()
    b.failure()
    assert b.state == "closed" and b.allow()
    b.failure()
    assert b.state == "open" and not b.allow()
    t[0] = 11
    assert b.allow() and b.state == "half_open"
    assert not b.allow()  # only one probe while half-open
    b.failure()
    assert b.state == "open" and not b.allow()
    t[0] = 22
    assert b.allow()
    b.success()
    assert b.state == "closed" and b.allow()


async def test_open_breaker_skips_route_and_4xx_does_not_wedge_half_open():
    bad = Fake("a", [R503] * 10)
    good = Fake("b", [])
    gw = ModelGateway({"a": route("a", bad, max_retries=0, breaker=CircuitBreaker(threshold=1, reset_s=999)),
                       "b": route("b", good)}, "a", ["b"])
    await gw.complete(**KW)
    calls_before = bad.calls
    await gw.complete(**KW)
    assert bad.calls == calls_before  # breaker open: primary not called at all
    t = [0.0]
    br = CircuitBreaker(threshold=1, reset_s=1, clock=lambda: t[0])
    br.failure()
    t[0] = 2
    q = Fake("c", [R400, "ok"])
    gw2 = ModelGateway({"c": route("c", q, breaker=br)}, "c")
    with pytest.raises(ProviderError):
        await gw2.complete(**KW)  # half-open probe answered with 4xx -> service healthy -> closed
    assert br.state == "closed" and (await gw2.complete(**KW)).text == "ok"


async def test_budget_reservations_are_atomic_under_concurrency(ctx):
    led = BudgetLedger(ctx.store)
    led.set_limit("acme|*", limit_tokens=10_000)
    p = Fake("a", [], delay=0.01, usage=(100, 50))
    rt = route("a", p, max_concurrency=50, max_output_tokens=400)
    gw = ModelGateway({"a": rt}, "a", budgets=led, budget_scope="acme|*", price_version="v-test")
    est = rt.estimate("s", "u")[0]
    results = await asyncio.gather(*(gw.complete(**KW) for _ in range(60)), return_exceptions=True)
    ok = [r for r in results if isinstance(r, ModelResponse)]
    refused = [r for r in results if isinstance(r, BudgetExhausted)]
    assert len(ok) + len(refused) == 60 and refused
    b = led.get("acme|*")
    assert b["reserved_tokens"] == 0  # everything settled or released
    assert b["spent_tokens"] == 150 * len(ok)  # settled with REPORTED usage, not the estimate
    assert len(ok) <= 10_000 // est + 1  # concurrent reservations never overshoot the limit by more than settled slack


async def test_unknown_usage_charges_estimate_and_cost_stays_unknown(ctx):
    led = BudgetLedger(ctx.store)
    led.set_limit("t|*", limit_tokens=100_000)
    rt = route("a", Fake("a", ["nousage"]), price_in_per_1k=None, price_out_per_1k=None)
    gw = ModelGateway({"a": rt}, "a", budgets=led, budget_scope="t|*")
    r = await gw.complete(**KW)
    assert r.cost is None and r.raw["gateway"]["usage_status"] == "unknown" and r.raw["gateway"]["cost_status"] == "unknown"
    assert led.get("t|*")["spent_tokens"] == rt.estimate("s", "u")[0]
    priced = route("p", Fake("p", []), price_in_per_1k=1.0, price_out_per_1k=2.0)
    r2 = await ModelGateway({"p": priced}, "p").complete(**KW)
    assert r2.cost == pytest.approx(10 / 1000 * 1.0 + 5 / 1000 * 2.0) and r2.raw["gateway"]["cost_status"] == "computed"


async def test_failed_call_releases_reservation(ctx):
    led = BudgetLedger(ctx.store)
    led.set_limit("x|*", limit_tokens=5000)
    gw = ModelGateway({"a": route("a", Fake("a", [R503] * 5), max_retries=0)}, "a", budgets=led, budget_scope="x|*")
    with pytest.raises(GatewayError):
        await gw.complete(**KW)
    b = led.get("x|*")
    assert b["reserved_tokens"] == 0 and b["spent_tokens"] == 0


@pytest.mark.real_model
async def test_gateway_over_local_ollama(ctx):
    from agent_observability.providers import make_provider

    led = BudgetLedger(ctx.store)
    led.set_limit("local|*", limit_tokens=50_000)
    gw = ModelGateway({"ollama": Route("ollama", make_provider(ctx.settings, "ollama"), "local", timeout_s=120)},
                      "ollama", budgets=led, budget_scope="local|*", price_version="prices-2026-11-27-unset")
    r = await gw.complete(purpose="t", system="Reply with one word.", user="Say ok.")
    assert r.text and r.raw["gateway"]["usage_status"] == "reported"
    assert led.get("local|*")["spent_tokens"] == (r.input_tokens or 0) + (r.output_tokens or 0)


def test_gate_undecided_target_metric_is_inconclusive_not_pass():
    """D-038: a target metric whose values are all undecided (judge timeout / parse failure) used to yield passed=True."""
    from agent_observability.benchmark.gate import compare_runs

    def run(rid, verdict):
        return {"id": rid, "dataset_version": "d", "config": {"seeds": [1], "limit": None},
                "samples": [{"sample_id": f"s{i}", "metrics": {"judge_quality": verdict, "task_success": "pass"},
                             "attribution": {}, "duration_ms": 10.0} for i in range(30)]}

    gates = {"min_paired_samples": 20, "metrics": [{"metric": "judge_quality", "role": "target", "max_regression": 0.0},
                                                   {"metric": "task_success", "role": "non_target", "max_regression": 0.0}]}
    r = compare_runs(run("b", "inconclusive"), run("c", "inconclusive"), gates)
    assert r["verdict"] == "INCONCLUSIVE" and r["passed"] is False
    ok = compare_runs(run("b", "pass"), run("c", "pass"), gates)
    assert ok["verdict"] == "PASS" and ok["passed"] is True
    bad = run("c", "pass")
    for s in bad["samples"][:10]:
        s["metrics"]["task_success"] = "fail"
    assert compare_runs(run("b", "pass"), bad, gates)["verdict"] == "FAIL"
    half = run("c", "pass")
    for s in half["samples"][:15]:
        s["metrics"]["judge_quality"] = "inconclusive"  # 50 % undecided: the metric would look perfect on the rest
    r_half = compare_runs(run("b", "pass"), half, gates)
    assert r_half["verdict"] == "INCONCLUSIVE"
    assert next(c for c in r_half["checks"] if c["metric"] == "judge_quality")["decisive_fraction"] == 0.5
    fatal = compare_runs(run("b", "pass"), {**run("c", "pass"), "dataset_version": "other"}, gates)
    assert fatal["verdict"] == "INCONCLUSIVE" and not fatal["passed"]
