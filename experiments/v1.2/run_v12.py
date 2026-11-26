"""Run benchmark v3 on a split with a provider.

    python experiments/v1.2/run_v12.py --split dev3 --provider mock --name dev3-mock
    python experiments/v1.2/run_v12.py --split eval3 --provider ollama --limit 150 --subset-seed 12 --twins 2

Uses the main DB from MAO_DB_URL (default data/mao.db); harness DB per run under experiments/v1.2/harness/.
"""

from __future__ import annotations

import argparse
import asyncio
import json

from agent_observability.benchmark.v3.runner import run_v3
from agent_observability.context import build_context
from agent_observability.providers import make_provider


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", required=True)
    ap.add_argument("--provider", default="mock")
    ap.add_argument("--name", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--subset-seed", type=int, default=None)
    ap.add_argument("--twins", type=int, default=1)
    ap.add_argument("--no-interventions", action="store_true")
    ap.add_argument("--only", nargs="*", default=None)
    a = ap.parse_args()
    ctx = build_context()
    prov = make_provider(ctx.settings, a.provider)
    row = asyncio.run(run_v3(ctx.store, ctx.gt_store, ctx.tel, split=a.split, provider=prov,
                             name=a.name or f"{a.split}-{a.provider}", limit=a.limit, only=a.only,
                             interventions=not a.no_interventions, twin_repeats=a.twins, subset_seed=a.subset_seed))
    ctx.tel.flush()
    print(json.dumps({"run_id": row["id"], "n": row["summary"]["n_records"]}))


if __name__ == "__main__":
    main()
