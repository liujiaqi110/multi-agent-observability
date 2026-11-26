"""Add the LLM-attribution baseline to a stored v3 run.

    python experiments/v1.2/llm_pass.py <run json> --provider ollama --label B3o_llm_ollama --limit 300 --subset-seed 7
    python experiments/v1.2/llm_pass.py <run json> --provider deepseek --label B3_llm_deepseek --max-calls 20
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from agent_observability.benchmark.v3.runner import llm_pass_v3
from agent_observability.context import build_context
from agent_observability.providers import make_provider


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--provider", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--subset-seed", type=int)
    ap.add_argument("--max-calls", type=int)
    ap.add_argument("--concurrency", type=int, default=2)
    a = ap.parse_args()
    ctx = build_context()
    u = asyncio.run(llm_pass_v3(ctx.store, Path(a.run), make_provider(ctx.settings, a.provider), a.label,
                                limit=a.limit, subset_seed=a.subset_seed, concurrency=a.concurrency,
                                max_calls=a.max_calls))
    print(json.dumps(u))


if __name__ == "__main__":
    main()
