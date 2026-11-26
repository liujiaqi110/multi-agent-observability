"""Input/output contracts of the five roles (validated at every handoff)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

REQUIRED_FIELDS = ("origin", "destination", "days", "budget")
OUTCOMES = ("plan", "clarification", "no_feasible_plan", "budget_conflict", "failed")


class TaskInput(BaseModel):
    task_id: str
    scenario_id: str = "custom"
    request: str
    session_id: str | None = None
    workflow: str = "travel"  # application type: travel | rag | code | data | approval


class Constraints(BaseModel):
    origin: str | None = None
    destination: str | None = None
    days: int | None = Field(default=None, ge=1, le=30)
    travelers: int = Field(default=1, ge=1, le=12)
    budget: float | None = Field(default=None, gt=0)
    interests: list[str] = Field(default_factory=list)
    min_stars: int = Field(default=0, ge=0, le=5)

    def missing(self) -> list[str]:
        return [f for f in REQUIRED_FIELDS if getattr(self, f) in (None, "")]


class ResearchRequest(BaseModel):
    constraints: Constraints
    iteration: int
    exclusions: list[str] = Field(default_factory=list)


class ResearchBundle(BaseModel):
    flights: list[dict[str, Any]] = Field(default_factory=list)
    hotels: list[dict[str, Any]] = Field(default_factory=list)
    attractions: list[dict[str, Any]] = Field(default_factory=list)
    failures: dict[str, str] = Field(default_factory=dict)  # tool -> error type after retries
    provenance: dict[str, str] = Field(default_factory=dict)  # list name -> producing tool span id


class BudgetRequest(BaseModel):
    constraints: Constraints
    research: ResearchBundle
    exclusions: list[str] = Field(default_factory=list)


class BudgetEstimate(BaseModel):
    status: Literal["ok", "conflict", "no_options"]
    flight: dict[str, Any] | None = None
    hotel: dict[str, Any] | None = None
    attractions: list[dict[str, Any]] = Field(default_factory=list)
    nights: int | None = None
    rooms: int | None = None
    breakdown: dict[str, float] | None = None
    adjustments: list[str] = Field(default_factory=list)
    reason: str | None = None


class PlanRequest(BaseModel):
    constraints: Constraints
    estimate: BudgetEstimate


class DayPlan(BaseModel):
    day: int
    activities: list[dict[str, Any]] = Field(default_factory=list)


class Itinerary(BaseModel):
    destination: str
    days: list[DayPlan]
    flight: dict[str, Any]
    hotel: dict[str, Any]
    budget: dict[str, float]
    summary: str


class ReviewRequest(BaseModel):
    constraints: Constraints
    plan: Itinerary


class Review(BaseModel):
    approved: bool
    violations: list[dict[str, Any]] = Field(default_factory=list)
    mismatches: list[dict[str, Any]] = Field(default_factory=list)
    exclude_ids: list[str] = Field(default_factory=list)
    note: str = ""


class FinalResult(BaseModel):
    # travel: plan | clarification | no_feasible_plan | budget_conflict | failed; other workflows define their own
    outcome: str
    reason: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    plan: Itinerary | None = None
    hold: dict[str, Any] | None = None
    iterations: int = 0
    constraints: Constraints | None = None
    artifact: dict[str, Any] | None = None  # non-travel workflows put their deliverable here
