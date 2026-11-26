"""Pre-registered v1.1 experiment runs (docs/reports/preregistration_v1.1.md).

Usage: python experiments/run_v11.py c0|c1|c2|llm <run_id_for_llm>
Results go to the platform DB (benchmark_runs) and experiments/runs/<run_id>.json.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys

from agent_observability.benchmark.gate import gates_hash
from agent_observability.benchmark.runner_v2 import llm_pass, run_v2
from agent_observability.config import PROJECT_ROOT
from agent_observability.context import build_context
from agent_observability.providers import MockProvider, make_provider

FROZEN = {"freeze_tag": "v1.1-freeze",
          "freeze_commit": subprocess.run(["git", "rev-list", "-n1", "v1.1-freeze"], capture_output=True, text=True,
                                          cwd=PROJECT_ROOT).stdout.strip(),
          "gates_v2_sha256": gates_hash(PROJECT_ROOT / "experiments" / "gates_v2.yaml")}


async def main(cond: str, arg: str | None) -> None:
    ctx = build_context()
    if cond == "c0":
        row = await run_v2(ctx.store, ctx.gt_store, ctx.tel, split="eval2", provider=MockProvider(), name="v1.1-C0-mock",
                           with_cf=True, frozen=FROZEN)
    elif cond == "c1":
        row = await run_v2(ctx.store, ctx.gt_store, ctx.tel, split="eval2", provider=MockProvider(),
                           name="v1.1-C1-mock-noise0.05", with_cf=False, frozen=FROZEN, noise_rate=0.05)
    elif cond == "c2":
        from agent_observability.benchmark import datasets_v2 as dv
        samples, _ = dv.load("eval2")
        keep = {s["sample_id"] for w in dv.WORKFLOWS for s in [x for x in samples if x["workflow"] == w][:20]}
        orig = dv.load
        dv.load = lambda split: ([s for s in orig(split)[0] if s["sample_id"] in keep], orig(split)[1])  # subset
        try:
            row = await run_v2(ctx.store, ctx.gt_store, ctx.tel, split="eval2", provider=make_provider(ctx.settings, "deepseek"),
                               name="v1.1-C2-deepseek-100", with_cf=False, frozen={**FROZEN, "subset": "first 20/workflow"})
        finally:
            dv.load = orig
    elif cond == "llm":
        row = await llm_pass(ctx.store, ctx.gt_store, arg, make_provider(ctx.settings, "deepseek"), concurrency=4)
    else:
        raise SystemExit("unknown condition")
    print(row["id"])


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
