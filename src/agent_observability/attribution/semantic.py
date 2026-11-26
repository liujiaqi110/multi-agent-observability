"""Semantic-aware graph attribution (v1.1) and its ablations.

Inputs: ONLY trace data (spans/events/messages/trace row) plus the workflow's trusted
verification sources and label-free checks (``scenarios.<name>``: canonical lookup,
request-coverage check, recomputation validators). No fault labels, no scenario/sample names.

Components (each can be switched off for ablation):
  deps        dependency edges (depends_on + message links); off => parent/child tree only
  lineage     origin selection among spans carrying the same wrong value + hop-consistency
              signal (agent output vs the payload it sent); off => a wrong value is attributed
              to where it was *detected* (latest carrier)
  semantic    semantic evaluation signals: canonical fact check of every recorded record,
              LLM output grounding, extraction coverage, scenario recomputation validators
  suppression anomalies with an anomalous dependency ancestor are down-weighted as propagated
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from ..runtime.llm import parse_json
from ..scenarios import get as get_scenario
from ..scenarios.base import Finding, find_numbers, grounded
from ..utils import stable_hash
from .methods import Attribution, Candidate, TraceData, _ancestors, _descendants, build_graph

SEM_VERSION = "semantic-graph-v1.1.1"  # v1.1.1: transient errors never suppressed (post-evaluation fix)
TRANSIENT = {"TimeoutError", "ToolUpstreamError"}
VALUE_KINDS = {"wrong_value_origin", "wrong_value_detected", "hop_alteration", "ungrounded", "omission",
               "contract_violation_upstream"}
BASE = {"wrong_value_origin": 1.0, "hop_alteration": 0.95, "ungrounded": 0.9, "omission": 0.9, "error_leaf": 0.9,
        "contract_violation_upstream": 0.8, "duplicate": 0.6, "wrong_value_detected": 0.85, "error_agent": 0.4}


@dataclass(frozen=True)
class SemanticConfig:
    deps: bool = True
    lineage: bool = True
    semantic: bool = True
    suppression: bool = True
    # finer switches added AFTER the v1.1 evaluation for an exploratory decomposition (independent review
    # R2-001/002/004). Defaults keep the frozen behaviour exactly.
    fact_check: bool = True  # canonical lookup (in this benchmark: the same in-memory data the tools read)
    coverage: bool = True  # extraction coverage (reference = the deterministic parser also used by the mock model)
    grounding: bool = True  # numbers in LLM outputs must appear in their inputs
    validators: bool = True  # scenario recomputation validators
    hop: bool = True  # sender output vs sent payload

    @property
    def name(self) -> str:
        off = [k for k in ("deps", "lineage", "semantic", "suppression", "fact_check", "coverage", "grounding",
                           "validators", "hop") if not getattr(self, k)]
        return "semantic_graph" + "".join(f"-no_{k}" for k in off)


# ------------------------------------------------------------------------- findings
def _records(obj: Any) -> list[dict[str, Any]]:
    out = []
    if isinstance(obj, dict):
        if isinstance(obj.get("id"), str):
            out.append(obj)
        for v in obj.values():
            out.extend(_records(v))
    elif isinstance(obj, list):
        for v in obj:
            out.extend(_records(v))
    return out


def fact_check(d: TraceData, lookup) -> list[Finding]:
    found = []
    for s in d.spans:
        if s["span_kind"] in ("run",):
            continue
        for rec in _records(s.get("output")):
            truth = lookup(rec["id"])
            if not truth:
                continue
            for k, v in rec.items():
                if k == "id" or k not in truth or isinstance(v, (dict, list)):
                    continue
                if v != truth[k]:
                    found.append(Finding("fact_mismatch", s["span_id"], rec["id"], k, v, truth[k]))
    return found


def _llm_input(span: dict[str, Any]) -> Any:
    user = ((span.get("input") or {}).get("user")) or ""
    i = user.rfind("INPUT_JSON:")
    if i < 0:
        return user
    try:
        return json.loads(user[i + len("INPUT_JSON:"):])
    except ValueError:
        return user[i:]


def llm_checks(d: TraceData, spec) -> list[Finding]:
    out = []
    request = ((d.trace.get("input") or {}).get("request")) or ""
    for s in d.spans:
        if s["span_kind"] != "llm" or s["status"] != "ok":
            continue
        purpose = str(s["operation"]).removeprefix("llm:")
        text = (s.get("output") or {}).get("text", "")
        obj, _ = parse_json(text)
        produced = obj if obj is not None else text
        if purpose in spec.extraction_purposes:
            for miss in spec.coverage(request, obj or {}):
                out.append(Finding("omission", s["span_id"], None, miss, None, None, "request fact missing from extraction"))
            pool = find_numbers(request)
        else:
            pool = find_numbers(_llm_input(s))
        for n in find_numbers(produced):
            if not grounded(n, pool):
                out.append(Finding("ungrounded", s["span_id"], None, "number", n, None, "number not present in the input"))
    return out


def _facts(obj: Any) -> set[tuple[str, str]]:
    """(anchor.key, value) facts; record fields anchored by the record id, other scalars by key name only
    (so wrapping an object inside a larger message does not change its facts)."""
    out: set[tuple[str, str]] = set()
    if isinstance(obj, dict):
        anchor = obj.get("id") if isinstance(obj.get("id"), str) else ""
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                out |= _facts(v)
            elif k != "id":
                out.add((f"{anchor}.{k}", json.dumps(v, sort_keys=True, default=str)))
    elif isinstance(obj, list):
        for v in obj:
            out |= _facts(v)
    return out


def hop_checks(d: TraceData) -> list[Finding]:
    """For handoffs where the sender recorded its output first: every fact of that output must be in the
    payload it sent (lost or altered facts => hop_alteration at the send span)."""
    by_id = {s["span_id"]: s for s in d.spans}
    out = []
    for s in d.spans:
        if s["span_kind"] != "message.send":
            continue
        agent = by_id.get(s["parent_span_id"] or "")
        if not agent or agent.get("output") is None or not (s.get("attributes") or {}).get("sender_output_recorded"):
            continue
        a, p = _facts(agent["output"]), _facts(s.get("output"))
        kept = a & p
        if not a or len(kept) == len(a):
            continue  # forwarded intact
        lost = sorted(a - p)[:10]
        out.append(Finding("hop_alteration", s["span_id"], None, "payload", None, None,
                           f"{len(a) - len(kept)} fact(s) of the agent output not in the sent payload: {lost}"))
    return out


def semantic_findings(d: TraceData, cfg: SemanticConfig) -> list[Finding]:
    spec = get_scenario(d.trace.get("workflow") or "travel")
    out: list[Finding] = []
    if cfg.semantic:
        if cfg.fact_check:
            out += fact_check(d, spec.lookup)
        out += [f for f in llm_checks(d, spec)
                if (f.kind == "omission" and cfg.coverage) or (f.kind == "ungrounded" and cfg.grounding)]
        if cfg.validators:
            out += spec.validate(d.spans)
    if cfg.lineage and cfg.hop:
        out += hop_checks(d)
    return out


# --------------------------------------------------------------------------- method
def _tree(d: TraceData) -> dict[str, set[str]]:
    ids = {s["span_id"] for s in d.spans}
    g: dict[str, set[str]] = defaultdict(set)
    for s in d.spans:
        if s["parent_span_id"] in ids:
            g[s["span_id"]].add(s["parent_span_id"])
    return g


def semantic_graph(d: TraceData, cfg: SemanticConfig = SemanticConfig()) -> Attribution:
    g = build_graph(d) if cfg.deps else _tree(d)
    by_id = {s["span_id"]: s for s in d.spans}
    signals: dict[str, list[str]] = defaultdict(list)
    kinds: dict[str, set[str]] = defaultdict(set)
    base: dict[str, float] = {}

    def add(sid: str, kind: str, label: str) -> None:
        if sid not in by_id:
            return
        signals[sid].append(label)
        kinds[sid].add(kind)
        base[sid] = max(base.get(sid, 0.0), BASE[kind])

    findings = semantic_findings(d, cfg)
    # wrong values: from semantic fact checks / recomputation, plus detector events recorded in the trace
    groups: dict[tuple, set[str]] = defaultdict(set)
    for f in findings:
        if f.kind in ("fact_mismatch", "recompute_mismatch"):
            groups[(f.item_id, f.field, json.dumps(f.truth, default=str))].add(f.span_id)
    for e in d.events:
        if e["event_type"] != "fact.mismatch":
            continue
        a = e.get("attributes") or {}
        item, fld = a.get("item_id"), a.get("field")
        if not item or not fld or fld == "id":
            continue
        for s in d.spans:
            if s["span_id"] == e["span_id"]:
                continue
            for r in _records(s.get("output")):
                if r.get("id") == item and fld in r and r[fld] != a.get("verified"):
                    groups[(item, fld, json.dumps(a.get("verified"), default=str))].add(s["span_id"])
    for key, carriers in groups.items():
        label = f"wrong_value:{key[0]}.{key[1]}"
        if cfg.lineage:
            for c in carriers:
                if not (_ancestors(g, c) & carriers):
                    add(c, "wrong_value_origin", label + ":origin")
        else:
            latest = max(carriers, key=lambda c: (by_id[c]["start_ns"], c))
            add(latest, "wrong_value_detected", label + ":detected")
    for f in findings:
        if f.kind in ("ungrounded", "omission", "hop_alteration"):
            add(f.span_id, f.kind, f"{f.kind}:{f.field}")
    # observable runtime signals (same as v1)
    seen: dict[tuple, str] = {}
    for s in sorted((x for x in d.spans if x["span_kind"] == "tool" and x["status"] == "ok"), key=lambda x: x["start_ns"]):
        k = (s["parent_span_id"], s["operation"], stable_hash(s.get("input")))
        if k in seen:
            add(s["span_id"], "duplicate", f"duplicate_of:{seen[k]}")
        else:
            seen[k] = s["span_id"]
    for s in d.spans:
        if s["status"] == "error":
            kind = "error_leaf" if s["span_kind"] in ("tool", "llm", "message.send", "message.receive") else "error_agent"
            add(s["span_id"], kind, f"error:{s['error_type']}")
    for e in d.events:
        if e["event_type"] == "validation.failed" and str((e.get("attributes") or {}).get("contract", "")).endswith("Request"):
            for r in (x for x in d.spans if x["parent_span_id"] == e["span_id"] and x["span_kind"] == "message.receive"):
                for lk in r.get("links") or []:
                    add(lk["span_id"], "contract_violation_upstream", "contract_violation")

    symptoms = {e["span_id"] for e in d.events if e["event_type"] in ("fact.mismatch", "validation.failed")}
    trace_failed = d.trace.get("status") == "failed"
    anomalous = set(base)
    details = {"findings": [f.__dict__ for f in findings][:50], "n_findings": len(findings), "config": cfg.__dict__}
    if not anomalous:
        verdict = "unknown" if (trace_failed or symptoms) else "no_fault"
        return Attribution(cfg.name, SEM_VERSION, verdict, [], details)
    cands = []
    universe = anomalous | symptoms
    for sid in anomalous:
        anc = _ancestors(g, sid) & anomalous
        if kinds[sid] <= {"error_agent"}:
            propagated = bool(anc)  # agent-level failures are explained by any anomalous dependency
        elif by_id[sid]["status"] == "error" and by_id[sid].get("error_type") in TRANSIENT and \
                kinds[sid] <= {"error_leaf"}:
            propagated = False  # v1.1.1 (R2-011): a timeout / upstream 5xx is not caused by bad upstream data
        else:
            # IR-011: only *value* anomalies flow downstream; an unrelated error/duplicate upstream does not
            # explain a local anomaly
            propagated = any(kinds[a] & VALUE_KINDS for a in anc)
        coverage = len(_descendants(g, sid) & universe) / max(len(universe), 1)
        score = base[sid] * (0.2 if (propagated and cfg.suppression) else 1.0) + 0.1 * coverage
        s = by_id[sid]
        cands.append(Candidate(sid, s["agent_id"], s["operation"], score, sorted(set(signals[sid])), propagated))
    cands.sort(key=lambda c: (-c.score, by_id[c.span_id]["start_ns"], c.span_id))
    top = cands[0]
    verdict = "fault" if top.score >= 0.3 and not (cfg.suppression and top.propagated) else "unknown"
    return Attribution(cfg.name, SEM_VERSION, verdict, cands, details)


ABLATIONS = {
    "semantic_graph": SemanticConfig(),
    "semantic_graph-no_deps": SemanticConfig(deps=False),
    "semantic_graph-no_lineage": SemanticConfig(lineage=False),
    "semantic_graph-no_semantic": SemanticConfig(semantic=False),
    "semantic_graph-no_suppression": SemanticConfig(suppression=False),
}
