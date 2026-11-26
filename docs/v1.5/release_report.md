# v1.5 release report — External Integration & Model Gateway

Branch `feature/v1.5-integration-gateway` (worktree `E:\AI\mao-v13`), based on v1.4 `03ae1ed`. Local only.

## Delivered
* **mao-sdk 0.1.0** (`sdk/python`): OTLP/HTTP exporter wrapper (gzip, bearer, batch, bounded queue, never raises,
  outcome counters), client-side redaction, span helpers for the MAO schema v1, explicit messages with span links.
* **Integrations** verified against the installed versions: LangGraph 1.2.24 / langchain-core 1.8.5
  (`MaoCallbackHandler`), OpenAI Agents SDK 0.26.0 (`MaoTracingProcessor`). Integration guide:
  `docs/v1.5/integration_guide.md`.
* **OTLP ingress**: gzip with bounded decompression, per-credential rate limit, explicit encodings, external
  message edges (incl. out-of-order receive), redaction on ingest, platform-side event numbering.
* **External evaluation** rule metrics; **quality gate** verdict PASS/FAIL/INCONCLUSIVE.
* **Model gateway** (`gateway/core.py`): routing, per-route timeout / concurrency / bounded jittered retries for
  retryable errors only, circuit breaker, fallback restricted to the same data boundary (cross-boundary fallback is a
  configuration error), atomic budget reservations (migration 6) settled with reported usage, versioned price table
  (`configs/v1.5/prices.yaml`; unknown prices → `cost_status=unknown`, never invented). Structured provider errors
  (timeout / connection / 429 / 5xx retryable; 4xx not). Streaming: NOT IMPLEMENTED (providers are request/response).

## Defects found and fixed
| ID | Severity | Finding | Evidence |
|---|---|---|---|
| D-036 | high | external OTLP events without `mao.sequence` collided on the per-trace unique sequence: any external span with ≥ 2 events per trace failed to ingest | regression test; mutation |
| D-037 | high | external payloads were stored without redaction | regression test; mutation |
| D-038 | high | quality gate passed when a target metric had no decided values (judge timeouts / parse failures); partially undecided metrics were silently computed on the rest | regression test (all and 50 % undecided); mutation |
| D-039 | medium | SDK `configure()` raised when `max_queue_size` < default batch size | SDK test |
| D-040 | medium | OpenAI Agents handoff receiver read at span start (empty) → edge to "unknown", never delivered | real-framework re-run: `triage → math_agent` delivered + linked |
| D-041 | low | my D-038 fix initially counted not-applicable values (attribution on clean tasks) as undecided → v1.0 self-gate INCONCLUSIVE; caught by the existing gate test, fixed (denominator = tasks where the metric applies) | `test_benchmark_job_and_gate` |

## Tests (actual runs)
| Suite | Result |
|---|---|
| Offline full suite (worktree) | 221 passed, 2 skipped (frontend not built; Jaeger not running) |
| Gateway (`test_v15_gateway.py`) | 9 passed (+1 real-model test over local Ollama: passed) |
| Ingest + SDK contract over live HTTP (`test_v15_ingest_sdk.py`) | 5 passed |
| LangGraph adapter offline contract (`test_v15_adapters.py`) | 1 passed |
| PostgreSQL concurrent budget (40 threads × 5, separate pools) | 1 passed: exactly 33 = ⌊10000/300⌋ reservations |
| Mutation checks (`experiments/v1.5/mutation_check.py`) | 7/7 effective; the handoff-receiver control is covered only by the real-model run |
| **Real frameworks with local Ollama qwen2.5:7b** (`experiments/v1.5/framework_e2e.py`) | LangGraph: normal "An apple costs 3 USD." → `error_free_execution` pass; failing (tool `ValueError`) → errors on tool/agent/run, metric fail. OpenAI Agents: normal triage→math_agent handoff, answer 42, edge delivered + linked, handoff_completeness pass; failing (tool raises; the SDK turns it into a message and the agent "completes") → error span recorded, `error_free_execution` fail. Token usage reported on all llm spans; cross-tenant reads 404; SDK exported 12 + 21 spans, 0 failed |
| Real paid providers (DeepSeek / OpenAI) through the gateway or frameworks | NOT RUN (no budget authorization) |

## Gate decision (v1.5, engineering)
**PASS** for the delivered scope: two real frameworks executed (local model) with normal and failing tasks, ingested
per tenant, queried, evaluated and isolated; gateway behaviours tested including real concurrency on PostgreSQL.
Limits: rate limits and breakers are per process; gRPC/JSON OTLP not supported; SDK only for Python; OpenAI Agents
handoff receive spans are derived from the SDK's handoff record + target agent start (documented); the frameworks
were exercised with a local 7B model only.
