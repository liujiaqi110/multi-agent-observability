"""Benchmark v3 independence & leakage audit.

Every check is a pure function of its inputs so that tests can plant known leaks (positive controls) and
clean inputs (negative controls). ``run_audit`` applies them to the real repository/data. A zero-hit result
is only meaningful together with the passing positive-control tests in tests/unit/test_v12_audit.py.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from itertools import combinations
from pathlib import Path
from typing import Any

from ...config import PROJECT_ROOT

LABEL_KEYS = {"category", "injected", "environment", "mechanisms", "fault", "faults", "stratum", "fault_type",
              "fault_class", "designed_identifiable", "roots", "gt"}
LABEL_WORDS = re.compile(r"\b(fault|inject\w*|stale|outage|corrupt\w*|ground[ _]truth|root cause|unidentifiable)\b",
                         re.I)
PARSER_NAMES = {"parse_question", "parse_request", "mock_plan", "mock_parse", "mock_answer", "mock_report",
                "mock_note", "coverage"}
FORBIDDEN_FOR_ATTRIBUTION = ("agent_observability.fault_injection", "agent_observability.benchmark",
                             "agent_observability.world.conditions", "agent_observability.world.truth")
ALLOWED_TRACE_ATTRS = {"runtime_config", "mock_provider", "split"}


def norm(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\{\w+\}", "{}", t.lower())).strip()


def jaccard(a: str, b: str) -> float:
    x, y = set(re.findall(r"\w+", norm(a))), set(re.findall(r"\w+", norm(b)))
    return len(x & y) / len(x | y) if x | y else 0.0


# ------------------------------------------------------------------------------------- checks
def check_label_keys(samples: list[dict[str, Any]]) -> list[str]:
    out = []
    for s in samples:
        keys = set(s) | set(s.get("expected") or {})
        if keys & LABEL_KEYS:
            out.append(f"{s.get('sample_id')}: {sorted(keys & LABEL_KEYS)}")
    return out


def check_label_words(samples: list[dict[str, Any]]) -> list[str]:
    return [f"{s['sample_id']}: {m.group(0)}" for s in samples for m in [LABEL_WORDS.search(s["request"])] if m]


def check_entity_partition(ent: dict[str, set[str]]) -> dict[str, list[str]]:
    return {f"{a}~{b}": sorted(ent[a] & ent[b])[:10] for a, b in combinations(sorted(ent), 2) if ent[a] & ent[b]}


def check_foreign_mentions(samples_by_split: dict[str, list[dict]], names_by_split: dict[str, set[str]]) -> list[str]:
    out = []
    for sp, rows in samples_by_split.items():
        others = set().union(*[n for o, n in names_by_split.items() if o != sp]) - names_by_split.get(sp, set())
        for r in rows:
            hits = [n for n in others if re.search(r"\b" + re.escape(n) + r"\b", r["request"])]
            if hits:
                out.append(f"{r['sample_id']}: {hits[:3]}")
    return out


def check_template_overlap(texts: dict[str, list[str]], near: float = 0.8) -> dict[str, list]:
    exact, close = [], []
    for a, b in combinations(sorted(texts), 2):
        for x in texts[a]:
            for y in texts[b]:
                if norm(x) == norm(y):
                    exact.append([a, b, x[:60]])
                elif jaccard(x, y) >= near:
                    close.append([a, b, round(jaccard(x, y), 2), x[:50], y[:50]])
    return {"exact": exact, "near": close}


def check_crossover(samples_by_split: dict[str, list[dict]]) -> dict[str, int]:
    out = {}
    for a, b in combinations(sorted(samples_by_split), 2):
        ra = {s["request"] for s in samples_by_split[a]}
        ia = {s["task_id"] for s in samples_by_split[a]}
        out[f"{a}~{b}"] = len(ra & {s["request"] for s in samples_by_split[b]}) + \
            len(ia & {s["task_id"] for s in samples_by_split[b]})
    return {k: v for k, v in out.items() if v}


def ast_names(path: Path) -> tuple[set[str], set[str]]:
    """(imported module names, referenced attribute/function names) of a Python file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    mods, names = set(), set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            mods.add(("." * n.level) + (n.module or ""))
            names |= {a.name for a in n.names}
        elif isinstance(n, ast.Attribute):
            names.add(n.attr)
        elif isinstance(n, ast.Name):
            names.add(n.id)
    return mods, names


def check_generator_isolation(files: list[Path]) -> list[str]:
    out = []
    for f in files:
        mods, names = ast_names(f)
        if any("attribution" in m for m in mods):
            out.append(f"{f.name}: imports attribution")
        if names & PARSER_NAMES:
            out.append(f"{f.name}: references {sorted(names & PARSER_NAMES)}")
        if any(m.endswith("runs") or "predict" in m for m in mods):
            out.append(f"{f.name}: imports run outputs")
    return out


def check_attributor_sources(files: list[Path]) -> list[str]:
    """Attributor files must not call same-source lookups or mock parsers (v1.1 B1 is exempt by name)."""
    out = []
    for f in files:
        _, names = ast_names(f)
        bad = names & (PARSER_NAMES | {"lookup", "validate"})
        if bad:
            out.append(f"{f.name}: references {sorted(bad)}")
    return out


def check_transitive_imports(module: str) -> list[str]:
    code = (f"import sys, importlib; importlib.import_module({module!r}); "
            f"print('\\n'.join(sorted(m for m in sys.modules if m.startswith('agent_observability'))))")
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=PROJECT_ROOT)
    if res.returncode:
        return [f"import failed: {res.stderr[-300:]}"]
    loaded = res.stdout.split()
    return sorted(m for m in loaded if m.startswith(FORBIDDEN_FOR_ATTRIBUTION))


def check_trace_attributes(traces: list[dict[str, Any]]) -> list[str]:
    out = []
    for t in traces:
        extra = set(t.get("attributes") or {}) - ALLOWED_TRACE_ATTRS
        if extra:
            out.append(f"{t['trace_id']}: {sorted(extra)}")
        if not str(t.get("scenario_id", "")).startswith("dataset:"):
            out.append(f"{t['trace_id']}: scenario_id {t.get('scenario_id')}")
    return out


def check_label_execution(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Consistency of generator labels with execution: designed category vs ground-truth class, and tasks
    whose clean twin did not reach the expected outcome (expectation/label errors)."""
    from collections import Counter

    cat = Counter((r["category"], r["gt"]["task_class"]) for r in records)
    planned_but_clean = [r["sample_id"] for r in records if r["category"] != "normal" and r["gt"]["task_class"] == "clean"]
    normal_not_clean = [r["sample_id"] for r in records if r["category"] == "normal" and r["gt"]["task_class"] != "clean"]
    return {"category_x_class": {f"{a}|{b}": n for (a, b), n in sorted(cat.items())},
            "planned_but_not_triggered": len(planned_but_clean), "normal_with_anomaly": normal_not_clean}


# ---------------------------------------------------------------------------------- repository
def run_audit(run_json: Path | None = None, main_db_url: str | None = None) -> dict[str, Any]:
    from ...benchmark import datasets_v2
    from ...benchmark.datasets_v2_eval import POOL as V2_EVAL_POOL
    from . import generator

    splits = [s for s in ("dev3", "eval3") if (generator.split_dir(s) / "samples.jsonl").exists()]
    data = {s: generator.load(s) for s in splits}
    samples = {s: data[s][0] for s in splits}
    ent = {s: {e for f in data[s][1].values() for e in f["entities"]} for s in splits}
    pools = {s: generator.pool_entities(s) for s in splits}
    names = {s: {p for p in pools[s]["products"]} | {c["name"] for c in pools[s]["companies"]} |
             {v["vendor"] for v in pools[s]["vendors"]} | {d["department"] for d in pools[s]["departments"]}
             for s in splits}
    tdir = PROJECT_ROOT / "datasets" / "v3" / "templates"
    texts = {s: [t["text"] for ts in json.loads((tdir / f"{s}.json").read_text(encoding="utf-8")).values() for t in ts]
             for s in ("dev3", "eval3") if (tdir / f"{s}.json").exists()}
    texts["v2_all"] = [t for p in (datasets_v2.POOLS["dev2"], datasets_v2.POOLS["cal2"], V2_EVAL_POOL)
                       for ts in p["templates"].values() for t in ts]
    gen_dir = PROJECT_ROOT / "src" / "agent_observability" / "benchmark" / "v3"
    att_dir = PROJECT_ROOT / "src" / "agent_observability" / "attribution"
    checks: dict[str, Any] = {
        "label_keys_in_samples": [x for s in splits for x in check_label_keys(samples[s])],
        "label_words_in_requests": [x for s in splits for x in check_label_words(samples[s])],
        "entity_partition_overlap": check_entity_partition(ent),
        "foreign_entity_mentions": check_foreign_mentions(samples, names),
        "template_overlap": check_template_overlap(texts),
        "task_crossover": check_crossover(samples),
        "generator_isolation": check_generator_isolation([gen_dir / "generator.py", gen_dir / "vocab.py",
                                                          PROJECT_ROOT / "src/agent_observability/world/truth.py"]),
        "attributor_same_source_calls": check_attributor_sources([att_dir / "robust.py", att_dir / "contract.py"]),
        "attributor_transitive_imports": check_transitive_imports("agent_observability.attribution.robust"),
        "mechanism_overlap_dev_eval": sorted({m for f in data.get("dev3", ([], {}))[1].values() for m in f["mechanisms"]} &
                                             {m for f in data.get("eval3", ([], {}))[1].values() for m in f["mechanisms"]}),
    }
    if run_json is not None:
        row = json.loads(Path(run_json).read_text(encoding="utf-8"))
        checks["label_execution"] = check_label_execution(row["samples"])
        if main_db_url:
            from ...storage.store import Store

            st = Store(main_db_url)
            trs = [st.get_trace(r["trace_id"]) for r in row["samples"]]
            checks["trace_attributes"] = check_trace_attributes([t for t in trs if t])
            ids = [r["task_id"] for r in row["samples"]]
            same = [t for t in st.list_traces(experiment_id=row["id"], limit=100000)]
            checks["task_ids_seen_more_than_once_in_main_db"] = len(same) - len(set(x["task_id"] for x in same))
            checks["n_main_traces_for_run"] = len(same)
            del ids
    blocking = ["label_keys_in_samples", "label_words_in_requests", "entity_partition_overlap", "foreign_entity_mentions",
                "task_crossover", "generator_isolation", "attributor_same_source_calls", "attributor_transitive_imports",
                "mechanism_overlap_dev_eval"]
    passed = all(not checks[k] for k in blocking) and not checks["template_overlap"]["exact"]
    if "trace_attributes" in checks:
        passed = passed and not checks["trace_attributes"] and checks["task_ids_seen_more_than_once_in_main_db"] == 0
    return {"audit_version": "audit-v3.0", "splits": splits, "passed": passed, "checks": checks,
            "note": "zero hits are meaningful only with the positive-control tests (tests/unit/test_v12_audit.py)"}


if __name__ == "__main__":
    a = sys.argv[1:]
    print(json.dumps(run_audit(Path(a[0]) if a else None, a[1] if len(a) > 1 else None), indent=1, default=str))
