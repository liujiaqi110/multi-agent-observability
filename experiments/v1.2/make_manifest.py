"""Write docs/v1.2/baseline_manifest.json: frozen methods with code/config hashes and information budgets.

    python experiments/v1.2/make_manifest.py
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "agent_observability"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def main() -> None:
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
    att = SRC / "attribution"
    common = [att / "methods.py", att / "contract.py"]
    m = {
        "B0_graph_v1.0": {"code": [att / "methods.py"], "version": "graph-v1", "tier": "T0",
                          "features": "errors, duplicates, contract violations, checker fact.mismatch lineage; "
                                      "parent/child + depends_on + message links", "frozen_since": "v1.0 (b0e6f66)"},
        "B1_semantic_v1.1": {"code": [att / "semantic.py"], "version": "semantic-graph-v1.1.1",
                             "tier": "T1-same-source",
                             "features": "B0 + scenario lookup (= copy of tool data) + mock-parser coverage + hop "
                                         "consistency + grounding + validators", "frozen_since": "v1.1 (627f68c)"},
        "B2_semantic_v1.1_no_same_source": {"code": [att / "semantic.py"], "version": "semantic-graph-v1.1.1",
                                            "config": {"fact_check": False, "coverage": False, "hop": False},
                                            "tier": "T0", "features": "B1 minus the three same-source families "
                                            "(grounding and validators kept; data/approval/rag define no validators)"},
        "B3_llm_deepseek": {"code": [att / "llm_attr.py"], "version": "llm-attr-v2", "tier": "T0",
                            "model": "deepseek (API-reported model id recorded per call)",
                            "inference": {"temperature": 0.0, "seed": 7, "json_mode": True,
                                          "trace_rendering": "260 chars per span output, 14000 chars total"},
                            "status": "smoke only (max 20 calls); full evaluation BLOCKED: no paid budget"},
        "B3o_llm_ollama": {"code": [att / "llm_attr.py"], "version": "llm-attr-v2", "tier": "T0",
                           "model": "qwen2.5:7b (local Ollama)", "inference": {"temperature": 0.0, "seed": 7},
                           "status": "seeded subset of 300 eval3 mock traces (local compute budget)"},
        "B4_earliest_error": {"code": [att / "methods.py"], "version": "baseline-v1", "tier": "T0"},
        "B5_last_error": {"code": [att / "methods.py"], "version": "baseline-v1", "tier": "T0"},
        "B6_random": {"code": [att / "robust.py"], "version": "random-v1.2", "tier": "T0",
                      "hyperparameters": {"p_fault": "configs/v1.2/robust.yaml:random_p_fault (dev3 prevalence)"},
                      "seed": "per trace: f'0|{trace_id}'"},
        "M_robust_T0": {"code": [att / "robust.py"], "version": "robust-v1.2.0", "tier": "T0",
                        "features": "checker lineage, errors with recovery handling, duplicates, contract violations, "
                                    "LLM number grounding, generic request-mention coverage",
                        "hyperparameters": "configs/v1.2/robust.yaml"},
        "M_robust_T1": {"code": [att / "robust.py"], "version": "robust-v1.2.0", "tier": "T1",
                        "features": "M_robust_T0 + synthetic independent FactProvider snapshot",
                        "hyperparameters": "configs/v1.2/robust.yaml"},
    }
    out = {"git_head_when_written": head, "contract": rel(att / "contract.py"), "methods": {}, "configs": {},
           "harness": {}, "information_tiers": {
               "T0": "spans, events, messages, trace row (incl. request)",
               "T1": "T0 + FactProvider (synthetic reference snapshot of the split)",
               "T1-same-source": "T0 + scenario lookup tables + mock parser (v1.1 only)"},
           "cost_model": "mock methods: CPU latency measured per task (all synchronous methods together); LLM methods: "
                         "tokens and latency per call recorded; DeepSeek price not asserted (unknown/estimated)",
           "runtime_seed": 1, "note": "Comparisons are only pooled within a tier; T1 vs T0 differences are reported "
                                      "separately as information-budget effects."}
    for k, v in m.items():
        v = dict(v)
        v["code"] = {rel(p): sha(p) for p in v["code"] + common}
        out["methods"][k] = v
    for p in ["configs/v1.2/robust.yaml", "configs/v1.2/evaluation_thresholds.yaml"]:
        out["configs"][p] = sha(ROOT / p)
    for p in ["src/agent_observability/benchmark/v3/generator.py", "src/agent_observability/benchmark/v3/vocab.py",
              "src/agent_observability/benchmark/v3/runner.py", "src/agent_observability/benchmark/v3/scoring.py",
              "src/agent_observability/benchmark/v3/stats.py", "src/agent_observability/benchmark/v3/audit.py",
              "src/agent_observability/world/truth.py", "src/agent_observability/world/facts.py",
              "src/agent_observability/world/conditions.py", "datasets/v3/templates/dev3.json",
              "datasets/v3/templates/eval3.json", "experiments/v1.2/report_v12.py"]:
        out["harness"][p] = sha(ROOT / p)
    (ROOT / "docs" / "v1.2" / "baseline_manifest.json").write_text(json.dumps(out, indent=1), encoding="utf-8",
                                                                     newline="\n")
    print("ok", len(out["methods"]))


if __name__ == "__main__":
    main()
