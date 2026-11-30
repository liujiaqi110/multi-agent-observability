"""FastAPI application: query real persisted data, launch runs, evaluate, attribute, replay, benchmark."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import time
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.concurrency import run_in_threadpool

from ..attribution.methods import METHODS, attribute
from ..benchmark import datasets
from ..benchmark.audit import run_audit
from ..benchmark.gate import compare_runs, gates_hash, load_gates
from ..config import PROJECT_ROOT
from ..context import AppContext, build_context
from ..evaluation.blind import agreement, blind_view, validate_label
from ..evaluation.calibration import agreement_report
from ..evaluation.engine import METRIC_RUBRICS, evaluate_trace, summarize
from ..evaluation.judge import PlanQualityJudge
from ..fault_injection.injector import FAULT_TYPES, FaultInjector, FaultSpec
from ..observability.metrics import PlatformMetrics
from ..providers import ProviderError, make_provider
from ..queue.handlers import make_handlers
from ..queue.store import (
    AsyncQueueStore,
    IdempotencyMismatch,
    InvalidTransition,
    QueueError,
    QueueFull,
    QueueStore,
)
from ..queue.worker import Worker
from ..replay import engine as replay
from ..runtime.contracts import TaskInput
from ..runtime.runner import RunOptions, run_task
from ..security.audit import AuditLog
from ..security.context import CURRENT_TENANT
from ..security.identity import TOKEN_PREFIX, IdentityStore
from ..security.oidc import OIDCConfig, OIDCError, OIDCVerifier, looks_like_jwt
from ..security.ratelimit import TokenBucket
from ..security.rbac import Principal
from ..storage import migrations
from ..storage.store import BlindAnnotationStore
from ..telemetry.otlp import ingest_otlp_async
from ..telemetry.validation import validate_trace
from ..utils import new_id, utc_now_iso
from .bodylimit import BodyLimitMiddleware
from .hardening import HardeningMiddleware
from .inflight import InflightLimitMiddleware
from .security_routes import install_security_routes

OTLP_MAX_BYTES = 5 * 1024 * 1024
PROBE_PATHS = {"/api/health", "/api/ready"}
PROVIDERS = ["mock", "deepseek", "ollama", "openai_compatible"]


class FaultIn(BaseModel):
    fault_type: Literal["timeout", "tool_error", "invalid_args", "wrong_fact", "duplicate_call", "corrupt_message"]
    target_agent: str
    target: str
    occurrence: int = 1
    persistent: bool = False
    params: dict[str, Any] = Field(default_factory=dict)


class RunIn(BaseModel):
    request: str | None = None
    split: Literal["dev", "calibration", "test", "stress", "dev2", "cal2", "eval2"] | None = None
    sample_id: str | None = None
    inject_sample_faults: bool = True
    faults: list[FaultIn] = Field(default_factory=list)
    provider: str = "mock"
    seed: int = 1
    scenario_id: str = "custom"
    workflow: Literal["travel", "rag", "code", "data", "approval"] = "travel"


class EvalIn(BaseModel):
    judge: bool = False
    judge_provider: str = "mock"
    # rc.2: true -> enqueue an ``evaluate`` work item and return 202 (the request does not wait for evaluation)
    as_job: bool = False


class AnnotationIn(BaseModel):
    metric: str
    label: Literal["pass", "fail"]
    annotator: str = Field(min_length=1, max_length=64)
    note: str | None = None


class BatchIn(BaseModel):
    batch_id: str = Field(min_length=1, max_length=64)
    trace_ids: list[str] = Field(min_length=1, max_length=5000)
    reference_split: Literal["dev3", "eval3"] | None = None


class BlindLabelIn(BaseModel):
    annotator: str | None = Field(default=None, max_length=64)  # ignored for authenticated principals
    status: str
    root_span_ids: list[str] = Field(default_factory=list)
    non_fatal_span_ids: list[str] = Field(default_factory=list)
    confidence: int
    evidence_span_ids: list[str] = Field(default_factory=list)
    rationale: str = Field(default="", max_length=4000)


PAYLOAD_MAX_DEPTH, PAYLOAD_MAX_NODES = 32, 20_000


def json_shape_problem(obj: Any, *, max_depth: int, max_nodes: int) -> str | None:
    """Iterative (no recursion) depth / size check of a parsed JSON value."""
    stack, nodes = [(obj, 1)], 0
    while stack:
        cur, depth = stack.pop()
        nodes += 1
        if depth > max_depth:
            return f"payload nested deeper than {max_depth} levels"
        if nodes > max_nodes:
            return f"payload has more than {max_nodes} values"
        if isinstance(cur, dict):
            stack.extend((x, depth + 1) for x in cur.values())
        elif isinstance(cur, list):
            stack.extend((x, depth + 1) for x in cur)
    return None


class WorkIn(BaseModel):
    kind: str
    payload: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=100, ge=0, le=1000)
    max_attempts: int = Field(default=3, ge=1, le=20)
    idempotency_key: str | None = Field(default=None, max_length=200)
    deadline_s: float | None = Field(default=None, gt=0, le=7 * 86400)

    @field_validator("payload")
    @classmethod
    def _bounded_shape(cls, v: dict[str, Any]) -> dict[str, Any]:
        # D-052: an explicit limit instead of relying on the JSON parser's recursion limit, which differs between
        # platforms / Python builds (a 3000-level payload was rejected on Windows and ACCEPTED on Linux)
        problem = json_shape_problem(v, max_depth=PAYLOAD_MAX_DEPTH, max_nodes=PAYLOAD_MAX_NODES)
        if problem:
            raise ValueError(problem)
        return v


class RequeueIn(BaseModel):
    actor: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=2000)


class AttributeIn(BaseModel):
    method: Literal["graph", "earliest_error", "last_error"] = "graph"


class ReplayIn(BaseModel):
    mode: Literal["recorded", "reexecute"]
    checkpoint_id: str | None = None
    provider: str = "mock"


class CounterfactualIn(BaseModel):
    span_id: str
    provider: str = "mock"


class BenchmarkIn(BaseModel):
    split: Literal["dev", "calibration", "test", "stress", "dev2", "cal2", "eval2"] = "dev"
    seeds: list[int] = Field(default_factory=lambda: [1])
    provider: str = "mock"
    limit: int | None = Field(default=None, ge=1)
    counterfactual: bool = False
    name: str | None = None


def _sample(split: str, sample_id: str) -> dict[str, Any]:
    if split.endswith("2"):
        from ..benchmark import datasets_v2
        rows = datasets_v2.load(split)[0]
    else:
        rows = datasets.load_samples(split)
    for s in rows:
        if s["sample_id"] == sample_id:
            return s
    raise HTTPException(404, f"sample {sample_id} not in {split}")


def _expected_for(trace: dict[str, Any]) -> dict[str, Any] | None:
    a = trace.get("attributes") or {}
    if a.get("split") and a.get("sample_id"):
        try:
            return _sample(a["split"], a["sample_id"])["expected"]
        except HTTPException:
            return None
    return None


def _provider(ctx: AppContext, name: str):
    if name not in PROVIDERS:
        raise HTTPException(400, f"unknown provider {name}")
    try:
        return make_provider(ctx.settings, name)
    except ProviderError as exc:
        raise HTTPException(400, str(exc)) from exc


def topology(ctx: AppContext, trace_id: str) -> dict[str, Any]:
    spans = ctx.store.get_spans(trace_id)
    msgs = ctx.store.get_messages(trace_id)
    agents: dict[str, dict[str, Any]] = {}
    tools: dict[tuple[str, str], dict[str, Any]] = {}
    for s in spans:
        if s["span_kind"] == "agent":
            a = agents.setdefault(s["agent_id"], {"id": s["agent_id"], "type": "agent", "spans": 0, "errors": 0,
                                                  "duration_ms": 0.0})
            a["spans"] += 1
            a["errors"] += s["status"] == "error"
            a["duration_ms"] += s["duration_ms"] or 0
        elif s["span_kind"] in ("tool", "llm"):
            agents.setdefault(s["agent_id"], {"id": s["agent_id"], "type": "agent", "spans": 0, "errors": 0,
                                              "duration_ms": 0.0})
            k = (s["agent_id"], s["operation"])
            t = tools.setdefault(k, {"id": f"{s['agent_id']}::{s['operation']}", "type": s["span_kind"],
                                     "agent": s["agent_id"], "operation": s["operation"], "calls": 0, "errors": 0})
            t["calls"] += 1
            t["errors"] += s["status"] == "error"
    edges: dict[tuple[str, str], dict[str, Any]] = {}
    for m in msgs:
        k = (m["sender_agent_id"], m["receiver_agent_id"])
        e = edges.setdefault(k, {"source": k[0], "target": k[1], "type": "message", "count": 0, "message_types": [],
                                 "message_ids": [], "undelivered": 0})
        e["count"] += 1
        e["message_ids"].append(m["message_id"])
        e["undelivered"] += m["receive_span_id"] is None
        if m["message_type"] not in e["message_types"]:
            e["message_types"].append(m["message_type"])
    tool_edges = [{"source": t["agent"], "target": t["id"], "type": "call", "count": t["calls"], "errors": t["errors"]}
                  for t in tools.values()]
    return {"trace_id": trace_id, "agents": list(agents.values()), "tools": list(tools.values()),
            "message_edges": list(edges.values()), "tool_edges": tool_edges,
            "note": "Agent edges come only from recorded message send/receive pairs (span links), not from timing."}


def create_app(ctx: AppContext | None = None) -> FastAPI:
    ctx = ctx or build_context()
    problems = ctx.settings.production_problems()
    if problems:  # refuse an unsafe production start (v1.3/v1.4 config validation)
        raise RuntimeError("unsafe production configuration: " + "; ".join(problems))
    qs = QueueStore(ctx.store)
    identity = IdentityStore(ctx.store)
    auditlog = AuditLog(ctx.store)
    blind = BlindAnnotationStore(ctx.store)
    settings = ctx.settings
    verifier = getattr(ctx, "oidc_verifier", None)  # tests inject a verifier bound to a local test IdP
    if verifier is None and settings.auth_mode == "oidc":
        verifier = OIDCVerifier(OIDCConfig(settings.oidc_issuer, settings.oidc_audience, settings.oidc_jwks_url))
    auth_configured = bool(settings.api_token) or settings.auth_mode in ("token", "oidc")
    otlp_limiter = TokenBucket(settings.otlp_rate_per_s, settings.otlp_burst)
    metrics = PlatformMetrics()

    def migrate_legacy_jobs() -> list[str]:
        """v1.1 jobs left queued/running are moved into the durable queue (idempotent by legacy id)."""
        moved = []
        for j in ctx.store.list_jobs(limit=10_000):
            if j["status"] in ("queued", "running", "interrupted"):
                qs.enqueue(j["kind"], j["params"] or {}, idempotency_key=f"legacy-job:{j['id']}", actor="migration")
                ctx.store.update_job(j["id"], status="migrated", error="moved to work_items (v1.3)")
                moved.append(j["id"])
        return moved

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        _app.state.draining = False
        if settings.auto_migrate:
            _app.state.recovered_jobs = migrate_legacy_jobs()
        if settings.retention_days:
            _app.state.retention = ctx.store.apply_retention(settings.retention_days, settings.retention_mode)
        stop = asyncio.Event()
        task = None
        if settings.inprocess_worker:
            _app.state.worker = Worker(qs, make_handlers(ctx), worker_id="inprocess", concurrency=1)
            task = asyncio.create_task(_app.state.worker.run(stop))
        yield
        _app.state.draining = True
        stop.set()
        if task:
            await task
        ctx.tel.flush()

    docs = ctx.settings.expose_api_docs  # D-056
    app = FastAPI(title="Multi-Agent Observability & Evaluation", version="1.4.0", lifespan=lifespan,
                  docs_url="/docs" if docs else None, redoc_url="/redoc" if docs else None,
                  openapi_url="/openapi.json" if docs else None)
    app.state.ctx = ctx

    def _busy() -> JSONResponse:  # D-047: connection pool exhausted -> back off, do not queue unboundedly
        return JSONResponse({"error": {"code": "overloaded", "message": "database connections exhausted; retry"}},
                            status_code=503, headers={"Retry-After": "1"})

    @app.exception_handler(PoolTimeout)
    async def _pool_timeout(request: Request, exc: PoolTimeout):
        return _busy()

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # D-052: never echo the submitted input back (FastAPI's default includes it: information exposure, and
        # serialising a deeply nested input recursed until it failed with a 500)
        errs = [{"type": str(e.get("type", ""))[:64], "loc": [str(x)[:64] for x in e.get("loc", ())][:8],
                 "msg": str(e.get("msg", ""))[:300]} for e in exc.errors()[:20]]
        return JSONResponse({"error": {"code": "validation_error", "message": "request validation failed"},
                             "detail": errs}, status_code=422)

    # ------------------------------------------------------------- authentication
    def resolve(request: Request) -> Principal | None:
        raw = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or \
            request.headers.get("x-api-key", "").strip()
        wanted = (request.headers.get("x-mao-tenant") or "").strip() or None
        if not raw:
            if not auth_configured and settings.env != "production":
                return Principal("dev-anonymous", "dev_anonymous", "*", {"platform_admin"})
            return None
        p: Principal | None = None
        if raw.startswith(TOKEN_PREFIX):
            p = identity.authenticate_token(raw)
        elif verifier is not None and looks_like_jwt(raw):
            claims = verifier.verify(raw)  # raises OIDCError
            pr = identity.principal_by_oidc(claims["iss"], claims["sub"])
            if pr is None or pr["disabled"]:
                return None
            bindings = identity.roles(pr["id"])
            if "*" in bindings and not wanted:
                tenant = "*"
            elif wanted and wanted in bindings:
                tenant = wanted
            elif len([t for t in bindings if t != "*"]) == 1 and not wanted:
                tenant = next(t for t in bindings if t != "*")
            elif wanted and "*" in bindings:
                tenant = wanted
            else:
                return None  # tenant must be derived from bindings, never trusted from the client
            if tenant != "*":
                t_row = identity.tenant(tenant)
                if not t_row or t_row["status"] != "active":
                    return None  # R3-011: disabled tenants are refused on the OIDC path too
            roles = set(bindings.get(tenant, set())) | set(bindings.get("*", set()))
            p = Principal(pr["id"], "user", tenant, roles)
        elif settings.api_token and settings.auth_mode in ("", "token") and hmac.compare_digest(raw, settings.api_token):
            p = Principal("legacy-static-token", "legacy_static", "*", {"platform_admin"})
        if p is None:
            return None
        if wanted and p.is_platform_admin and p.tenant_id == "*":
            t_w = identity.tenant(wanted)
            if t_w is None or t_w["status"] != "active":
                return None
            p.tenant_id = wanted  # platform admin acting inside one tenant (audited)
        return p

    def adb():
        """ADR-003: this event loop's AsyncDB (shared with its TraceWriter: one async pool per process)."""
        return ctx.tel.writer().db

    async def resolve_async(request: Request) -> Principal | None:
        """API tokens on the asynchronous driver; OIDC (JWKS fetch) and the legacy paths stay in the thread pool."""
        raw = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or \
            request.headers.get("x-api-key", "").strip()
        if not raw.startswith(TOKEN_PREFIX):
            return await run_in_threadpool(resolve, request)
        p = await identity.aauthenticate_token(adb(), raw)
        wanted = (request.headers.get("x-mao-tenant") or "").strip() or None
        if p is not None and wanted and p.is_platform_admin and p.tenant_id == "*":
            from ..storage import schema as sch
            from ..storage.dual import run_async

            def tx():
                return (yield ("first", select(sch.tenants.c.status).where(sch.tenants.c.id == wanted)))

            t_w = await run_async(adb(), tx(), write=False)
            if t_w is None or t_w["status"] != "active":
                return None
            p.tenant_id = wanted  # platform admin acting inside one tenant (audited)
        return p

    scrape_hash = (os.environ.get("MAO_METRICS_TOKEN_SHA256") or "").strip().lower()
    if scrape_hash and len(scrape_hash) != 64:
        raise RuntimeError("MAO_METRICS_TOKEN_SHA256 must be the hex SHA-256 of the scraper token")

    def _static_scraper(request: Request) -> Principal | None:
        if not scrape_hash:
            return None
        raw = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not raw:
            return None
        got = hashlib.sha256(raw.encode()).hexdigest()
        if not hmac.compare_digest(got, scrape_hash):
            return None
        return Principal("metrics-scraper", "service_account", "*", {"metrics_reader"}, scopes={"metrics:read"})

    @app.middleware("http")
    async def security(request: Request, call_next):
        path = request.url.path
        rid = (request.headers.get("x-request-id") or new_id())[:64]
        if not (path.startswith("/api/") or path.startswith("/v1/") or path == "/metrics") or path in PROBE_PATHS:
            resp = await call_next(request)
            resp.headers["x-request-id"] = rid
            return resp
        try:
            # D-080: the scraper must authenticate WITHOUT the database, otherwise /metrics fails exactly when the
            # database is down and MaoDatabaseDown (mao_db_up == 0) can never fire. Opt-in: MAO_METRICS_TOKEN_SHA256
            # holds the SHA-256 of one scraper token; it grants metrics:read on /metrics and nothing else.
            p = _static_scraper(request) if path == "/metrics" else None
            # D-046 / ADR-003: token lookup on the asynchronous driver -> never blocks the event loop
            if p is None:
                p = await resolve_async(request)
        except PoolTimeout:
            return _busy()
        except OIDCError as exc:
            p, why = None, f"oidc: {exc}"
        else:
            why = "missing or invalid credentials"
        if p is None:
            await auditlog.awrite(adb(), action="authenticate", result="deny", actor_id=None,
                                  actor_kind=None, tenant_id=None, request_id=rid, object_type="path",
                                  object_id=path, status_code=401, detail={"reason": why[:200]})
            metrics.auth_denials.labels("unauthenticated").inc()
            return JSONResponse({"error": {"code": "unauthenticated", "message": "missing or invalid credentials"},
                                 "detail": "missing or invalid API token"}, status_code=401,
                                headers={"x-request-id": rid})
        request.state.principal = p
        request.state.request_id = rid
        tok = CURRENT_TENANT.set(p.tenant_id)
        try:
            resp = await call_next(request)
        finally:
            CURRENT_TENANT.reset(tok)
        if request.method not in ("GET", "HEAD", "OPTIONS") or resp.status_code in (401, 403) or \
                getattr(request.state, "audit_read", None):
            route = request.scope.get("route")
            res = "allow" if resp.status_code < 400 else ("deny" if resp.status_code in (401, 403, 404) else "error")
            await auditlog.awrite(adb(), action=f"{request.method} {getattr(route, 'path', path)}"[:64],
                                  result=res, actor_id=p.id, actor_kind=p.kind,
                                  tenant_id=None if p.tenant_id == "*" else p.tenant_id, request_id=rid,
                                  object_type="path", object_id=path, status_code=resp.status_code,
                                  detail=getattr(request.state, "audit_read", None))
        resp.headers["x-request-id"] = rid
        return resp

    @app.middleware("http")
    async def body_limit(request: Request, call_next):
        # OTLP has its own (larger) limit; everything else is bounded by MAO_MAX_REQUEST_BYTES
        if request.method in ("POST", "PUT", "PATCH") and request.url.path != "/v1/traces":
            n = int(request.headers.get("content-length") or 0)
            if n > settings.max_request_bytes:
                return JSONResponse({"error": {"code": "request_too_large",
                                               "message": f"body {n} > {settings.max_request_bytes} bytes"}},
                                    status_code=413)
        return await call_next(request)

    @app.middleware("http")
    async def timing(request: Request, call_next):  # outermost: measures the full request incl. auth
        t0 = time.perf_counter()
        resp = await call_next(request)
        route = getattr(request.scope.get("route"), "path", None) or ("spa" if not request.url.path.startswith(
            ("/api/", "/v1/")) else "unmatched")
        metrics.observe_request(request.method, route, resp.status_code, time.perf_counter() - t0)
        if resp.status_code == 403:
            metrics.auth_denials.labels("forbidden").inc()
        return resp

    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                       allow_methods=["*"], allow_headers=["*"])
    app.add_middleware(HardeningMiddleware, json_limit=settings.max_request_bytes)  # D-057 (inside the body limit)
    app.add_middleware(BodyLimitMiddleware, default_limit=settings.max_request_bytes,
                       path_limits={"/v1/traces": OTLP_MAX_BYTES})  # R3-006: chunked bodies are bounded too
    # rc.2 quota: bounded in-flight requests per API process (503 + Retry-After instead of unbounded queueing);
    # added last = outermost, so a refused request costs no body read, authentication or database work
    app.add_middleware(InflightLimitMiddleware, limit=settings.api_max_inflight, metrics=metrics)

    # ------------------------------------------------------------- authorization helpers
    def need(request: Request, perm: str) -> Principal:
        p: Principal = request.state.principal
        if not p.can(perm):
            raise HTTPException(403, f"permission {perm} required")
        return p

    def scope_of(p: Principal) -> str | None:
        """tenant filter for list/aggregate queries (None = all tenants: platform admin acting globally)."""
        return None if p.tenant_id == "*" else p.tenant_id

    def write_tenant(p: Principal) -> str:
        return "default" if p.tenant_id == "*" else p.tenant_id

    def own_trace(request: Request, trace_id: str, perm: str) -> dict[str, Any]:
        p = need(request, perm)
        t = ctx.store.get_trace(trace_id)
        if not t or not p.owns(t.get("tenant_id")):
            raise HTTPException(404, "trace not found")  # same answer for "absent" and "other tenant"
        if p.tenant_id != t.get("tenant_id") and p.kind != "dev_anonymous":  # R3-012: global admin reads audited
            request.state.audit_read = {"cross_tenant": t.get("tenant_id")}
        return t

    def own_work(request: Request, item_id: str, perm: str) -> dict[str, Any]:
        p = need(request, perm)
        w = qs.get(item_id)
        if not w or not p.owns(w["tenant_key"]):
            raise HTTPException(404, "work item not found")
        return w

    _aqs: dict = {}

    def aqs() -> AsyncQueueStore:
        """ADR-003: the asynchronous queue driver of this event loop (same transactions as ``qs``)."""
        db = adb()
        q = _aqs.get(id(db))
        if q is None:
            q = _aqs[id(db)] = AsyncQueueStore(db)
        return q

    async def aown_work(request: Request, item_id: str, perm: str) -> dict[str, Any]:
        p = need(request, perm)
        w = await aqs().get(item_id)
        if not w or not p.owns(w["tenant_key"]):
            raise HTTPException(404, "work item not found")
        return w

    # ------------------------------------------------------------------ meta
    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "db": ctx.store.engine.dialect.name, "auth": auth_configured,
                "span_persistence_failures": len(ctx.tel.store_processor.failures)}

    @app.get("/api/ready")
    def ready() -> JSONResponse:
        """Readiness (not liveness): DB reachable, schema at head, not draining."""
        checks: dict[str, Any] = {}
        mig: dict[str, Any] = {"at_head": False}
        try:
            with ctx.store.engine.connect() as c:
                c.exec_driver_sql("SELECT 1")
            checks["db"] = "ok"
            cur = migrations.ledger_head(ctx.store.engine)
            mig = {"current": cur, "head": migrations.HEAD, "at_head": cur is not None and cur >= migrations.HEAD}
            checks["migrations"] = mig
        except Exception as exc:
            checks["db"] = f"error: {type(exc).__name__}"
        draining = bool(getattr(app.state, "draining", False))
        ok = checks["db"] == "ok" and mig["at_head"] and not draining
        return JSONResponse({"ready": ok, "draining": draining, **checks}, status_code=200 if ok else 503)

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics(request: Request) -> Response:
        need(request, "metrics:read")
        metrics.collect_db(ctx.store, ctx.tel)
        return Response(metrics.render(), media_type="text/plain; version=0.0.4")

    @app.get("/api/whoami")
    def whoami(request: Request) -> dict[str, Any]:
        p: Principal = request.state.principal
        return {"id": p.id, "kind": p.kind, "tenant_id": p.tenant_id, "roles": sorted(p.roles),
                "permissions": sorted(p.permissions), "token_id": p.token_id,
                "traces_in_scope": ctx.store.count_traces(scope_of(p))}

    @app.get("/api/meta")
    def meta(request: Request) -> dict[str, Any]:
        need(request, "dataset:read")
        s = settings
        return {
            "providers": {"mock": True, "deepseek": bool(s.deepseek_api_key), "ollama": True,
                          "openai_compatible": bool(s.openai_base_url and s.openai_model)},
            "default_provider": s.model_provider, "config_version": s.config_version,
            "fault_types": list(FAULT_TYPES), "attribution_methods": list(METHODS),
            "attribution_status": "experimental (v1.2 algorithm gate FAIL; read-only candidates)",
            "fault_injection_enabled": s.allow_fault_injection,
            "metric_rubrics": METRIC_RUBRICS,
            "datasets": {sp: datasets.dataset_version(sp) for sp in ("dev", "calibration", "test", "stress")},
            "gates_sha256": gates_hash(),
        }

    @app.get("/api/datasets/{split}/samples")
    def samples(request: Request, split: Literal["dev", "calibration", "test", "stress", "dev2", "cal2", "eval2"]
                ) -> list[dict[str, Any]]:
        need(request, "dataset:read")
        # inputs + expectations only; fault plans are never served
        if split.endswith("2"):
            from ..benchmark import datasets_v2
            return datasets_v2.load(split)[0]
        return datasets.load_samples(split)

    # ---------------------------------------------------------------- traces
    @app.get("/api/traces")
    async def list_traces(request: Request, status: str | None = None, scenario_id: str | None = None,
                          experiment_id: str | None = None, include_replays: bool = False, limit: int = 100,
                          offset: int = 0) -> dict[str, Any]:
        from ..storage.dual import run_async
        from ..storage.store import tx_count_traces, tx_list_traces

        p = need(request, "trace:read")
        tenant = scope_of(p)
        rows = await run_async(adb(), tx_list_traces(status=status, scenario_id=scenario_id, experiment_id=experiment_id,
                                                     limit=min(max(limit, 1), 500), offset=max(offset, 0),
                                                     tenant_id=tenant), write=False)
        if not include_replays:
            rows = [r for r in rows if not r["replay_of"]]
        keep = ("trace_id", "task_id", "scenario_id", "status", "outcome", "started_at", "duration_ms", "provider",
                "model", "experiment_id", "replay_of", "replay_mode", "seed", "tenant_id", "project_id")
        total = await run_async(adb(), tx_count_traces(tenant), write=False)
        return {"total": total, "items": [{k: r.get(k) for k in keep} for r in rows]}

    @app.get("/api/traces/{trace_id}")
    def get_trace(request: Request, trace_id: str) -> dict[str, Any]:
        t = own_trace(request, trace_id, "trace:read")
        return {"trace": t, "spans": ctx.store.get_spans(trace_id), "events": ctx.store.get_events(trace_id),
                "messages": ctx.store.get_messages(trace_id), "checkpoints": ctx.store.get_checkpoints(trace_id),
                "validation": validate_trace(ctx.store, trace_id)}

    @app.get("/api/traces/{trace_id}/topology")
    def get_topology(request: Request, trace_id: str) -> dict[str, Any]:
        own_trace(request, trace_id, "trace:read")
        return topology(ctx, trace_id)

    @app.get("/api/stats")
    def stats(request: Request, experiment_id: str | None = None, trace_id: str | None = None) -> dict[str, Any]:
        p = need(request, "trace:read")
        if trace_id:
            own_trace(request, trace_id, "trace:read")
        tenant = scope_of(p)
        per_agent = ctx.store.agent_stats(trace_id=trace_id, experiment_id=experiment_id, tenant_id=tenant)
        durs = ctx.store.trace_durations(2000, tenant_id=tenant)
        if experiment_id:
            ids = {t["trace_id"] for t in ctx.store.list_traces(experiment_id=experiment_id, limit=5000,
                                                                tenant_id=tenant)}
            durs = [d for d in durs if d["trace_id"] in ids]
        statuses = Counter(d["status"] for d in durs)
        outcomes = Counter(d["outcome"] for d in durs)
        by_scn: dict[str, list[float]] = defaultdict(list)
        for d in durs:
            if d["duration_ms"] is not None:
                by_scn[d["scenario_id"]].append(d["duration_ms"])
        return {"per_agent": per_agent, "status_counts": dict(statuses), "outcome_counts": dict(outcomes),
                "trace_durations": [d["duration_ms"] for d in durs if d["duration_ms"] is not None],
                "scenario_mean_ms": {k: sum(v) / len(v) for k, v in by_scn.items()},
                "note": "token/cost sums ignore NULLs; *_known_spans tell how many spans reported them"}

    # ------------------------------------------------------------------ runs
    @app.post("/api/runs")
    async def create_run(request: Request, body: RunIn) -> dict[str, Any]:
        p = need(request, "trace:run")
        provider = _provider(ctx, body.provider)
        specs: list[FaultSpec] = []
        attrs: dict[str, Any] = {"launched_via": "api", "launched_by": p.id}
        scenario = body.scenario_id
        wants_faults = bool(body.faults) or bool(body.sample_id and body.inject_sample_faults)
        if wants_faults and not settings.allow_fault_injection:
            raise HTTPException(403, "fault injection is disabled on this instance (isolated non-production only)")
        if body.sample_id:
            if not body.split:
                raise HTTPException(400, "split required with sample_id")
            s = _sample(body.split, body.sample_id)
            # the scenario name reveals the fault type -> traces get an opaque label (label isolation)
            request_text, scenario = s["request"], f"dataset:{body.split}"
            attrs.update({"sample_id": s["sample_id"], "split": body.split})
            if body.inject_sample_faults:
                if body.split.endswith("2"):
                    from ..benchmark import datasets_v2
                    plan = datasets_v2.load(body.split)[1][s["sample_id"]]["faults"]
                else:
                    plan = datasets.load_fault_plans(body.split).get(s["sample_id"], [])
                specs = [FaultSpec.from_dict(f) for f in plan]
        elif body.request:
            request_text = body.request
        else:
            raise HTTPException(400, "request or sample_id required")
        for i, f in enumerate(body.faults):
            specs.append(FaultSpec.from_dict({**f.model_dump(), "fault_id": f"api-{i + 1}"}))
        inj = FaultInjector(specs, seed=body.seed, gt_store=ctx.gt_store) if specs else None
        task = TaskInput(task_id=f"api-{new_id()[:8]}", scenario_id=scenario, request=request_text,
                         workflow=(s.get("workflow") if body.sample_id else body.workflow) or "travel")
        try:
            res = await run_task(ctx.tel, ctx.store, task, RunOptions(provider=provider, seed=body.seed, interceptor=inj,
                                                                     attributes=attrs, tenant_id=write_tenant(p)))
        except ProviderError as exc:
            raise HTTPException(502, str(exc)) from exc
        return {"trace_id": res.trace_id, "status": res.status, "outcome": res.result.outcome,
                "reason": res.result.reason, "duration_ms": res.duration_ms, "faults_injected": len(specs)}

    # ------------------------------------------------------------ evaluation
    @app.post("/api/traces/{trace_id}/evaluate")
    async def evaluate(request: Request, trace_id: str, body: EvalIn) -> dict[str, Any]:
        t = await run_in_threadpool(own_trace, request, trace_id, "eval:run")
        if body.as_job:
            _provider(ctx, body.judge_provider) if body.judge else None  # unknown provider -> 4xx now, not later
            p = request.state.principal
            item = await aqs().enqueue("evaluate", {"trace_id": trace_id, "judge": body.judge,
                                                    "judge_provider": body.judge_provider,
                                                    "expected": _expected_for(t)},
                                       tenant_key=t.get("tenant_id") or "default", actor=p.id)
            return JSONResponse({"work_id": item["id"], "status": item["status"]}, status_code=202)
        judges = [PlanQualityJudge(_provider(ctx, body.judge_provider))] if body.judge else []
        res = await evaluate_trace(ctx.store, trace_id, _expected_for(t), judges=judges)
        return {**res, "summary": summarize(res["results"])}

    @app.get("/api/traces/{trace_id}/evaluations")
    def evaluations(request: Request, trace_id: str) -> dict[str, Any]:
        own_trace(request, trace_id, "trace:read")
        run = ctx.store.latest_evaluation_run(trace_id)
        rows = ctx.store.get_evaluations(trace_id, run) if run else []
        return {"evaluation_run_id": run, "results": rows, "annotations": ctx.store.get_annotations(trace_id)}

    @app.post("/api/traces/{trace_id}/annotations")
    def annotate(request: Request, trace_id: str, body: AnnotationIn) -> dict[str, Any]:
        own_trace(request, trace_id, "eval:annotate")
        p: Principal = request.state.principal
        row = body.model_dump()
        if p.kind in ("user", "service_account"):
            row["annotator"] = p.id  # the annotator identity is the authenticated principal, not client input
        aid = ctx.store.insert_annotation({"trace_id": trace_id, **row, "created_at": utc_now_iso()})
        return {"id": aid}

    @app.get("/api/calibration/{metric}")
    def calibration(request: Request, metric: str) -> dict[str, Any]:
        # aggregates annotations of every tenant -> platform scope only (tenant-scoped calibration: not yet)
        need(request, "tenant:manage")
        return agreement_report(ctx.store, metric)

    # ----------------------------------------------------------- attribution
    @app.post("/api/traces/{trace_id}/attribute")
    def run_attribution(request: Request, trace_id: str, body: AttributeIn) -> dict[str, Any]:
        own_trace(request, trace_id, "attribution:run")
        out = attribute(ctx.store, trace_id, body.method).as_dict()
        return {**out, "experimental": True,
                "note": "read-only candidates; the v1.2 independent algorithm gate failed -- no automatic action"}

    @app.get("/api/traces/{trace_id}/attributions")
    def attributions(request: Request, trace_id: str) -> list[dict[str, Any]]:
        own_trace(request, trace_id, "trace:read")
        return ctx.store.get_attributions(trace_id)

    @app.get("/api/traces/{trace_id}/ground-truth")
    def ground_truth(request: Request, trace_id: str) -> dict[str, Any]:
        own_trace(request, trace_id, "groundtruth:read")
        if not settings.expose_ground_truth:
            raise HTTPException(403, "ground truth is not exposed (set MAO_EXPOSE_GROUND_TRUTH=1 on an isolated "
                                     "evaluation instance; never while blind annotation is running)")
        request.state.audit_read = {"ground_truth": trace_id}
        return {"trace_id": trace_id, "faults": ctx.gt_store.get(trace_id),
                "note": "injected-fault labels from the isolated ground-truth store"}

    # ------------------------------------------------------- blind annotation (v1.2)
    def annotator_of(request: Request, given: str | None) -> str:
        p: Principal = request.state.principal
        if p.kind in ("user", "service_account"):
            return p.id
        if not given:
            raise HTTPException(422, "annotator required")
        return given

    def own_item(request: Request, item_id: str, perm: str) -> dict[str, Any]:
        p = need(request, perm)
        item = blind.get_item(item_id)
        if not item or not p.owns(item.get("tenant_id")):
            raise HTTPException(404, "item not found")
        return item

    @app.post("/api/annotation/batches")
    def create_batch(request: Request, body: BatchIn) -> dict[str, Any]:
        p = need(request, "annotation:manage")
        for t in body.trace_ids:
            tr = ctx.store.get_trace(t)
            if not tr or not p.owns(tr.get("tenant_id")):
                raise HTTPException(404, "unknown traces in batch")
        ref = None
        if body.reference_split:
            from ..benchmark.v3 import generator as g3
            ref = str(g3.split_dir(body.reference_split) / "references.jsonl")
        owners = {ctx.store.get_trace(t)["tenant_id"] for t in body.trace_ids}
        if len(owners) != 1:  # R3-013: items belong to their traces' tenant, never re-labelled to another tenant
            raise HTTPException(422, "a batch must contain traces of exactly one tenant")
        items = blind.create_items(body.batch_id, list(dict.fromkeys(body.trace_ids)), ref, tenant_id=owners.pop())
        return {"batch_id": body.batch_id, "n_items": len(items)}

    @app.get("/api/annotation/queue")
    def annotation_queue(request: Request, annotator: str | None = None, batch_id: str | None = None
                         ) -> dict[str, Any]:
        p = need(request, "annotation:label")
        who = annotator_of(request, annotator)
        # only the caller's own pending items of its tenant; never other annotators' labels
        return {"annotator": who, "pending": blind.pending(who, batch_id, tenant_id=scope_of(p))}

    @app.get("/api/annotation/items/{item_id}")
    def annotation_item(request: Request, item_id: str) -> dict[str, Any]:
        return blind_view(ctx.store, own_item(request, item_id, "annotation:label"))

    @app.post("/api/annotation/items/{item_id}/labels")
    def annotation_label(request: Request, item_id: str, body: BlindLabelIn) -> dict[str, Any]:
        item = own_item(request, item_id, "annotation:label")
        span_ids = {s["span_id"] for s in ctx.store.get_spans(item["trace_id"])}
        row = body.model_dump()
        row["annotator"] = annotator_of(request, body.annotator)
        try:
            row = validate_label(row, span_ids)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            lid = blind.put_label({"item_id": item_id, **row})
        except Exception as exc:  # unique (item, annotator): labels are immutable, disagreements are kept
            raise HTTPException(409, "this annotator already labelled this item") from exc
        return {"id": lid}

    @app.get("/api/annotation/agreement")
    def annotation_agreement(request: Request, batch_id: str | None = None) -> dict[str, Any]:
        p = need(request, "annotation:manage")
        return agreement(blind.labels(batch_id, tenant_id=scope_of(p)))

    # ---------------------------------------------------------------- replay
    @app.get("/api/traces/{trace_id}/replay/events")
    def replay_events(request: Request, trace_id: str) -> dict[str, Any]:
        own_trace(request, trace_id, "replay:sandbox")
        return replay.event_replay(ctx.store, trace_id)

    @app.post("/api/traces/{trace_id}/replay")
    async def do_replay(request: Request, trace_id: str, body: ReplayIn) -> dict[str, Any]:
        # recorded replay makes no live call and no side effect; re-execution is a privileged action
        await run_in_threadpool(own_trace, request, trace_id, "replay:sandbox" if body.mode == "recorded" else "replay:reexecute")
        try:
            if body.mode == "recorded":
                return await replay.recorded_replay(ctx.tel, ctx.store, trace_id)
            return await replay.reexecute(ctx.tel, ctx.store, trace_id, _provider(ctx, body.provider), body.checkpoint_id)
        except (KeyError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/traces/{trace_id}/counterfactual")
    async def do_counterfactual(request: Request, trace_id: str, body: CounterfactualIn) -> dict[str, Any]:
        await run_in_threadpool(own_trace, request, trace_id, "replay:reexecute")
        try:
            return await replay.counterfactual(ctx.tel, ctx.store, trace_id, body.span_id, _provider(ctx, body.provider))
        except KeyError as exc:
            raise HTTPException(404, "span not found") from exc

    @app.get("/api/traces/{trace_id}/replays")
    def replays(request: Request, trace_id: str) -> list[dict[str, Any]]:
        own_trace(request, trace_id, "trace:read")
        return ctx.store.get_replays(trace_id)

    # ------------------------------------------------------------- benchmark
    def _job_view(w: dict[str, Any], job_id: str | None = None) -> dict[str, Any]:
        legacy = {"succeeded": "done", "dead_letter": "failed", "timed_out": "failed"}.get(w["status"], w["status"])
        return {"id": job_id or w["id"], "work_item_id": w["id"], "kind": w["kind"], "params": w["payload"],
                "status": legacy, "queue_status": w["status"], "attempts": w["attempts"], "result": w["result"],
                "error": w["error"], "created_at": w["created_at"], "updated_at": w["updated_at"]}

    @app.get("/api/benchmarks")
    def benchmarks(request: Request) -> dict[str, Any]:
        p = need(request, "benchmark:read")
        tenant = scope_of(p)
        jobs = [_job_view(w) for w in qs.list(tenant_key=tenant, limit=50) if w["kind"] == "benchmark"]
        legacy = ctx.store.list_jobs() if p.is_platform_admin else []
        return {"runs": ctx.store.list_benchmark_runs(tenant), "jobs": jobs + legacy}

    @app.get("/api/benchmarks/{run_id}")
    def benchmark(request: Request, run_id: str) -> dict[str, Any]:
        p = need(request, "benchmark:read")
        r = ctx.store.get_benchmark_run(run_id)
        if not r or not p.owns(r.get("tenant_id")):
            raise HTTPException(404, "benchmark run not found")
        return r

    @app.post("/api/benchmarks")
    async def start_benchmark(request: Request, body: BenchmarkIn) -> dict[str, Any]:
        p = need(request, "benchmark:run")
        if not settings.allow_fault_injection:
            raise HTTPException(403, "benchmarks inject faults: disabled on this instance (isolated non-production only)")
        _provider(ctx, body.provider)  # validate early
        item = await aqs().enqueue("benchmark", body.model_dump(), tenant_key=write_tenant(p), max_attempts=1,
                                   actor=p.id)  # ADR-003
        return {"job_id": item["id"], "status": item["status"]}

    @app.get("/api/jobs/{job_id}")
    def get_job(request: Request, job_id: str) -> dict[str, Any]:
        p = need(request, "queue:read")
        w = qs.get(job_id)
        if w is None:
            legacy_row = ctx.store.get_job(job_id)
            if legacy_row and legacy_row["status"] == "migrated":  # v1.1 job moved into the durable queue
                w = qs.by_key("default", f"legacy-job:{job_id}")
            elif legacy_row and p.is_platform_admin:
                return legacy_row
        if not w or not p.owns(w["tenant_key"]):
            raise HTTPException(404, "job not found")
        return _job_view(w, job_id)

    # ------------------------------------------------------------ durable queue (v1.3)
    def _qerr(exc: QueueError, status: int) -> JSONResponse:
        return JSONResponse({"error": {"code": exc.code, "message": str(exc)}}, status_code=status)

    @app.post("/api/v2/work")
    async def enqueue_work(request: Request, body: WorkIn):
        if body.kind not in ("run_task", "benchmark", "evaluate"):
            return JSONResponse({"error": {"code": "unknown_kind", "message": body.kind[:64]}}, status_code=422)
        p = need(request, {"run_task": "trace:run", "benchmark": "benchmark:run", "evaluate": "eval:run"}[body.kind])
        payload = dict(body.payload)
        t: dict[str, Any] = {}
        if body.kind == "evaluate":  # the trace must belong to the caller's tenant (same rule as the sync route)
            if not isinstance(payload.get("trace_id"), str):
                return JSONResponse({"error": {"code": "invalid_payload", "message": "trace_id required"}},
                                    status_code=422)
            t = await run_in_threadpool(own_trace, request, payload["trace_id"], "eval:run")
            payload = {"trace_id": payload["trace_id"], "judge": bool(payload.get("judge", False)),
                       "judge_provider": str(payload.get("judge_provider", "mock"))[:32],
                       "expected": _expected_for(t)}  # client-supplied "expected" is never trusted
        if body.kind == "benchmark":
            # R3-003: same rules as POST /api/benchmarks (benchmarks inject faults; schema-validated payload)
            if not settings.allow_fault_injection:
                return JSONResponse({"error": {"code": "fault_injection_disabled",
                                               "message": "benchmarks inject faults: disabled on this instance"}},
                                    status_code=403)
            try:
                payload = BenchmarkIn.model_validate(payload).model_dump()
            except ValueError as exc:
                return JSONResponse({"error": {"code": "invalid_payload", "message": str(exc)[:300]}}, status_code=422)
            _provider(ctx, payload["provider"])
        if payload.get("project_id"):
            prj = await run_in_threadpool(identity.project, str(payload["project_id"]))  # rare path
            if not prj or prj["tenant_id"] != write_tenant(p):
                return JSONResponse({"error": {"code": "unknown_project", "message": "project not in tenant"}},
                                    status_code=422)
        try:
            tenant_key = (t.get("tenant_id") or "default") if body.kind == "evaluate" else write_tenant(p)
            item = await aqs().enqueue(body.kind, payload, tenant_key=tenant_key, priority=body.priority,
                                       max_attempts=body.max_attempts, idempotency_key=body.idempotency_key,
                                       deadline_s=body.deadline_s, actor=p.id)
        except IdempotencyMismatch as exc:
            return _qerr(exc, 409)
        except QueueFull as exc:
            return _qerr(exc, 429)
        return {"id": item["id"], "status": item["status"], "deduplicated": item["deduplicated"]}

    @app.get("/api/v2/work")
    async def list_work(request: Request, status: str | None = None, limit: int = 50, after: str | None = None
                        ) -> dict[str, Any]:
        p = need(request, "queue:read")
        cur = None
        if after:
            ns, _, iid = after.partition(":")
            try:
                cur = (int(ns), iid)
            except ValueError as exc:
                raise HTTPException(422, "invalid cursor") from exc
        tenant = scope_of(p)
        rows = await aqs().list(tenant_key=tenant, status=status, limit=limit, after=cur)
        nxt = f"{rows[-1]['created_ns']}:{rows[-1]['id']}" if rows and len(rows) == min(max(limit, 1), 500) else None
        return {"items": rows, "next": nxt, "depth": await aqs().depth(tenant)}

    @app.get("/api/v2/work/{item_id}")
    async def get_work(request: Request, item_id: str):
        w = await aown_work(request, item_id, "queue:read")
        return {**w, "events": await aqs().events(item_id)}

    @app.post("/api/v2/work/{item_id}/cancel")
    async def cancel_work(request: Request, item_id: str):
        p: Principal = request.state.principal
        await aown_work(request, item_id, "queue:manage")
        try:
            return {"id": item_id, "result": await aqs().cancel(item_id, actor=p.id)}
        except QueueError as exc:
            return _qerr(exc, 409 if isinstance(exc, InvalidTransition) else 404)

    @app.post("/api/v2/work/{item_id}/requeue")
    def requeue_work(request: Request, item_id: str, body: RequeueIn):
        p: Principal = request.state.principal
        own_work(request, item_id, "queue:manage")
        try:
            qs.requeue_dead_letter(item_id, actor=f"{p.id} ({body.actor})", reason=body.reason)
        except QueueError as exc:
            return _qerr(exc, 409)
        return {"id": item_id, "status": "queued"}

    @app.post("/api/admin/retention")
    def retention(request: Request, older_than_days: float, mode: Literal["payloads", "delete"] = "payloads"
                  ) -> dict[str, Any]:
        p = need(request, "retention:manage")
        if older_than_days < 0:
            raise HTTPException(422, "older_than_days must be >= 0")
        return ctx.store.apply_retention(older_than_days, mode, tenant_id=scope_of(p))

    @app.get("/api/gate")
    def gate(request: Request, baseline: str, candidate: str) -> dict[str, Any]:
        p = need(request, "benchmark:read")
        b, c = ctx.store.get_benchmark_run(baseline), ctx.store.get_benchmark_run(candidate)
        if not b or not c or not p.owns(b.get("tenant_id")) or not p.owns(c.get("tenant_id")):
            raise HTTPException(404, "benchmark run not found")
        return compare_runs(b, c, load_gates())

    @app.get("/api/audit")
    def audit(request: Request) -> dict[str, Any]:
        need(request, "leakage_audit:read")
        return run_audit()

    # ---------------------------------------------------- identity & governance (v1.4)
    install_security_routes(app, ctx, identity, auditlog, need, scope_of)

    # ------------------------------------------------------------------ OTLP
    @app.post("/v1/traces")
    async def otlp(request: Request) -> Response:
        p = need(request, "ingest:otlp")
        wait = otlp_limiter.take(p.token_id or p.id)
        if wait:
            return JSONResponse({"error": {"code": "rate_limited", "message": "OTLP rate limit exceeded"}},
                                status_code=429, headers={"Retry-After": str(max(1, int(wait + 0.999)))})
        ctype = request.headers.get("content-type", "")
        if "protobuf" not in ctype:  # OTLP/HTTP JSON encoding is not supported (declared)
            raise HTTPException(415, "only application/x-protobuf is supported")
        if int(request.headers.get("content-length") or 0) > OTLP_MAX_BYTES:
            raise HTTPException(413, "OTLP payload too large")
        body = await request.body()
        if len(body) > OTLP_MAX_BYTES:
            raise HTTPException(413, "OTLP payload too large")
        enc = (request.headers.get("content-encoding") or "identity").lower()
        if enc == "gzip":
            import zlib

            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            try:
                body = d.decompress(body, OTLP_MAX_BYTES + 1)  # bounded: no decompression bomb
            except zlib.error as exc:
                raise HTTPException(400, "invalid gzip body") from exc
            if len(body) > OTLP_MAX_BYTES or d.unconsumed_tail:
                raise HTTPException(413, "OTLP payload too large after decompression")
        elif enc != "identity":
            raise HTTPException(415, f"unsupported content-encoding {enc[:20]}")
        project = request.headers.get("x-mao-project") or None
        if project:
            prj = await run_in_threadpool(identity.project, project)
            if not prj or prj["tenant_id"] != write_tenant(p):
                raise HTTPException(422, "unknown project for this tenant")
        try:
            # D-046: protobuf parsing + span writes are blocking -> thread pool (contextvars are copied)
            res = await ingest_otlp_async(adb(), body, tenant_id=write_tenant(p), project_id=project,  # ADR-003
                                        max_spans_per_trace=settings.max_spans_per_trace)
            for k in ("inserted", "duplicates", "rejected"):
                metrics.otlp_spans.labels(k).inc(res[k])
        except Exception as exc:  # malformed payload
            raise HTTPException(400, "invalid OTLP payload") from exc
        return Response(content=b"", media_type="application/x-protobuf",
                        headers={"x-mao-ingested": str(res["inserted"]), "x-mao-duplicates": str(res["duplicates"]),
                                 "x-mao-rejected": str(res["rejected"]),
                                 "x-mao-over-limit": str(res["over_limit"])})

    # -------------------------------------------------------------- frontend
    dist = PROJECT_ROOT / "frontend" / "dist"
    if dist.exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path in ("api", "v1", "metrics") or path.startswith(("api/", "v1/")):  # D-057: no HTML for API paths
                raise HTTPException(404, "not found")
            f = dist / path
            if path and f.is_file() and Path(f).resolve().is_relative_to(dist.resolve()):
                return FileResponse(f)
            return FileResponse(dist / "index.html")

    return app
