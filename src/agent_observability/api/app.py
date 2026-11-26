"""FastAPI application: query real persisted data, launch runs, evaluate, attribute, replay, benchmark."""

from __future__ import annotations

import asyncio
import hmac
import traceback
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..attribution.methods import METHODS, attribute
from ..benchmark import datasets
from ..benchmark.audit import run_audit
from ..benchmark.gate import compare_runs, gates_hash, load_gates
from ..benchmark.runner import run_benchmark
from ..config import PROJECT_ROOT
from ..context import AppContext, build_context
from ..evaluation.blind import agreement, blind_view, validate_label
from ..evaluation.calibration import agreement_report
from ..evaluation.engine import METRIC_RUBRICS, evaluate_trace, summarize
from ..evaluation.judge import PlanQualityJudge
from ..fault_injection.injector import FAULT_TYPES, FaultInjector, FaultSpec
from ..providers import ProviderError, make_provider
from ..replay import engine as replay
from ..runtime.contracts import TaskInput
from ..runtime.runner import RunOptions, run_task
from ..storage.store import BlindAnnotationStore
from ..telemetry.otlp import ingest_otlp
from ..telemetry.validation import validate_trace
from ..utils import new_id, utc_now_iso

OTLP_MAX_BYTES = 5 * 1024 * 1024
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
    annotator: str = Field(min_length=1, max_length=64)
    status: str
    root_span_ids: list[str] = Field(default_factory=list)
    non_fatal_span_ids: list[str] = Field(default_factory=list)
    confidence: int
    evidence_span_ids: list[str] = Field(default_factory=list)
    rationale: str = Field(default="", max_length=4000)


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
    async def run_job(job: dict[str, Any]) -> dict[str, Any]:
        p = job["params"]
        provider = make_provider(ctx.settings, p["provider"])
        if p["split"].endswith("2"):
            from ..benchmark.runner_v2 import run_v2

            row = await run_v2(ctx.store, ctx.gt_store, ctx.tel, split=p["split"], provider=provider,
                               seed=(p.get("seeds") or [1])[0], name=p.get("name") or f"ui-{p['split']}",
                               with_cf=p.get("counterfactual", False), limit=p.get("limit"), progress=False)
        else:
            row = await run_benchmark(ctx.store, ctx.gt_store, ctx.tel, split=p["split"], provider=provider,
                                      seeds=p["seeds"], name=p.get("name") or f"ui-{p['split']}-{provider.name}",
                                      with_counterfactual=p.get("counterfactual", False), limit=p.get("limit"),
                                      gates_hash=gates_hash())
        return {"run_id": row["id"]}

    async def worker(stop: asyncio.Event) -> None:
        while not stop.is_set():
            job = ctx.store.claim_next_job()
            if job is None:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=0.5)
                except TimeoutError:
                    pass
                continue
            try:
                result = await run_job(job)
                ctx.store.update_job(job["id"], status="done", result=result)
            except Exception as exc:  # surfaced in job status
                ctx.store.update_job(job["id"], status="failed",
                                     error=f"{type(exc).__name__}: {exc} | {traceback.format_exc()[-1500:]}")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        _app.state.recovered_jobs = ctx.store.recover_jobs()
        if ctx.settings.retention_days:
            _app.state.retention = ctx.store.apply_retention(ctx.settings.retention_days, ctx.settings.retention_mode)
        stop = asyncio.Event()
        task = asyncio.create_task(worker(stop))
        yield
        stop.set()
        await task
        ctx.tel.flush()

    app = FastAPI(title="Multi-Agent Observability & Evaluation", version="1.1.0", lifespan=lifespan)
    app.state.ctx = ctx

    @app.middleware("http")
    async def auth(request: Request, call_next):
        token = ctx.settings.api_token
        path = request.url.path
        if token and (path.startswith("/api/") or path.startswith("/v1/")) and path != "/api/health":
            sent = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or                 request.headers.get("x-api-key", "")
            if not hmac.compare_digest(sent, token):
                return JSONResponse({"detail": "missing or invalid API token"}, status_code=401)
        return await call_next(request)
    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                       allow_methods=["*"], allow_headers=["*"])

    # ------------------------------------------------------------------ meta
    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "traces": ctx.store.count_traces(), "db": ctx.store.engine.dialect.name,
                "auth": bool(ctx.settings.api_token), "span_persistence_failures": len(ctx.tel.store_processor.failures)}

    @app.get("/api/meta")
    def meta() -> dict[str, Any]:
        s = ctx.settings
        return {
            "providers": {"mock": True, "deepseek": bool(s.deepseek_api_key), "ollama": True,
                          "openai_compatible": bool(s.openai_base_url and s.openai_model)},
            "default_provider": s.model_provider, "config_version": s.config_version,
            "fault_types": list(FAULT_TYPES), "attribution_methods": list(METHODS),
            "metric_rubrics": METRIC_RUBRICS,
            "datasets": {sp: datasets.dataset_version(sp) for sp in ("dev", "calibration", "test", "stress")},
            "gates_sha256": gates_hash(),
        }

    @app.get("/api/datasets/{split}/samples")
    def samples(split: Literal["dev", "calibration", "test", "stress", "dev2", "cal2", "eval2"]) -> list[dict[str, Any]]:
        # inputs + expectations only; fault plans are never served
        if split.endswith("2"):
            from ..benchmark import datasets_v2
            return datasets_v2.load(split)[0]
        return datasets.load_samples(split)

    # ---------------------------------------------------------------- traces
    @app.get("/api/traces")
    def list_traces(status: str | None = None, scenario_id: str | None = None, experiment_id: str | None = None,
                    include_replays: bool = False, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        rows = ctx.store.list_traces(status=status, scenario_id=scenario_id, experiment_id=experiment_id,
                                     limit=min(limit, 500), offset=offset)
        if not include_replays:
            rows = [r for r in rows if not r["replay_of"]]
        keep = ("trace_id", "task_id", "scenario_id", "status", "outcome", "started_at", "duration_ms", "provider",
                "model", "experiment_id", "replay_of", "replay_mode", "seed")
        return {"total": ctx.store.count_traces(), "items": [{k: r[k] for k in keep} for r in rows]}

    @app.get("/api/traces/{trace_id}")
    def get_trace(trace_id: str) -> dict[str, Any]:
        t = ctx.store.get_trace(trace_id)
        if not t:
            raise HTTPException(404, "trace not found")
        return {"trace": t, "spans": ctx.store.get_spans(trace_id), "events": ctx.store.get_events(trace_id),
                "messages": ctx.store.get_messages(trace_id), "checkpoints": ctx.store.get_checkpoints(trace_id),
                "validation": validate_trace(ctx.store, trace_id)}

    @app.get("/api/traces/{trace_id}/topology")
    def get_topology(trace_id: str) -> dict[str, Any]:
        if not ctx.store.trace_exists(trace_id):
            raise HTTPException(404, "trace not found")
        return topology(ctx, trace_id)

    @app.get("/api/stats")
    def stats(experiment_id: str | None = None, trace_id: str | None = None) -> dict[str, Any]:
        per_agent = ctx.store.agent_stats(trace_id=trace_id, experiment_id=experiment_id)
        durs = ctx.store.trace_durations(2000)
        if experiment_id:
            ids = {t["trace_id"] for t in ctx.store.list_traces(experiment_id=experiment_id, limit=5000)}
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
    async def create_run(body: RunIn) -> dict[str, Any]:
        provider = _provider(ctx, body.provider)
        specs: list[FaultSpec] = []
        attrs: dict[str, Any] = {"launched_via": "api"}
        scenario = body.scenario_id
        if body.sample_id:
            if not body.split:
                raise HTTPException(400, "split required with sample_id")
            s = _sample(body.split, body.sample_id)
            # the scenario name reveals the fault type -> traces get an opaque label (label isolation)
            request, scenario = s["request"], f"dataset:{body.split}"
            attrs.update({"sample_id": s["sample_id"], "split": body.split})
            if body.inject_sample_faults:
                if body.split.endswith("2"):
                    from ..benchmark import datasets_v2
                    plan = datasets_v2.load(body.split)[1][s["sample_id"]]["faults"]
                else:
                    plan = datasets.load_fault_plans(body.split).get(s["sample_id"], [])
                specs = [FaultSpec.from_dict(f) for f in plan]
        elif body.request:
            request = body.request
        else:
            raise HTTPException(400, "request or sample_id required")
        for i, f in enumerate(body.faults):
            specs.append(FaultSpec.from_dict({**f.model_dump(), "fault_id": f"api-{i + 1}"}))
        inj = FaultInjector(specs, seed=body.seed, gt_store=ctx.gt_store) if specs else None
        task = TaskInput(task_id=f"api-{new_id()[:8]}", scenario_id=scenario, request=request,
                         workflow=(s.get("workflow") if body.sample_id else body.workflow) or "travel")
        try:
            res = await run_task(ctx.tel, ctx.store, task, RunOptions(provider=provider, seed=body.seed, interceptor=inj,
                                                                     attributes=attrs))
        except ProviderError as exc:
            raise HTTPException(502, str(exc)) from exc
        return {"trace_id": res.trace_id, "status": res.status, "outcome": res.result.outcome,
                "reason": res.result.reason, "duration_ms": res.duration_ms, "faults_injected": len(specs)}

    # ------------------------------------------------------------ evaluation
    @app.post("/api/traces/{trace_id}/evaluate")
    async def evaluate(trace_id: str, body: EvalIn) -> dict[str, Any]:
        t = ctx.store.get_trace(trace_id)
        if not t:
            raise HTTPException(404, "trace not found")
        judges = [PlanQualityJudge(_provider(ctx, body.judge_provider))] if body.judge else []
        res = await evaluate_trace(ctx.store, trace_id, _expected_for(t), judges=judges)
        return {**res, "summary": summarize(res["results"])}

    @app.get("/api/traces/{trace_id}/evaluations")
    def evaluations(trace_id: str) -> dict[str, Any]:
        run = ctx.store.latest_evaluation_run(trace_id)
        rows = ctx.store.get_evaluations(trace_id, run) if run else []
        return {"evaluation_run_id": run, "results": rows, "annotations": ctx.store.get_annotations(trace_id)}

    @app.post("/api/traces/{trace_id}/annotations")
    def annotate(trace_id: str, body: AnnotationIn) -> dict[str, Any]:
        if not ctx.store.trace_exists(trace_id):
            raise HTTPException(404, "trace not found")
        aid = ctx.store.insert_annotation({"trace_id": trace_id, **body.model_dump(), "created_at": utc_now_iso()})
        return {"id": aid}

    @app.get("/api/calibration/{metric}")
    def calibration(metric: str) -> dict[str, Any]:
        return agreement_report(ctx.store, metric)

    # ----------------------------------------------------------- attribution
    @app.post("/api/traces/{trace_id}/attribute")
    def run_attribution(trace_id: str, body: AttributeIn) -> dict[str, Any]:
        if not ctx.store.trace_exists(trace_id):
            raise HTTPException(404, "trace not found")
        return attribute(ctx.store, trace_id, body.method).as_dict()

    @app.get("/api/traces/{trace_id}/attributions")
    def attributions(trace_id: str) -> list[dict[str, Any]]:
        return ctx.store.get_attributions(trace_id)

    @app.get("/api/traces/{trace_id}/ground-truth")
    def ground_truth(trace_id: str) -> dict[str, Any]:
        # For human inspection only; disabled by default (R-001: would break blind annotation). Attribution
        # methods never call this.
        if not ctx.settings.expose_ground_truth:
            raise HTTPException(403, "ground truth is not exposed (set MAO_EXPOSE_GROUND_TRUTH=1 on an isolated "
                                     "evaluation instance; never while blind annotation is running)")
        return {"trace_id": trace_id, "faults": ctx.gt_store.get(trace_id),
                "note": "injected-fault labels from the isolated ground-truth store"}

    # ------------------------------------------------------- blind annotation (v1.2)
    blind = BlindAnnotationStore(ctx.store)

    @app.post("/api/annotation/batches")
    def create_batch(body: BatchIn) -> dict[str, Any]:
        missing = [t for t in body.trace_ids if not ctx.store.trace_exists(t)]
        if missing:
            raise HTTPException(404, f"unknown traces: {missing[:3]}")
        ref = None
        if body.reference_split:
            from ..benchmark.v3 import generator as g3
            ref = str(g3.split_dir(body.reference_split) / "references.jsonl")
        items = blind.create_items(body.batch_id, list(dict.fromkeys(body.trace_ids)), ref)
        return {"batch_id": body.batch_id, "n_items": len(items)}

    @app.get("/api/annotation/queue")
    def annotation_queue(annotator: str, batch_id: str | None = None) -> dict[str, Any]:
        # only the caller's own pending items; never other annotators' labels
        return {"annotator": annotator, "pending": blind.pending(annotator, batch_id)}

    @app.get("/api/annotation/items/{item_id}")
    def annotation_item(item_id: str) -> dict[str, Any]:
        item = blind.get_item(item_id)
        if not item:
            raise HTTPException(404, "item not found")
        return blind_view(ctx.store, item)

    @app.post("/api/annotation/items/{item_id}/labels")
    def annotation_label(item_id: str, body: BlindLabelIn) -> dict[str, Any]:
        item = blind.get_item(item_id)
        if not item:
            raise HTTPException(404, "item not found")
        span_ids = {s["span_id"] for s in ctx.store.get_spans(item["trace_id"])}
        try:
            row = validate_label(body.model_dump(), span_ids)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            lid = blind.put_label({"item_id": item_id, **row})
        except Exception as exc:  # unique (item, annotator): labels are immutable, disagreements are kept
            raise HTTPException(409, "this annotator already labelled this item") from exc
        return {"id": lid}

    @app.get("/api/annotation/agreement")
    def annotation_agreement(batch_id: str | None = None) -> dict[str, Any]:
        return agreement(blind.labels(batch_id))

    # ---------------------------------------------------------------- replay
    @app.get("/api/traces/{trace_id}/replay/events")
    def replay_events(trace_id: str) -> dict[str, Any]:
        try:
            return replay.event_replay(ctx.store, trace_id)
        except KeyError as exc:
            raise HTTPException(404, "trace not found") from exc

    @app.post("/api/traces/{trace_id}/replay")
    async def do_replay(trace_id: str, body: ReplayIn) -> dict[str, Any]:
        if not ctx.store.trace_exists(trace_id):
            raise HTTPException(404, "trace not found")
        try:
            if body.mode == "recorded":
                return await replay.recorded_replay(ctx.tel, ctx.store, trace_id)
            return await replay.reexecute(ctx.tel, ctx.store, trace_id, _provider(ctx, body.provider), body.checkpoint_id)
        except (KeyError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/traces/{trace_id}/counterfactual")
    async def do_counterfactual(trace_id: str, body: CounterfactualIn) -> dict[str, Any]:
        try:
            return await replay.counterfactual(ctx.tel, ctx.store, trace_id, body.span_id, _provider(ctx, body.provider))
        except KeyError as exc:
            raise HTTPException(404, "span not found") from exc

    @app.get("/api/traces/{trace_id}/replays")
    def replays(trace_id: str) -> list[dict[str, Any]]:
        return ctx.store.get_replays(trace_id)

    # ------------------------------------------------------------- benchmark
    @app.get("/api/benchmarks")
    def benchmarks() -> dict[str, Any]:
        return {"runs": ctx.store.list_benchmark_runs(), "jobs": ctx.store.list_jobs()}

    @app.get("/api/benchmarks/{run_id}")
    def benchmark(run_id: str) -> dict[str, Any]:
        r = ctx.store.get_benchmark_run(run_id)
        if not r:
            raise HTTPException(404, "benchmark run not found")
        return r

    @app.post("/api/benchmarks")
    async def start_benchmark(body: BenchmarkIn) -> dict[str, Any]:
        _provider(ctx, body.provider)  # validate early
        job = ctx.store.create_job("benchmark", body.model_dump())
        return {"job_id": job["id"], "status": job["status"]}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        j = ctx.store.get_job(job_id)
        if not j:
            raise HTTPException(404, "job not found")
        return j

    @app.post("/api/admin/retention")
    def retention(older_than_days: float, mode: Literal["payloads", "delete"] = "payloads") -> dict[str, Any]:
        return ctx.store.apply_retention(older_than_days, mode)

    @app.get("/api/gate")
    def gate(baseline: str, candidate: str) -> dict[str, Any]:
        b, c = ctx.store.get_benchmark_run(baseline), ctx.store.get_benchmark_run(candidate)
        if not b or not c:
            raise HTTPException(404, "benchmark run not found")
        return compare_runs(b, c, load_gates())

    @app.get("/api/audit")
    def audit() -> dict[str, Any]:
        return run_audit()

    # ------------------------------------------------------------------ OTLP
    @app.post("/v1/traces")
    async def otlp(request: Request) -> Response:
        ctype = request.headers.get("content-type", "")
        if "protobuf" not in ctype:
            raise HTTPException(415, "only application/x-protobuf is supported")
        if int(request.headers.get("content-length") or 0) > OTLP_MAX_BYTES:
            raise HTTPException(413, "OTLP payload too large")
        body = await request.body()
        if len(body) > OTLP_MAX_BYTES:
            raise HTTPException(413, "OTLP payload too large")
        try:
            res = ingest_otlp(ctx.store, body)
        except Exception as exc:  # malformed payload
            raise HTTPException(400, f"invalid OTLP payload: {exc}") from exc
        return Response(content=b"", media_type="application/x-protobuf", headers={"x-mao-ingested": str(res["inserted"]),
                                                                                    "x-mao-duplicates": str(res["duplicates"])})

    # -------------------------------------------------------------- frontend
    dist = PROJECT_ROOT / "frontend" / "dist"
    if dist.exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.startswith(("api/", "v1/")):
                raise HTTPException(404, "not found")
            f = dist / path
            if path and f.is_file() and Path(f).resolve().is_relative_to(dist.resolve()):
                return FileResponse(f)
            return FileResponse(dist / "index.html")

    return app
