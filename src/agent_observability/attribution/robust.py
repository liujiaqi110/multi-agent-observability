"""v1.2 candidate method ``robust``: non-same-source attribution with noise handling and abstention.

Signals (none of them is the v1.1 same-source family: no copy-of-tool-data lookup, no mock-parser
coverage, no hop-consistency):
  * T0 (trace only): workflow checker events (fact.mismatch lineage), errors, duplicates, contract
    violations, LLM output number grounding (generic), generic request-mention coverage of extraction
    outputs (numbers and non-initial capitalised tokens of the request must survive extraction);
  * T1 (+ independent FactProvider): tool-output records compared with the reference; ``verified``
    mismatches are strong evidence, ``uncertain`` ones weak, ``conflict`` ones are conflicting evidence.
Noise handling: an error on a tool attempt that was followed by a successful attempt of the same call
site is a *recovered* anomaly -> never a root candidate; recovered-only traces get NON_FATAL_ONLY.
Abstention: UNKNOWN when the best score is below ``tau_conf``; CANDIDATE_SET when the best candidates of
different components are within ``tau_margin``. Thresholds come from ``configs/v1.2/robust.yaml``
(tuned on dev3 only, frozen before eval3 exists).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from ..runtime.llm import parse_json
from ..scenarios import get as get_scenario
from ..scenarios.base import find_numbers, grounded
from ..utils import stable_hash
from ..world.facts import FactProvider, NullFactProvider
from .contract import AttributionResult, RankedCandidate
from .methods import TraceData, _ancestors, _descendants, build_graph
from .semantic import _llm_input, _records

VERSION = "robust-v1.2.0"
TRANSIENT_ERRORS = {"TimeoutError", "ToolUpstreamError", "ToolRateLimited", "DatabaseUnavailable"}
VALUE_KINDS = {"checker_origin", "reference_mismatch", "ungrounded", "omission_generic", "contract_upstream"}
BASE = {"checker_origin": 1.0, "reference_mismatch": 0.95, "error_leaf": 0.9, "ungrounded": 0.85,
        "omission_generic": 0.85, "contract_upstream": 0.8, "duplicate": 0.6, "reference_weak": 0.5,
        "error_agent": 0.4}
CLASS_OF = {"checker_origin": None, "reference_mismatch": "data_error", "reference_weak": "data_error",
            "error_leaf": "environment_error", "ungrounded": "agent_reasoning", "omission_generic": "omission",
            "contract_upstream": "message", "duplicate": "duplicate", "error_agent": "agent"}
STOP = {"I", "Please", "USD", "Thanks", "Thank", "Hi", "Hello", "Can", "Could", "What", "Which", "Who", "How",
        "When", "Where", "Give", "Tell", "Total", "Average", "We", "Our", "The", "A", "An", "Need"}


@dataclass(frozen=True)
class RobustConfig:
    use_facts: bool = True
    recovery: bool = True  # noise handling (recovered errors are non-fatal)
    abstention: bool = True
    generic_coverage: bool = True
    tau_conf: float = 0.3
    tau_margin: float = 0.05
    ref_strong_score: float = 0.95  # score of a verified-reference mismatch (dev-tuned)

    @property
    def name(self) -> str:
        n = "robust" + ("" if self.use_facts else "-T0")
        n += "" if self.recovery else "-no_recovery"
        n += "" if self.abstention else "-forced"
        n += "" if self.generic_coverage else "-no_gcov"
        return n


def request_mentions(request: str) -> tuple[list[float], list[str]]:
    nums = [n for n in find_numbers(request) if n > 12]
    toks = []
    for sent in re.split(r"(?<=[.?!;:])\s+", request):
        words = re.findall(r"[A-Za-z][\w&'-]*", sent)
        for i, w in enumerate(words):
            if i > 0 and w[0].isupper() and w not in STOP and len(w) > 1:
                toks.append(w)
    return nums, toks


def _strings(obj: Any) -> str:
    if isinstance(obj, dict):
        return " ".join(_strings(v) for v in obj.values())
    if isinstance(obj, list):
        return " ".join(_strings(v) for v in obj)
    return str(obj) if obj is not None else ""


def recovered_errors(d: TraceData) -> set[str]:
    """Error tool spans followed by a successful attempt of the same call site (same parent+operation)."""
    out = set()
    # D-062: equal wall-clock starts (Windows clock resolution; attempts are no longer separated by a synchronous DB
    # write since ADR-003) made the order -- and the result -- depend on the random span id. The explicit attempt
    # number breaks ties; with distinct timestamps the order (and every frozen v1.2 result) is unchanged.
    tools = sorted((s for s in d.spans if s["span_kind"] == "tool"),
                   key=lambda s: (s["start_ns"], int((s.get("attributes") or {}).get("attempt") or 0),
                                  s.get("end_ns") or 0))
    for i, s in enumerate(tools):
        if s["status"] != "error":
            continue
        for t in tools[i + 1:]:
            if t["parent_span_id"] == s["parent_span_id"] and t["operation"] == s["operation"] and t["status"] == "ok":
                out.add(s["span_id"])
                break
    return out


def robust(d: TraceData, facts: FactProvider | None = None, cfg: RobustConfig = RobustConfig()) -> AttributionResult:
    facts = facts if (facts is not None and cfg.use_facts) else NullFactProvider()
    tier = "T1" if cfg.use_facts and not isinstance(facts, NullFactProvider) else "T0"
    g = build_graph(d)
    by_id = {s["span_id"]: s for s in d.spans}
    sig: dict[str, list[str]] = defaultdict(list)
    kinds: dict[str, set[str]] = defaultdict(set)
    base: dict[str, float] = {}
    support: list[dict[str, Any]] = []
    conflict: list[dict[str, Any]] = []

    def add(sid: str, kind: str, label: str, ev: dict[str, Any] | None = None) -> None:
        if sid not in by_id:
            return
        sig[sid].append(label)
        kinds[sid].add(kind)
        b = cfg.ref_strong_score if kind == "reference_mismatch" else BASE[kind]
        base[sid] = max(base.get(sid, 0.0), b)
        if ev is not None:
            support.append({"span_id": sid, "kind": kind, **ev})

    # --- checker events (the workflow's own verification, visible in the trace): lineage origin
    groups: dict[tuple, set[str]] = defaultdict(set)
    for e in d.events:
        if e["event_type"] != "fact.mismatch":
            continue
        a = e.get("attributes") or {}
        item, fld = a.get("item_id"), a.get("field")
        if not fld or fld == "id":
            continue
        for s in d.spans:
            if s["span_id"] == e["span_id"] or s["span_kind"] == "run":
                continue
            if item:
                hit = any(r.get("id") == item and fld in r and r[fld] != a.get("verified") for r in _records(s.get("output")))
            else:  # aggregate value claims (no record id): carriers are outputs holding the claimed value
                hit = s["span_kind"] in ("tool", "llm", "message.send") and isinstance(s.get("output"), dict) and \
                    s["output"].get(fld) == a.get("claimed") and a.get("claimed") is not None
            if hit:
                groups[(item, fld, json.dumps(a.get("verified"), default=str))].add(s["span_id"])
    for key, carriers in groups.items():
        for c in carriers:
            if not (_ancestors(g, c) & carriers):
                add(c, "checker_origin", f"checker_mismatch:{key[0]}.{key[1]}:origin",
                    {"item": key[0], "field": key[1], "source": "workflow_checker"})
    # --- T1: independent reference
    if tier == "T1":
        ref_groups: dict[tuple, set[str]] = defaultdict(set)
        for s in d.spans:
            if s["span_kind"] in ("run", "agent", "message.receive"):
                continue
            for rec in _records(s.get("output")):
                for k, v in rec.items():
                    if k == "id" or isinstance(v, (dict, list)):
                        continue
                    fr = facts.get(rec["id"], k)
                    if fr is None:
                        continue
                    if fr.status == "conflict":
                        vals = [fr.value] + [a[0] for a in fr.alternatives]
                        if v not in vals:
                            ref_groups[(rec["id"], k, "weak")].add(s["span_id"])
                        elif s["span_kind"] == "tool":
                            conflict.append({"span_id": s["span_id"], "item": rec["id"], "field": k,
                                             "observed": v, "reference": "conflicting sources"})
                    elif v != fr.value:
                        ref_groups[(rec["id"], k, "strong" if fr.status == "verified" else "weak")].add(s["span_id"])
                    elif s["span_kind"] == "tool":
                        pass  # agreement is not evidence of absence of a fault elsewhere
        for (item, k, strength), carriers in ref_groups.items():
            for c in carriers:
                if not (_ancestors(g, c) & carriers):
                    fr = facts.get(item, k)
                    add(c, "reference_mismatch" if strength == "strong" else "reference_weak",
                        f"reference_{strength}:{item}.{k}:origin",
                        {"item": item, "field": k, "reference_status": fr.status if fr else None,
                         "reference_source": fr.source if fr else None, "reference_as_of": fr.as_of if fr else None})
    # --- generic LLM checks
    spec = get_scenario(d.trace.get("workflow") or "travel")
    request = ((d.trace.get("input") or {}).get("request")) or ""
    r_nums, r_toks = request_mentions(request)
    for s in d.spans:
        if s["span_kind"] != "llm" or s["status"] != "ok":
            continue
        purpose = str(s["operation"]).removeprefix("llm:")
        text = (s.get("output") or {}).get("text", "")
        obj, _ = parse_json(text)
        produced = obj if obj is not None else text
        if purpose in spec.extraction_purposes:
            if cfg.generic_coverage:
                out_nums, out_str = find_numbers(produced), _strings(produced).lower()
                lost = [f"number:{n:g}" for n in r_nums if not any(abs(n - m) < 1e-6 for m in out_nums)]
                lost += [f"mention:{t}" for t in r_toks if t.lower() not in out_str]
                if lost:
                    add(s["span_id"], "omission_generic", "request_mention_lost:" + ",".join(lost[:4]),
                        {"lost": lost[:10]})
            pool = find_numbers(request)
        else:
            pool = find_numbers(_llm_input(s))
        for n in find_numbers(produced):
            if not grounded(n, pool):
                add(s["span_id"], "ungrounded", f"ungrounded:{n:g}", {"number": n})
    # --- runtime signals
    recovered = recovered_errors(d) if cfg.recovery else set()
    seen: dict[tuple, str] = {}
    for s in sorted((x for x in d.spans if x["span_kind"] == "tool" and x["status"] == "ok"), key=lambda x: x["start_ns"]):
        k = (s["parent_span_id"], s["operation"], stable_hash(s.get("input")))
        if k in seen:
            add(s["span_id"], "duplicate", f"duplicate_of:{seen[k]}")
        else:
            seen[k] = s["span_id"]
    non_fatal = []
    for s in d.spans:
        if s["status"] != "error" or s["span_kind"] == "run":
            continue
        if s["span_id"] in recovered:
            non_fatal.append({"span_id": s["span_id"], "kind": "recovered_error", "error_type": s["error_type"]})
            continue
        kind = "error_leaf" if s["span_kind"] in ("tool", "llm", "message.send", "message.receive") else "error_agent"
        add(s["span_id"], kind, f"error:{s['error_type']}")
    for e in d.events:
        if e["event_type"] == "validation.failed" and str((e.get("attributes") or {}).get("contract", "")).endswith("Request"):
            for r in (x for x in d.spans if x["parent_span_id"] == e["span_id"] and x["span_kind"] == "message.receive"):
                for lk in r.get("links") or []:
                    add(lk["span_id"], "contract_upstream", "contract_violation")
    # agent-level errors caused only by recovered children are not anomalies either
    for sid in [x for x in base if kinds[x] == {"error_agent"}]:
        kids = [c for c in d.spans if c["parent_span_id"] == sid and c["status"] == "error"]
        if kids and all(c["span_id"] in recovered for c in kids) and d.trace.get("status") != "failed":
            base.pop(sid)
    trace_failed = d.trace.get("status") == "failed"
    if cfg.recovery and not trace_failed:
        # workflow-level recovery: an anomalous call later re-executed (next iteration) without anomaly
        for sid in list(base):
            s = by_id[sid]
            if s["span_kind"] not in ("tool", "llm", "message.send"):
                continue
            later = [t for t in d.spans if t["agent_id"] == s["agent_id"] and t["operation"] == s["operation"]
                     and t["start_ns"] > s["start_ns"] and t["span_id"] not in base]
            if later:
                base.pop(sid)
                non_fatal.append({"span_id": sid, "kind": "superseded_by_reexecution",
                                  "superseded_by": later[-1]["span_id"], "signals": sorted(set(sig[sid]))})
        for sid in [x for x in base if kinds[x] <= {"error_agent"}]:
            if not any(c["parent_span_id"] == sid and c["span_id"] in base for c in d.spans):
                base.pop(sid)
    symptoms = {e["span_id"] for e in d.events if e["event_type"] in ("fact.mismatch", "validation.failed")}
    if not base:
        if non_fatal and not trace_failed:
            return AttributionResult(cfg.name, VERSION, "NON_FATAL_ONLY", [], None, support, conflict,
                                     "only recovered anomalies observed", non_fatal_anomalies=non_fatal,
                                     information_tier=tier)
        if trace_failed or symptoms:
            return AttributionResult(cfg.name, VERSION, "UNKNOWN", [], None, support, conflict,
                                     "failure/symptoms without a localisable anomaly", non_fatal_anomalies=non_fatal,
                                     information_tier=tier)
        return AttributionResult(cfg.name, VERSION, "NO_FAULT", [], None, support, conflict,
                                 non_fatal_anomalies=non_fatal, information_tier=tier)
    anomalous = set(base)
    universe = anomalous | symptoms
    ranked = []
    for sid in anomalous:
        anc = _ancestors(g, sid) & anomalous
        s = by_id[sid]
        if kinds[sid] <= {"error_agent"}:
            propagated = bool(anc)
        elif s["status"] == "error" and s.get("error_type") in TRANSIENT_ERRORS and kinds[sid] <= {"error_leaf"}:
            propagated = False
        else:
            propagated = any(kinds[a] & VALUE_KINDS for a in anc)
        cov = len(_descendants(g, sid) & universe) / max(len(universe), 1)
        score = min(1.0, base[sid] * (0.2 if propagated else 1.0) + 0.1 * cov)
        best_kind = max(kinds[sid], key=lambda k: BASE[k])
        cls = CLASS_OF[best_kind] or {"tool": "data_error", "llm": "agent_reasoning", "message.send": "message"}.get(
            s["span_kind"], "agent")
        ranked.append((score, -s["start_ns"], RankedCandidate(sid, s["agent_id"], s["operation"], round(score, 4), cls,
                                                              sorted(set(sig[sid])))))
    ranked.sort(key=lambda x: (-x[0], -x[1], x[2].span_id))
    cands = [c for _, _, c in ranked]
    top = cands[0]
    conf = top.score
    if not cfg.abstention:
        return AttributionResult(cfg.name, VERSION, "ATTRIBUTED", cands, conf, support, conflict,
                                 non_fatal_anomalies=non_fatal, information_tier=tier)
    if conf < cfg.tau_conf:
        return AttributionResult(cfg.name, VERSION, "UNKNOWN", cands, conf, support, conflict,
                                 f"best ranking score {conf:.2f} < tau_conf {cfg.tau_conf}",
                                 non_fatal_anomalies=non_fatal, information_tier=tier)
    comp = lambda c: (c.agent_id, c.operation)  # noqa: E731
    tied = [c for c in cands if conf - c.score <= cfg.tau_margin]
    if len({comp(c) for c in tied}) > 1:
        return AttributionResult(cfg.name, VERSION, "CANDIDATE_SET", cands, conf, support, conflict,
                                 f"{len(tied)} candidates within margin {cfg.tau_margin}",
                                 candidate_set=[c.span_id for c in tied], non_fatal_anomalies=non_fatal,
                                 information_tier=tier)
    return AttributionResult(cfg.name, VERSION, "ATTRIBUTED", cands, conf, support, conflict,
                             non_fatal_anomalies=non_fatal, information_tier=tier)


def random_baseline(d: TraceData, p_fault: float, seed: int = 0) -> AttributionResult:
    """B6: declares a fault with the dev-set prevalence and ranks eligible spans uniformly at random."""
    import random

    rng = random.Random(f"{seed}|{d.trace['trace_id']}")
    elig = [s for s in d.spans if s["span_kind"] in ("tool", "llm", "message.send")]
    rng.shuffle(elig)
    from .contract import span_class

    cands = [RankedCandidate(s["span_id"], s["agent_id"], s["operation"], round(1 - i / max(len(elig), 1), 4),
                             span_class(s), ["random"]) for i, s in enumerate(elig)]
    status = "ATTRIBUTED" if (cands and rng.random() < p_fault) else "NO_FAULT"
    return AttributionResult("random", "random-v1.2", status, cands if status == "ATTRIBUTED" else [],
                             cands[0].score if status == "ATTRIBUTED" else None)
