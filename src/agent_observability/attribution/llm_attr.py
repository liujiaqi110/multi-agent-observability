"""LLM-based attribution baseline: a model reads a compact rendering of the trace and names
the root-cause span(s). Only trace data is shown (no labels, no scenario/sample names).
Parse failures yield verdict ``unknown`` (never a guess)."""

from __future__ import annotations

import json
import time
from typing import Any

from ..providers.base import ModelProvider
from ..runtime.llm import parse_json
from .methods import Attribution, Candidate, TraceData

VERSION = "llm-attr-v2"  # v2: fault definition aligned with the benchmark (one revision on dev2)
SYSTEM = (
    "You are a root-cause analyst for multi-agent system traces. Given spans (id, agent, operation, kind, status, "
    "error, inputs/outputs truncated) and events, identify the span where the FIRST real fault originated (not where "
    "it was detected or propagated). Faults may be tool errors, wrong data returned by tools, wrong or incomplete "
    "model outputs, corrupted or lossy messages between agents, duplicated calls. Definition used for grading: "
    "ANY tool error counts as a fault even if a retry later succeeded; business rules and conventions of the "
    "system (how totals, nights or decisions are computed) are intended behaviour, not faults; a value is wrong "
    "only if it contradicts the data it was derived from or an independent check in the trace. If nothing looks "
    "wrong answer no_fault; if you cannot tell, unknown. Reply ONLY JSON: {\"verdict\": \"fault\"|\"no_fault\"|\"unknown\", "
    "\"root_spans\": [up to 3 span ids, most likely first], \"reason\": \"short\"}."
)


def _short(v: Any, n: int) -> str:
    t = json.dumps(v, ensure_ascii=False, default=str) if not isinstance(v, str) else v
    return t if len(t) <= n else t[:n] + "…"


def render(d: TraceData, max_chars: int = 14000) -> str:
    lines = [f"request: {_short((d.trace.get('input') or {}).get('request'), 400)}",
             f"final status: {d.trace.get('status')} outcome: {d.trace.get('outcome')}", "spans:"]
    ev_by: dict[str, list[str]] = {}
    for e in d.events:
        if e["event_type"] in ("agent.start", "agent.end", "tool.call", "tool.result", "message.send",
                               "message.receive", "handoff", "checkpoint"):
            continue
        ev_by.setdefault(e["span_id"], []).append(f"{e['event_type']}{_short(e.get('attributes'), 160)}")
    for s in sorted(d.spans, key=lambda x: x["start_ns"]):
        if s["span_kind"] == "run":
            continue
        row = (f"- {s['span_id'][:8]} {s['agent_id']} {s['operation']} [{s['span_kind']}] {s['status']}"
               f"{' ' + str(s['error_type']) if s['error_type'] else ''}")
        if s["span_kind"] in ("tool", "llm", "message.send"):
            row += f" in={_short(s.get('input'), 180)} out={_short(s.get('output'), 260)}"
        if s["span_id"] in ev_by:
            row += " events=" + "; ".join(ev_by[s["span_id"]])[:300]
        lines.append(row)
    text = "\n".join(lines)
    return text[:max_chars]


async def llm_attribution(d: TraceData, provider: ModelProvider) -> tuple[Attribution, dict[str, Any]]:
    prompt = render(d)
    t0 = time.perf_counter()
    resp = await provider.complete(purpose="attribution", system=SYSTEM, user=prompt, json_mode=True, temperature=0.0,
                                   seed=7)
    latency = (time.perf_counter() - t0) * 1000
    obj, status = parse_json(resp.text)
    usage = {"model": resp.model, "input_tokens": resp.input_tokens, "output_tokens": resp.output_tokens,
             "cost": resp.cost, "latency_ms": latency, "parse_status": status, "raw": resp.text[:1000],
             "prompt_chars": len(prompt)}
    if obj is None or obj.get("verdict") not in ("fault", "no_fault", "unknown"):
        return Attribution("llm", VERSION, "unknown", [], usage), usage
    prefixes = {s["span_id"][:8]: s for s in d.spans}
    cands = []
    for i, sid in enumerate(obj.get("root_spans") or []):
        s = prefixes.get(str(sid)[:8])
        if s and all(c.span_id != s["span_id"] for c in cands):
            cands.append(Candidate(s["span_id"], s["agent_id"], s["operation"], 1.0 - 0.1 * i, ["llm"]))
    verdict = obj["verdict"] if (cands or obj["verdict"] != "fault") else "unknown"
    return Attribution("llm", VERSION, verdict, cands, {**usage, "reason": str(obj.get("reason"))[:300]}), usage
