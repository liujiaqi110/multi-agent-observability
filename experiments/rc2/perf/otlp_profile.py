"""rc.2 P2: where does the OTLP HTTP request spend the extra ~5 ms? In-process cProfile (wall clock) of N sequential
OTLP posts through the full ASGI app (all middleware, development auth) on the isolated PG; prints the top cumulative
entries. Diagnostic only -- the profiler inflates absolute times; compare shares, not milliseconds.

    python experiments/rc2/perf/otlp_profile.py --n 300 --out <new file>.txt
"""

from __future__ import annotations

import argparse
import asyncio
import cProfile
import io
import os
import pstats
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "experiments" / "rc2" / "async" / "p1"))
sys.path.insert(0, str(ROOT / "experiments" / "rc2" / "perf"))
import common as C  # noqa: E402
from otlp_ablation import _loadtest  # noqa: E402


async def go(n: int, prof: cProfile.Profile) -> None:
    import httpx

    from agent_observability.api.app import create_app

    app = create_app()
    lt = _loadtest()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            for _ in range(30):
                body, _ = lt.otlp_batch(20)
                await c.post("/v1/traces", content=body, headers={"content-type": "application/x-protobuf"})
            prof.enable()
            for _ in range(n):
                body, _ = lt.otlp_batch(20)
                r = await c.post("/v1/traces", content=body, headers={"content-type": "application/x-protobuf"})
                assert r.status_code == 200, r.text
            prof.disable()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        raise SystemExit(f"{out} exists (D-064)")
    C.require_pg()
    C.reset_db()
    os.environ.update(MAO_DB_URL=C.URL, MAO_GROUND_TRUTH_DB_URL=C.URL, MAO_ENV="development", MAO_INPROCESS_WORKER="0")
    from agent_observability.aio_compat import install_event_loop_policy

    install_event_loop_policy()
    prof = cProfile.Profile()
    asyncio.run(go(a.n, prof))
    s = io.StringIO()
    st = pstats.Stats(prof, stream=s)
    st.sort_stats("cumulative").print_stats(60)
    st.sort_stats("tottime").print_stats(30)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(s.getvalue(), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
