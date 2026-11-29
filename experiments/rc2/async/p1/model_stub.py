"""Local OpenAI-compatible stub (127.0.0.1 only, no external call, no cost) that measures how many model requests are
in flight at the same time, across every worker process that talks to it.

    python model_stub.py --port 18911 --delay 0.3
GET /stats -> {"requests", "max_inflight", "inflight", "timeline": [[t, inflight], ...]}; POST /reset clears it.
"""

from __future__ import annotations

import argparse
import asyncio
import time

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

STATE = {"requests": 0, "inflight": 0, "max_inflight": 0, "timeline": [], "t0": time.time()}
DELAY = 0.3


async def chat(request: Request) -> JSONResponse:
    await request.body()
    STATE["requests"] += 1
    STATE["inflight"] += 1
    STATE["max_inflight"] = max(STATE["max_inflight"], STATE["inflight"])
    STATE["timeline"].append([round(time.time() - STATE["t0"], 3), STATE["inflight"]])
    try:
        await asyncio.sleep(DELAY)
    finally:
        STATE["inflight"] -= 1
        STATE["timeline"].append([round(time.time() - STATE["t0"], 3), STATE["inflight"]])
    return JSONResponse({"choices": [{"message": {"content": "ok"}}],
                         "usage": {"prompt_tokens": 3, "completion_tokens": 1}})


async def stats(_: Request) -> JSONResponse:
    return JSONResponse({k: v for k, v in STATE.items() if k != "t0"})


async def reset(_: Request) -> JSONResponse:
    STATE.update(requests=0, inflight=0, max_inflight=0, timeline=[], t0=time.time())
    return JSONResponse({"ok": True})


app = Starlette(routes=[Route("/v1/chat/completions", chat, methods=["POST"]), Route("/stats", stats),
                        Route("/reset", reset, methods=["POST"])])

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18911)
    ap.add_argument("--delay", type=float, default=0.3)
    a = ap.parse_args()
    DELAY = a.delay
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")
