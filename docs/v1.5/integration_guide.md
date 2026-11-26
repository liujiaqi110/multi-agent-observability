# v1.5 integration guide — connecting external agents (no migration to the MAO runtime)

## 1. Get a token
A tenant admin creates a service account with role `service_account` and issues a token scoped e.g. to
`["ingest:otlp", "trace:read"]` (`docs/v1.4/data_governance_and_runbook.md`). Optionally create a project and pass its
id as `project=` (header `X-MAO-Project`).

## 2. Install and configure the SDK
```
pip install ./sdk/python            # package "mao-sdk" 0.1.0; extras: [langgraph], [openai-agents]
```
```python
import mao_sdk
mao_sdk.configure("https://mao.example.internal", token=os.environ["MAO_TOKEN"], service="claims-agents")
```
Export: OTLP/HTTP protobuf, gzip, bearer token, batch processor (default queue 2048, batch 256, flush 0.5 s,
timeout 5 s). Failure policy: when the platform is unreachable or slow, spans are **dropped** after the exporter
gives up (counted in `mao_sdk.stats()`); the application thread is never blocked (measured: 500 spans emitted in
< 2 s against a dead endpoint). Call `mao_sdk.shutdown()` at exit to flush. Client-side redaction runs before export;
the platform redacts again on ingest.

## 3. Instrument
* Any Python code: `mao_sdk.run / agent / tool / llm / send / receive` context managers (MAO span schema v1:
  `mao.span_kind`, `mao.agent_id`, `mao.operation`, `mao.input_json`, `mao.output_json`, `mao.model`,
  `mao.input_tokens`, `mao.output_tokens`, `mao.error_type`, `mao.message_id`, `mao.receiver_agent_id`,
  `mao.schema_version`). Messages: `send()` returns a reference that `receive()` links to (span link) — the only
  way an agent-to-agent edge appears in the topology. Parent/child spans are not edges.
* **LangGraph / LangChain**: `config={"callbacks": [MaoCallbackHandler(task_id=...)]}`; pass `config` to inner
  `invoke` calls in nodes so the hierarchy is kept. Nodes become agents; no message edges are inferred between nodes.
* **OpenAI Agents SDK**: `set_trace_processors([MaoTracingProcessor()])` (replaces the default exporter: nothing is
  sent to OpenAI) or `add_trace_processor(...)` to keep both. Handoffs become explicit message edges.

## 4. Ingest semantics (platform)
`POST /v1/traces`, `application/x-protobuf` only (OTLP/HTTP JSON and gRPC: not supported), `Content-Encoding:
identity|gzip`, 5 MB limit before and after decompression (bounded decompression), per-credential rate limit
(`MAO_OTLP_RATE_PER_S`, `MAO_OTLP_BURST`; 429 + `Retry-After`; per API process). Response headers
`x-mao-ingested / duplicates / rejected`. Retries: the exporter retries 429/5xx; duplicates of already stored spans
are counted, not duplicated. Late / out-of-order spans are accepted (traces may be partial; a receive span may
arrive before its send span). Spans of another tenant's trace or colliding span ids are rejected. Spans without
causal fields keep `parent_span_id = NULL`; no causality is inferred from timestamps (attribution stays UNKNOWN /
low-confidence for such traces).

## 5. Evaluate and gate
External traces (`scenario_id = external`) are evaluated with framework-agnostic rule metrics:
`error_free_execution`, `handoff_completeness`, `duplicate_calls`, `llm_usage_reported` (+ `task_success` when the
caller supplies an expected outcome). Regression gates return `PASS | FAIL | INCONCLUSIVE`; undecided values (judge
timeout, parse failure) never count as a pass (D-038).
