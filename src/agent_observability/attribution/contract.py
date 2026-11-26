"""Attribution output contract v1.2 (backward compatible with ``Attribution``).

``confidence`` is a ranking score in [0, 1]; it is NOT a calibrated probability (calibration is evaluated
separately). Statuses:
  ATTRIBUTED      one root cause is claimed (ranked_candidates[0])
  CANDIDATE_SET   several candidates cannot be told apart; ``candidate_set`` lists them
  NON_FATAL_ONLY  anomalies were observed but all of them were recovered (no root cause of a failure)
  NO_FAULT        nothing anomalous observed
  UNKNOWN         abstention (``abstention_reason`` says why)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .methods import Attribution

STATUSES = ("ATTRIBUTED", "CANDIDATE_SET", "NON_FATAL_ONLY", "NO_FAULT", "UNKNOWN")
CLAIMS = {"ATTRIBUTED", "CANDIDATE_SET"}
CONTRACT_VERSION = "attribution-contract-v1.2"


@dataclass
class RankedCandidate:
    span_id: str
    agent_id: str | None
    operation: str | None
    score: float
    cause_class: str
    signals: list[str] = field(default_factory=list)


@dataclass
class AttributionResult:
    method: str
    method_version: str
    attribution_status: str
    ranked_candidates: list[RankedCandidate]
    confidence: float | None
    supporting_evidence: list[dict[str, Any]] = field(default_factory=list)
    conflicting_evidence: list[dict[str, Any]] = field(default_factory=list)
    abstention_reason: str | None = None
    candidate_set: list[str] = field(default_factory=list)
    non_fatal_anomalies: list[dict[str, Any]] = field(default_factory=list)
    information_tier: str = "T0"
    contract_version: str = CONTRACT_VERSION

    def __post_init__(self) -> None:
        if self.attribution_status not in STATUSES:
            raise ValueError(f"invalid attribution_status {self.attribution_status}")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def span_class(span: dict[str, Any] | None) -> str:
    """Uniform cause class derived only from the candidate span (applied identically to every method)."""
    if not span:
        return "unknown"
    kind = span.get("span_kind")
    if kind == "tool":
        return "environment_error" if span.get("status") == "error" else "data_error"
    if kind == "llm":
        return "agent_reasoning"
    if kind in ("message.send", "message.receive"):
        return "message"
    return "agent"


def from_legacy(a: Attribution, spans: list[dict[str, Any]], tier: str = "T0") -> AttributionResult:
    by_id = {s["span_id"]: s for s in spans}
    status = {"fault": "ATTRIBUTED", "no_fault": "NO_FAULT"}.get(a.verdict, "UNKNOWN")
    cands = [RankedCandidate(c.span_id, c.agent_id, c.operation, float(c.score), span_class(by_id.get(c.span_id)),
                             list(c.signals)) for c in a.candidates]
    conf = min(1.0, cands[0].score) if cands else None
    return AttributionResult(a.method, a.version, status, cands, conf,
                             abstention_reason="legacy verdict unknown" if status == "UNKNOWN" else None,
                             information_tier=tier)
