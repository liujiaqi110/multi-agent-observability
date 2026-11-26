"""Leakage audit for benchmark v2 (addresses IR-009).

Checks (each reports its evidence, not just a boolean):
  1. exact / near-duplicate requests across splits (number-masked 4-gram Jaccard)
  2. template TEXT overlap (normalised template strings, not template ids)
  3. entity overlap: entity names of one split's pools appearing in another split's requests
  4. fault-mechanism overlap between the evaluation split and dev/calibration
  5. fault/label keys inside sample files
  6. transitive imports: importing the attribution package must not load fault-injection or benchmark code
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from itertools import combinations
from typing import Any

from ..config import PROJECT_ROOT
from . import datasets_v2 as dv

FAULT_KEYS = {"faults", "fault_type", "fault_id", "target_agent", "injected_span_ids", "root_span_id", "mechanism",
              "mechanisms", "fault_class", "fault_classes", "stratum", "scenario_id", "clean_kind"}


def _norm(t: str) -> str:
    return re.sub(r"\d[\d,.]*", "#", re.sub(r"\s+", " ", t.lower())).strip()


def _sh(t: str, n: int = 4) -> set[tuple[str, ...]]:
    w = _norm(t).split()
    return {tuple(w[i:i + n]) for i in range(max(len(w) - n + 1, 1))}


def _keys(o: Any) -> set[str]:
    if isinstance(o, dict):
        return set(o) | set().union(*[_keys(v) for v in o.values()]) if o else set()
    if isinstance(o, list):
        return set().union(*[_keys(v) for v in o]) if o else set()
    return set()


def _pools() -> dict[str, dict[str, Any]]:
    pools = dict(dv.POOLS)
    try:
        from . import datasets_v2_eval as ev

        pools["eval2"] = ev.POOL
    except ImportError:
        pass
    return pools


def _entity_names(split: str, pool: dict[str, Any]) -> set[str]:
    from ..scenarios import approval as ap
    from ..scenarios import data as da
    from ..scenarios import rag

    names = set(pool.get("travel_cities", []))
    a, b = pool["companies"]
    names |= {rag.kb()["companies"][c]["name"] for c in rag.company_ids()[a:b]}
    a, b = pool["products"]
    names |= set(da.PRODUCTS[a:b])
    depts = sorted(ap.org()["departments"].values(), key=lambda x: x["id"])
    a, b = pool["departments"]
    names |= {d["department"] for d in depts[a:b]}
    vendors = sorted(ap.org()["vendors"].values(), key=lambda x: x["id"])
    a, b = pool["vendors"]
    names |= {v["vendor"] for v in vendors[a * 4:b * 4]}
    return names


def transitive_imports() -> list[str]:
    code = ("import sys, agent_observability.attribution.methods, agent_observability.attribution.semantic, "
            "agent_observability.attribution.baselines, agent_observability.attribution.llm_attr; "
            "print('\\n'.join(m for m in sys.modules if '.fault_injection' in m or '.benchmark' in m))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=PROJECT_ROOT, timeout=120)
    if out.returncode != 0:
        return [f"import failed: {out.stderr[-300:]}"]
    return [x for x in out.stdout.splitlines() if x.strip()]


def run_audit_v2(near_dup: float = 0.8) -> dict[str, Any]:
    splits = [s for s in ("dev2", "cal2", "eval2") if (dv.split_dir(s) / "samples.jsonl").exists()]
    data = {s: dv.load(s) for s in splits}
    pools = _pools()
    checks: dict[str, Any] = {}
    findings: list[dict[str, str]] = []
    exact, near = [], []
    for a, b in combinations(splits, 2):
        ra = {_norm(x["request"]): x["sample_id"] for x in data[a][0]}
        rb = {_norm(x["request"]): x["sample_id"] for x in data[b][0]}
        for k in set(ra) & set(rb):
            exact.append([ra[k], rb[k]])
        sa = [(x["sample_id"], _sh(x["request"])) for x in data[a][0]]
        for y in data[b][0]:
            sy = _sh(y["request"])
            for sid, sx in sa:
                j = len(sx & sy) / max(len(sx | sy), 1)
                if j >= near_dup:
                    near.append([sid, y["sample_id"], round(j, 3)])
    checks["exact_request_overlap"] = exact
    checks["near_duplicates"] = {"threshold": near_dup, "count": len(near), "examples": near[:10]}
    tmpl = {s: {w: {_norm(t) for t in pools[s]["templates"][w]} for w in dv.WORKFLOWS} for s in splits}
    checks["template_text_overlap"] = {f"{a}~{b}": {w: sorted(tmpl[a][w] & tmpl[b][w]) for w in dv.WORKFLOWS
                                                    if tmpl[a][w] & tmpl[b][w]} for a, b in combinations(splits, 2)}
    ent = {s: _entity_names(s, pools[s]) for s in splits}
    checks["entity_pool_overlap"] = {f"{a}~{b}": sorted(ent[a] & ent[b]) for a, b in combinations(splits, 2)}
    leaks = []
    for s in splits:
        others = set().union(*[ent[o] for o in splits if o != s]) - ent[s]
        for x in data[s][0]:
            hits = [n for n in others if re.search(r"\b" + re.escape(n) + r"\b", x["request"])]  # whole word, case-sensitive
            if hits:
                leaks.append([x["sample_id"], hits[:3]])
    checks["foreign_entities_in_requests"] = leaks[:20]
    mech = {s: {m for f in data[s][1].values() for m in f["mechanisms"]} for s in splits}
    if "eval2" in mech:
        checks["mechanism_overlap_eval_vs_dev_cal"] = sorted(mech["eval2"] & (mech.get("dev2", set()) | mech.get("cal2", set())))
    checks["label_keys_in_samples"] = {s: sorted(_keys(data[s][0]) & FAULT_KEYS) for s in splits}
    checks["attribution_transitive_imports"] = transitive_imports()
    checks["dataset_versions"] = {s: dv.version(s) for s in splits}
    if exact:
        findings.append({"severity": "high", "issue": "exact duplicate requests across splits"})
    if near:
        findings.append({"severity": "medium", "issue": f"{len(near)} near-duplicate requests across splits"})
    if any(checks["template_text_overlap"].values()):
        findings.append({"severity": "high", "issue": "template text shared across splits"})
    if any(checks["entity_pool_overlap"].values()) or leaks:
        findings.append({"severity": "high", "issue": "entity overlap across splits"})
    if checks.get("mechanism_overlap_eval_vs_dev_cal"):
        findings.append({"severity": "high", "issue": "evaluation reuses dev/cal fault mechanisms"})
    if any(checks["label_keys_in_samples"].values()):
        findings.append({"severity": "high", "issue": "label keys in sample files"})
    if checks["attribution_transitive_imports"]:
        findings.append({"severity": "high", "issue": "attribution transitively imports fault/benchmark code"})
    return {"passed": not findings, "splits": splits, "findings": findings, "checks": checks,
            "limitations": ["Near-duplicate check is lexical; paraphrase-level leakage is not detected.",
                            "Travel origins and the shared catalog/KB/table are the same 'world' across splits; "
                            "only the entities sampled for tasks are partitioned.",
                            "Fault TYPES are shared across splits by necessity; mechanisms (type, target, operator) "
                            "of the evaluation split are disjoint from dev/cal."]}


if __name__ == "__main__":
    print(json.dumps(run_audit_v2(), indent=2, default=str))
