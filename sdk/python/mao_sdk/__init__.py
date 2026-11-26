"""mao-sdk: send multi-agent traces from any Python agent application to the MAO platform over OTLP/HTTP.

    import mao_sdk
    mao_sdk.configure(endpoint="http://127.0.0.1:8000", token=os.environ["MAO_TOKEN"], service="my-agents")
    with mao_sdk.agent("planner", "plan") as a:
        with mao_sdk.llm("planner", "llm:plan", model="qwen2.5:7b") as s:
            s.set_output({"text": "..."})
    mao_sdk.shutdown()

Guarantees: export is asynchronous (batch processor, bounded queue); when the platform is down or slow, spans are
dropped (counted in ``stats()``) and the application is never blocked beyond ``export_timeout_s`` at shutdown.
Values are redacted client-side before export (``redact``). The application keeps its own permissions, state and
tool control: the SDK only observes.
"""

from __future__ import annotations

from .client import (
    SCHEMA_VERSION,
    agent,
    configure,
    llm,
    receive,
    run,
    send,
    shutdown,
    span,
    stats,
    tool,
)
from .redaction import redact

__version__ = "0.1.0"
__all__ = ["SCHEMA_VERSION", "agent", "configure", "llm", "receive", "redact", "run", "send", "shutdown", "span",
           "stats", "tool", "__version__"]
