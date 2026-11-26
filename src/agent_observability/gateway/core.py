"""Model gateway (v1.5): one ModelProvider facade over configured routes.

Per call: route chain = primary + configured fallbacks **within the same data boundary** (a request is never moved
from a local model to an external API, or between external vendors with different boundaries, by the gateway);
per route: circuit breaker -> budget reservation -> concurrency limit -> timeout -> bounded retries with jittered
backoff (retryable errors only: timeout, connection, HTTP 429/5xx) -> settlement with reported usage.
Costs are computed only from a versioned price table; missing price or usage => cost/usage status "unknown" or
"estimated", never a fabricated number. Streaming is not supported (providers are request/response).
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, insert, select, update
from sqlalchemy.exc import IntegrityError

from ..providers.base import ModelProvider, ModelResponse, ProviderError
from ..storage import schema as s
from ..storage.store import Store
from ..utils import new_id, utc_now_iso


class GatewayError(ProviderError):
    pass


class BudgetExhausted(GatewayError):
    def __init__(self, message: str):
        super().__init__(message, code="budget_exhausted", retryable=False)


# ------------------------------------------------------------------------------ breaker
class CircuitBreaker:
    """closed -> (``threshold`` consecutive failures) -> open -> (``reset_s``) -> half_open: one probe call;
    success closes, failure re-opens."""

    def __init__(self, threshold: int = 5, reset_s: float = 30.0, clock=time.monotonic):
        self.threshold, self.reset_s, self.clock = threshold, reset_s, clock
        self.state, self.failures, self.opened_at, self._probe = "closed", 0, 0.0, False

    def allow(self) -> bool:
        if self.state == "open":
            if self.clock() - self.opened_at >= self.reset_s:
                self.state, self._probe = "half_open", False
            else:
                return False
        if self.state == "half_open":
            if self._probe:
                return False
            self._probe = True
        return True

    def success(self) -> None:
        self.state, self.failures, self._probe = "closed", 0, False

    def abandon_probe(self) -> None:
        """The probe call ended without an outcome (cancelled): allow another probe later."""
        if self.state == "half_open":
            self._probe = False

    def failure(self) -> None:
        self.failures += 1
        if self.state == "half_open" or self.failures >= self.threshold:
            self.state, self.opened_at, self._probe = "open", self.clock(), False


# ------------------------------------------------------------------------------- budget
class BudgetLedger:
    """Atomic reservations: a single conditional UPDATE adds the ESTIMATE only if spent + reserved + estimate stays
    within the limit, so concurrent reservations never overshoot (row lock on PostgreSQL, database lock on SQLite).
    Settlement charges the ACTUAL usage: when a call uses more than its estimate (providers do not enforce
    ``max_output_tokens``), spent can exceed the limit by that call's estimation error; every later reservation is then
    refused (R3-008: the earlier "can never overshoot" wording was wrong for actual spend)."""

    def __init__(self, store: Store):
        self.engine = store.engine

    def set_limit(self, scope: str, *, limit_tokens: int | None = None, limit_cost: float | None = None) -> None:
        row = {"scope": scope, "limit_tokens": limit_tokens, "limit_cost": limit_cost, "updated_at": utc_now_iso()}
        try:
            with self.engine.begin() as c:
                c.execute(insert(s.model_budgets).values(**row))
        except IntegrityError:
            with self.engine.begin() as c:
                c.execute(update(s.model_budgets).where(s.model_budgets.c.scope == scope).values(
                    limit_tokens=limit_tokens, limit_cost=limit_cost, updated_at=utc_now_iso()))

    def get(self, scope: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.model_budgets).where(s.model_budgets.c.scope == scope)).first()
            return dict(r._mapping) if r else None

    def reserve(self, scope: str, route: str, est_tokens: int, est_cost: float, price_version: str | None) -> str | None:
        """Returns a reservation id, None when the scope has no budget row (unbudgeted), raises BudgetExhausted."""
        b = s.model_budgets.c
        with self.engine.begin() as c:
            exists = c.execute(select(b.scope).where(b.scope == scope)).first()
            if exists is None:
                return None
            res = c.execute(update(s.model_budgets).where(and_(
                b.scope == scope,
                (b.limit_tokens.is_(None)) | (b.spent_tokens + b.reserved_tokens + est_tokens <= b.limit_tokens),
                (b.limit_cost.is_(None)) | (b.spent_cost + b.reserved_cost + est_cost <= b.limit_cost),
            )).values(reserved_tokens=b.reserved_tokens + est_tokens, reserved_cost=b.reserved_cost + est_cost,
                      updated_at=utc_now_iso()))
            if res.rowcount != 1:
                raise BudgetExhausted(f"budget for {scope} exhausted")
            rid = new_id()
            c.execute(insert(s.model_reservations).values(id=rid, scope=scope, route=route, est_tokens=est_tokens,
                                                          est_cost=est_cost, status="reserved",
                                                          price_version=price_version, created_at=utc_now_iso()))
            return rid

    def settle(self, rid: str | None, actual_tokens: int | None, actual_cost: float | None, usage_status: str) -> None:
        if rid is None:
            return
        with self.engine.begin() as c:
            r = c.execute(select(s.model_reservations).where(and_(s.model_reservations.c.id == rid,
                                                                  s.model_reservations.c.status == "reserved"))).first()
            if r is None:
                return
            tok = actual_tokens if actual_tokens is not None else r.est_tokens  # unknown usage -> charge the estimate
            cost = actual_cost if actual_cost is not None else r.est_cost
            b = s.model_budgets.c
            c.execute(update(s.model_budgets).where(b.scope == r.scope).values(
                reserved_tokens=b.reserved_tokens - r.est_tokens, reserved_cost=b.reserved_cost - r.est_cost,
                spent_tokens=b.spent_tokens + tok, spent_cost=b.spent_cost + cost, updated_at=utc_now_iso()))
            c.execute(update(s.model_reservations).where(s.model_reservations.c.id == rid).values(
                status="settled", actual_tokens=actual_tokens, actual_cost=actual_cost, usage_status=usage_status,
                settled_at=utc_now_iso()))

    def release(self, rid: str | None) -> None:
        if rid is None:
            return
        with self.engine.begin() as c:
            r = c.execute(select(s.model_reservations).where(and_(s.model_reservations.c.id == rid,
                                                                  s.model_reservations.c.status == "reserved"))).first()
            if r is None:
                return
            b = s.model_budgets.c
            c.execute(update(s.model_budgets).where(b.scope == r.scope).values(
                reserved_tokens=b.reserved_tokens - r.est_tokens, reserved_cost=b.reserved_cost - r.est_cost,
                updated_at=utc_now_iso()))
            c.execute(update(s.model_reservations).where(s.model_reservations.c.id == rid).values(
                status="released", settled_at=utc_now_iso()))


# ------------------------------------------------------------------------------- routes
@dataclass
class Route:
    name: str
    provider: ModelProvider
    boundary: str  # data boundary, e.g. "local" or "external:deepseek"
    timeout_s: float = 60.0
    max_concurrency: int = 4
    max_retries: int = 2
    backoff_s: float = 0.5
    price_in_per_1k: float | None = None
    price_out_per_1k: float | None = None
    max_output_tokens: int = 1024  # used only for the reservation estimate
    breaker: CircuitBreaker = field(default_factory=CircuitBreaker)
    _sem: asyncio.Semaphore | None = None

    def sem(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.max_concurrency)
        return self._sem

    def estimate(self, system: str, user: str) -> tuple[int, float]:
        text = system + user
        non_ascii = sum(1 for ch in text if ord(ch) > 127)  # CJK etc.: ~1 token per character (R3-008)
        tin = (len(text) - non_ascii) // 3 + non_ascii + 16
        tok = tin + self.max_output_tokens
        if self.price_in_per_1k is None or self.price_out_per_1k is None:
            return tok, 0.0
        return tok, tin / 1000 * self.price_in_per_1k + self.max_output_tokens / 1000 * self.price_out_per_1k


class ModelGateway:
    is_mock = False

    def __init__(self, routes: dict[str, Route], primary: str, fallbacks: list[str] | None = None, *,
                 budgets: BudgetLedger | None = None, budget_scope: str | None = None, price_version: str | None = None,
                 rng: random.Random | None = None):
        if primary not in routes:
            raise GatewayError(f"unknown primary route {primary}", code="config_error")
        self.routes, self.primary = routes, primary
        bnd = routes[primary].boundary
        bad = [f for f in fallbacks or [] if routes[f].boundary != bnd]
        if bad:  # refused at configuration time, not silently skipped
            raise GatewayError(f"fallback routes {bad} cross the data boundary {bnd}", code="config_error")
        self.fallbacks = list(fallbacks or [])
        self.budgets, self.scope, self.price_version = budgets, budget_scope, price_version
        self.rng = rng or random.Random()
        p = routes[primary].provider
        self.name, self.model = f"gateway:{p.name}", p.model
        self.is_mock = getattr(p, "is_mock", False)
        self.calls: list[dict[str, Any]] = []

    async def complete(self, *, purpose: str, system: str, user: str, json_mode: bool = False,
                       temperature: float = 0.0, seed: int | None = None) -> ModelResponse:
        errors: list[str] = []
        for name in [self.primary] + self.fallbacks:
            route = self.routes[name]
            if not route.breaker.allow():
                errors.append(f"{name}: circuit_open")
                continue
            est_tok, est_cost = route.estimate(system, user)
            rid = self.budgets.reserve(self.scope, name, est_tok, est_cost, self.price_version) \
                if (self.budgets and self.scope) else None
            attempt = 0
            try:
                while True:
                    attempt += 1
                    try:
                        async with route.sem():
                            resp = await asyncio.wait_for(route.provider.complete(
                                purpose=purpose, system=system, user=user, json_mode=json_mode,
                                temperature=temperature, seed=seed), timeout=route.timeout_s)
                        break
                    except TimeoutError as exc:
                        err: ProviderError = ProviderError(f"{name} timed out after {route.timeout_s}s",
                                                           code="timeout", retryable=True)
                        err.__cause__ = exc
                    except ProviderError as exc:
                        err = exc
                    if not err.retryable or attempt > route.max_retries:
                        raise err
                    await asyncio.sleep(route.backoff_s * 2 ** (attempt - 1) + self.rng.uniform(0, route.backoff_s))
            except BaseException as exc:
                if not isinstance(exc, ProviderError):
                    # R3-009: cancellation / unexpected errors must not leak the reservation or wedge a half-open probe
                    route.breaker.abandon_probe()
                    if self.budgets:
                        self.budgets.release(rid)
                    raise
                if exc.retryable:
                    route.breaker.failure()
                else:  # the service answered (e.g. 4xx): it is healthy; never leave a half-open probe hanging
                    route.breaker.success()
                if self.budgets:
                    self.budgets.release(rid)
                errors.append(f"{name}: {exc.code}")
                self.calls.append({"route": name, "ok": False, "attempts": attempt, "error": exc.code})
                if not exc.retryable:
                    raise
                continue
            route.breaker.success()
            tin, tout = resp.input_tokens, resp.output_tokens
            usage_status = "reported" if (tin is not None and tout is not None) else "unknown"
            cost = resp.cost
            if cost is None and usage_status == "reported" and route.price_in_per_1k is not None \
                    and route.price_out_per_1k is not None:
                cost = round(tin / 1000 * route.price_in_per_1k + tout / 1000 * route.price_out_per_1k, 8)
            if self.budgets:
                self.budgets.settle(rid, (tin + tout) if usage_status == "reported" else None, cost,
                                    usage_status if usage_status == "reported" else "estimated")
            resp.cost = cost
            resp.raw = {**(resp.raw or {}), "gateway": {"route": name, "attempts": attempt,
                                                        "fallback_used": name != self.primary,
                                                        "usage_status": usage_status,
                                                        "cost_status": "computed" if cost is not None else "unknown",
                                                        "price_version": self.price_version}}
            self.calls.append({"route": name, "ok": True, "attempts": attempt})
            return resp
        raise GatewayError("all routes failed: " + "; ".join(errors), code="all_routes_failed", retryable=True)
