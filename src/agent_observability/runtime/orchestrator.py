"""Travel-planning multi-agent workflow.

Roles: Supervisor, Researcher, Budget, Planner, Reviewer.
Control flow: sequential pipeline, parallel research (asyncio.gather), conditional
branches (missing constraints, no results, budget downgrade/conflict, review
reject), bounded retries for tools and a bounded Supervisor iteration loop.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from ..storage.store import Store
from ..telemetry.core import SpanHandle, SpanLimitExceeded, Telemetry
from ..tools.executor import ToolExecutor, ToolResult
from ..tools.travel import ToolArgumentError, ToolUpstreamError
from ..utils import new_id, safe_payload, utc_now_iso
from .contracts import (
    BudgetEstimate,
    BudgetRequest,
    Constraints,
    DayPlan,
    FinalResult,
    Itinerary,
    PlanRequest,
    ResearchBundle,
    ResearchRequest,
    Review,
    ReviewRequest,
    TaskInput,
)
from .llm import LLMClient, parse_json
from .messaging import Envelope, Messenger

CHECKPOINT_SCHEMA_VERSION = 2  # v1.3: versioned checkpoints; 1 = legacy rows without a version (same layout)
RESUMABLE_CHECKPOINT_VERSIONS = {1, 2}
RETRYABLE = (TimeoutError, ToolUpstreamError, ToolArgumentError)
SUPERVISOR, RESEARCHER, BUDGET, PLANNER, REVIEWER = "supervisor", "researcher", "budget", "planner", "reviewer"
ROLES = [SUPERVISOR, RESEARCHER, BUDGET, PLANNER, REVIEWER]


class WorkflowFailure(RuntimeError):
    def __init__(self, reason: str, iterations: int = 0):
        super().__init__(reason)
        self.reason = reason
        self.iterations = iterations


@dataclass
class RuntimeConfig:
    max_iterations: int = 3
    max_tool_attempts: int = 3
    max_parse_attempts: int = 2
    tool_timeout_s: float = 0.25
    attractions_per_day: int = 2
    daily_food_per_person: float = 35.0
    place_hold: bool = True
    version: str = "runtime-v1"

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


class TravelWorkflow:
    def __init__(self, tel: Telemetry, store: Store, tools: ToolExecutor, llm: LLMClient, messenger: Messenger,
                 config: RuntimeConfig | None = None):
        self.tel = tel
        self.store = store
        self.tools = tools
        self.llm = llm
        self.msg = messenger
        self.cfg = config or RuntimeConfig()

    # ------------------------------------------------------------------ helpers
    def checkpoint(self, sup: SpanHandle, stage: str, iteration: int, state: dict[str, Any]) -> str:
        cid = new_id()
        seq = sup.event("checkpoint", stage=stage, iteration=iteration, checkpoint_id=cid)
        self.tel.record_checkpoint(  # ADR-003; sequence in memory (the SELECT per checkpoint grew with the table)
            {"checkpoint_id": cid, "trace_id": sup.trace_id, "span_id": sup.span_id, "stage": stage,
             "iteration": iteration, "sequence": self.tel.next_checkpoint_sequence(sup.trace_id),
             "created_at": utc_now_iso(), "state": safe_payload(state),
             "schema_version": CHECKPOINT_SCHEMA_VERSION}
        )
        del seq
        return cid

    async def call_tool(self, agent: SpanHandle, tool: str, args: dict[str, Any], *,
                        depends_on: list[str] | None = None) -> ToolResult:
        last: BaseException | None = None
        for attempt in range(1, self.cfg.max_tool_attempts + 1):
            # ADR-003 producer-side backpressure: suspend this agent step while the TraceWriter buffer is above its
            # high-water mark (bounded memory; nothing is dropped). No-op outside an event loop / without a writer.
            await self.tel.admit()
            try:
                return await self.tools.call(agent, tool, args, depends_on=depends_on or [],
                                             timeout_s=self.cfg.tool_timeout_s, attempt=attempt)
            except RETRYABLE as exc:
                last = exc
                if attempt < self.cfg.max_tool_attempts:
                    agent.event("retry", tool=tool, next_attempt=attempt + 1, reason=type(exc).__name__)
                    await asyncio.sleep(0.001 * attempt)
        assert last is not None
        raise last

    @staticmethod
    def _validate(agent: SpanHandle, model: type, payload: Any):
        try:
            return model.model_validate(payload)
        except ValidationError as exc:
            agent.event("validation.failed", contract=model.__name__, errors=exc.errors(include_url=False)[:5])
            raise WorkflowFailure(f"contract_violation:{model.__name__}") from exc

    # ---------------------------------------------------------------- top level
    async def run(self, task: TaskInput, *, resume: dict[str, Any] | None = None) -> FinalResult:
        with self.tel.span("agent:supervisor", agent_id=SUPERVISOR, operation="supervise", kind="agent",
                           input={"task_id": task.task_id, "request": task.request}) as sup:
            try:
                result = await self._supervise(sup, task, resume)
            except WorkflowFailure as wf:
                result = FinalResult(outcome="failed", reason=wf.reason, iterations=wf.iterations)
            except SpanLimitExceeded as exc:  # rc.2 quota: explicit, attributable failure reason
                result = FinalResult(outcome="failed", reason=f"span_limit_exceeded: {str(exc)[:200]}")
            except Exception as exc:  # any unhandled agent error still terminates the workflow explicitly
                result = FinalResult(outcome="failed", reason=f"unhandled_agent_error:{type(exc).__name__}: {str(exc)[:200]}")
            sup.event("termination", outcome=result.outcome, reason=result.reason, iterations=result.iterations)
            sup.set_output(result)
            if result.outcome == "failed":
                sup.fail("WorkflowFailure", result.reason or "failed")
            return result

    async def _supervise(self, sup: SpanHandle, task: TaskInput, resume: dict[str, Any] | None) -> FinalResult:
        resume_stage = (resume or {}).get("stage")
        state = (resume or {}).get("state") or {}
        if resume_stage:
            sup.event("decision", decision="resume_from_checkpoint", stage=resume_stage,
                      checkpoint_id=(resume or {}).get("checkpoint_id"))
            constraints = Constraints.model_validate(state["constraints"])
        else:
            constraints = await self._parse(sup, task)
            self.checkpoint(sup, "parse", 0, {"constraints": constraints, "exclusions": []})
        missing = constraints.missing()
        if missing:
            sup.event("decision", decision="request_clarification", missing=missing)
            return FinalResult(outcome="clarification", reason="missing_constraints", missing_fields=missing,
                               constraints=constraints)

        exclusions: list[str] = list(state.get("exclusions") or [])
        start_iter = int((resume or {}).get("iteration") or 1) if resume_stage == "research" else 1
        for iteration in range(start_iter, self.cfg.max_iterations + 1):
            corr = f"{task.task_id}:iter{iteration}"
            if resume_stage == "research" and iteration == start_iter:
                research = ResearchBundle.model_validate(state["research"])
                env = self.msg.send(sup, BUDGET, "budget_request",
                                    BudgetRequest(constraints=constraints, research=research, exclusions=exclusions),
                                    correlation_id=corr)
            else:
                env = self.msg.send(sup, RESEARCHER, "research_request",
                                    ResearchRequest(constraints=constraints, iteration=iteration, exclusions=exclusions),
                                    correlation_id=corr)
                research, env = await self._researcher(env, corr)
                if env.receiver == SUPERVISOR:
                    self.msg.receive(sup, env)
                self.checkpoint(sup, "research", iteration, {"constraints": constraints, "exclusions": exclusions,
                                                             "research": research})
                if research.failures.get("search_flights") or research.failures.get("search_hotels"):
                    raise WorkflowFailure("research_tool_failure")
                if not research.flights or not research.hotels:
                    sup.event("decision", decision="no_results", flights=len(research.flights), hotels=len(research.hotels))
                    return FinalResult(outcome="no_feasible_plan", reason="no_search_results", iterations=iteration,
                                       constraints=constraints)

            estimate, env = await self._budget(env, corr)
            if env.receiver == SUPERVISOR:
                self.msg.receive(sup, env)
            self.checkpoint(sup, "budget", iteration, {"constraints": constraints, "exclusions": exclusions,
                                                       "estimate": estimate})
            if estimate.status == "no_options":
                return FinalResult(outcome="no_feasible_plan", reason=estimate.reason, iterations=iteration,
                                   constraints=constraints)
            if estimate.status == "conflict":
                sup.event("decision", decision="budget_conflict", reason=estimate.reason)
                return FinalResult(outcome="budget_conflict", reason=estimate.reason, iterations=iteration,
                                   constraints=constraints)

            plan, env = await self._planner(env, corr)
            review_env = await self._reviewer(env, corr)
            payload, _ = self.msg.receive(sup, review_env)
            review = self._validate(sup, Review, payload)
            self.checkpoint(sup, "review", iteration, {"constraints": constraints, "exclusions": exclusions,
                                                       "plan": plan, "review": review})
            if review.approved:
                hold = None
                if self.cfg.place_hold:
                    res = await self.call_tool(sup, "place_hold", {
                        "hotel_id": plan.hotel["id"], "nights": estimate.nights, "travelers": constraints.travelers,
                        "idempotency_key": f"{task.task_id}:{plan.hotel['id']}",
                    })
                    hold = res.value
                sup.event("decision", decision="approve", iteration=iteration)
                return FinalResult(outcome="plan", plan=plan, hold=hold, iterations=iteration, constraints=constraints)
            exclusions = sorted(set(exclusions) | set(review.exclude_ids))
            sup.event("decision", decision="revise", iteration=iteration, exclusions=exclusions,
                      reasons=[v.get("code") for v in review.violations + review.mismatches])
        raise WorkflowFailure("max_iterations_exceeded", iterations=self.cfg.max_iterations)

    # ----------------------------------------------------------------- roles
    async def _parse(self, sup: SpanHandle, task: TaskInput) -> Constraints:
        obj = None
        for attempt in range(1, self.cfg.max_parse_attempts + 1):
            text, _ = await self.llm.call(sup, "parse_request", {"request": task.request}, json_mode=True)
            obj, status = parse_json(text)
            if obj is not None:
                break
            sup.event("validation.failed", contract="ParsedConstraints", parse_status=status, attempt=attempt)
            if attempt < self.cfg.max_parse_attempts:
                sup.event("retry", tool="llm:parse_request", next_attempt=attempt + 1, reason=status)
        if obj is None:
            raise WorkflowFailure("parse_failed")
        clean: dict[str, Any] = {}
        for key in ("origin", "destination"):
            v = obj.get(key)
            clean[key] = v.strip() if isinstance(v, str) and v.strip() else None
        for key, lo, hi in (("days", 1, 30), ("travelers", 1, 12), ("min_stars", 0, 5)):
            v = obj.get(key)
            try:
                iv = int(v) if v is not None else None
            except (TypeError, ValueError):
                iv = None
            clean[key] = iv if iv is not None and lo <= iv <= hi else None
        try:
            b = float(obj.get("budget")) if obj.get("budget") is not None else None
        except (TypeError, ValueError):
            b = None
        clean["budget"] = b if b and b > 0 else None
        interests = obj.get("interests") or []
        clean["interests"] = [str(i).lower() for i in interests] if isinstance(interests, list) else []
        if clean["travelers"] is None:
            clean["travelers"] = 1
            sup.event("decision", decision="assume_default", field="travelers", value=1)
        if clean["min_stars"] is None:
            clean["min_stars"] = 0
        return Constraints(**clean)

    async def _researcher(self, env: Envelope, corr: str) -> tuple[ResearchBundle, Envelope]:
        with self.tel.span("agent:researcher", agent_id=RESEARCHER, operation="research", kind="agent") as sp:
            payload, _ = self.msg.receive(sp, env)
            req = self._validate(sp, ResearchRequest, payload)
            c = req.constraints
            calls = {
                "search_flights": {"origin": c.origin, "destination": c.destination},
                "search_hotels": {"city": c.destination, "min_stars": c.min_stars},
                "search_attractions": {"city": c.destination, "interests": c.interests},
            }
            results = await asyncio.gather(
                *(self.call_tool(sp, name, args) for name, args in calls.items()), return_exceptions=True
            )
            bundle = ResearchBundle()
            deps = []
            for (name, _), res in zip(calls.items(), results, strict=True):
                if isinstance(res, BaseException):
                    if not isinstance(res, Exception):
                        raise res
                    bundle.failures[name] = type(res).__name__
                    continue
                field = name.removeprefix("search_")
                setattr(bundle, field, list(res.value.get(field, [])))
                bundle.provenance[field] = res.span_id
                deps.append(res.span_id)
            if bundle.failures.get("search_attractions"):
                sp.event("decision", decision="degrade", detail="attractions unavailable; continuing without them")
            sp.set_output(bundle)
            fatal = bundle.failures.get("search_flights") or bundle.failures.get("search_hotels")
            if fatal or not bundle.flights or not bundle.hotels:
                # nothing a downstream agent can do: report back to the supervisor instead of handing off
                out = self.msg.send(sp, SUPERVISOR, "research_result", bundle, correlation_id=corr, depends_on=deps)
            else:
                out = self.msg.send(sp, BUDGET, "budget_request",
                                    BudgetRequest(constraints=c, research=bundle, exclusions=req.exclusions),
                                    correlation_id=corr, depends_on=deps)
            return bundle, out

    async def _budget(self, env: Envelope, corr: str) -> tuple[BudgetEstimate, Envelope]:
        with self.tel.span("agent:budget", agent_id=BUDGET, operation="estimate_budget", kind="agent") as sp:
            payload, recv = self.msg.receive(sp, env)
            req = self._validate(sp, BudgetRequest, payload)
            c, r, excl = req.constraints, req.research, set(req.exclusions)
            flights = [f for f in r.flights if f.get("id") not in excl]
            hotels = [h for h in r.hotels if h.get("id") not in excl and h.get("stars", 0) >= c.min_stars]
            if not flights or not hotels:
                est = BudgetEstimate(status="no_options", reason="no_options_after_filters")
            else:
                flight = min(flights, key=lambda f: (f["price"], f["id"]))
                hotel = min(hotels, key=lambda h: (h["price_per_night"], h["id"]))
                nights = max((c.days or 1) - 1, 1)
                rooms = math.ceil(c.travelers / 2)
                picks = list(r.attractions)[: self.cfg.attractions_per_day * (c.days or 1)]
                adjustments: list[str] = []

                async def estimate(items: list[dict[str, Any]]) -> ToolResult:
                    return await self.call_tool(sp, "calc_budget", {
                        "flight_price": flight["price"], "travelers": c.travelers,
                        "hotel_price_per_night": hotel["price_per_night"], "nights": nights, "rooms": rooms,
                        "attraction_prices": [a["price"] for a in items],
                        "daily_food_per_person": self.cfg.daily_food_per_person,
                    }, depends_on=[recv])

                try:
                    res = await estimate(picks)
                except RETRYABLE as exc:
                    raise WorkflowFailure(f"budget_tool_failure:{type(exc).__name__}") from exc
                if c.budget is not None and res.value["total"] > c.budget and any(a.get("price", 0) > 0 for a in picks):
                    sp.event("decision", decision="downgrade", detail="drop paid attractions", total=res.value["total"])
                    adjustments.append("drop_paid_attractions")
                    picks = [a for a in picks if a.get("price", 0) == 0]
                    try:
                        res = await estimate(picks)
                    except RETRYABLE as exc:
                        raise WorkflowFailure(f"budget_tool_failure:{type(exc).__name__}") from exc
                breakdown = res.value
                if c.budget is not None and breakdown["total"] > c.budget:
                    est = BudgetEstimate(status="conflict", flight=flight, hotel=hotel, attractions=picks, nights=nights,
                                         rooms=rooms, breakdown=breakdown, adjustments=adjustments,
                                         reason=f"minimum total {breakdown['total']} exceeds budget {c.budget}")
                else:
                    est = BudgetEstimate(status="ok", flight=flight, hotel=hotel, attractions=picks, nights=nights,
                                         rooms=rooms, breakdown=breakdown, adjustments=adjustments)
                sp.add_dependencies([res.span_id])
            sp.set_output(est)
            deps = list(sp._tel._deps.get(sp.span_id, []))
            if est.status == "ok":
                out = self.msg.send(sp, PLANNER, "plan_request", PlanRequest(constraints=c, estimate=est),
                                    correlation_id=corr, depends_on=deps)
            else:
                out = self.msg.send(sp, SUPERVISOR, "budget_result", est, correlation_id=corr, depends_on=deps)
            return est, out

    async def _planner(self, env: Envelope, corr: str) -> tuple[Itinerary, Envelope]:
        with self.tel.span("agent:planner", agent_id=PLANNER, operation="build_itinerary", kind="agent") as sp:
            payload, recv = self.msg.receive(sp, env)
            req = self._validate(sp, PlanRequest, payload)
            c, est = req.constraints, req.estimate
            days = [DayPlan(day=i + 1) for i in range(c.days or 1)]
            for idx, a in enumerate(est.attractions):
                days[idx % len(days)].activities.append(a)
            draft = {"destination": c.destination, "hotel": est.hotel, "budget": est.breakdown,
                     "days": [d.model_dump() for d in days]}
            summary, llm_span = await self.llm.call(sp, "plan_summary", draft, json_mode=False, depends_on=[recv])
            plan = Itinerary(destination=c.destination or "", days=days, flight=est.flight or {}, hotel=est.hotel or {},
                             budget=est.breakdown or {}, summary=summary.strip())
            sp.set_output(plan)
            out = self.msg.send(sp, REVIEWER, "review_request", ReviewRequest(constraints=c, plan=plan),
                                correlation_id=corr, depends_on=[recv, llm_span])
            return plan, out

    async def _reviewer(self, env: Envelope, corr: str) -> Envelope:
        with self.tel.span("agent:reviewer", agent_id=REVIEWER, operation="review", kind="agent") as sp:
            payload, recv = self.msg.receive(sp, env)
            req = self._validate(sp, ReviewRequest, payload)
            plan, c = req.plan, req.constraints
            checks = await asyncio.gather(
                self.call_tool(sp, "check_constraints", {"plan": plan.model_dump(), "constraints": c.model_dump()},
                               depends_on=[recv]),
                self.call_tool(sp, "verify_fact", {"kind": "hotel", "item_id": plan.hotel.get("id")}, depends_on=[recv]),
                self.call_tool(sp, "verify_fact", {"kind": "flight", "item_id": plan.flight.get("id")}, depends_on=[recv]),
                return_exceptions=True,
            )
            violations: list[dict[str, Any]] = []
            mismatches: list[dict[str, Any]] = []
            exclude: list[str] = []
            deps = [recv]
            cc = checks[0]
            if isinstance(cc, Exception):
                violations.append({"code": "check_unavailable", "detail": type(cc).__name__})
            else:
                violations.extend(cc.value["violations"])
                deps.append(cc.span_id)
            for kind, claimed, res, fields in (
                ("hotel", plan.hotel, checks[1], ("price_per_night", "stars")),
                ("flight", plan.flight, checks[2], ("price",)),
            ):
                if isinstance(res, Exception):
                    violations.append({"code": f"verify_{kind}_unavailable", "detail": type(res).__name__})
                    continue
                deps.append(res.span_id)
                record = res.value.get("record")
                if not res.value.get("found") or record is None:
                    mismatches.append({"code": f"{kind}_not_found", "item_id": claimed.get("id")})
                    exclude.append(str(claimed.get("id")))
                    sp.event("fact.mismatch", kind=kind, item_id=claimed.get("id"), field="id", claimed=claimed.get("id"),
                             verified=None, verify_span_id=res.span_id, evidence_span_id=recv)
                    continue
                for f in fields:
                    if claimed.get(f) != record.get(f):
                        mismatches.append({"code": f"{kind}_{f}_mismatch", "item_id": claimed.get("id"),
                                           "claimed": claimed.get(f), "verified": record.get(f)})
                        exclude.append(str(claimed.get("id")))
                        sp.event("fact.mismatch", kind=kind, item_id=claimed.get("id"), field=f, claimed=claimed.get(f),
                                 verified=record.get(f), verify_span_id=res.span_id, evidence_span_id=recv)
            approved = not violations and not mismatches
            note_text, llm_span = await self.llm.call(
                sp, "review_note", {"approved": approved, "violations": violations, "mismatches": mismatches},
                json_mode=True, depends_on=deps)
            note_obj, _ = parse_json(note_text)
            review = Review(approved=approved, violations=violations, mismatches=mismatches,
                            exclude_ids=sorted(set(exclude)), note=str((note_obj or {}).get("note", note_text))[:500])
            if not approved:
                sp.event("validation.failed", contract="ReviewChecks",
                         codes=[x.get("code") for x in violations + mismatches])
            sp.set_output(review)
            return self.msg.send(sp, SUPERVISOR, "review_result", review, correlation_id=corr, depends_on=deps + [llm_span])
