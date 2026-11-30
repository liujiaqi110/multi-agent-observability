# MAO · Multi-Agent Observability & Evaluation Platform

[中文](README.md) · **Current version: `v2.0-rc.3` (Release Candidate) — NOT production-ready.**

MAO is a self-hosted AgentOps platform for multi-agent systems. It provides:
* distributed tracing across agents (OpenTelemetry / OTLP) and communication topology;
* outcome and trajectory evaluation, fault injection, experimental root-cause attribution, and three replay modes;
* multi-tenant security and a durable work queue.

Stack: FastAPI, React and PostgreSQL. It deploys with Docker Compose or a Helm chart.

## Release status (read first)

| Gate | Verdict | Meaning |
|---|---|---|
| G-ENG engineering | **PASS (local evidence)** | features, migrations, regression, deployment and rollback were demonstrated; remote CI results are in the release notes |
| G-SEC security | **INCONCLUSIVE** | automated scans and negative tests pass; **no third-party or human security review** |
| G-OPS operations | **FAIL** | 168 h soak, external alert channels, off-site WAL archive and multi-node HA were **not run** |
| G-ALG algorithm | **FAIL** | root-cause attribution did not pass an independent pre-registered experiment; experimental and read-only |
| G-PILOT pilot | **NOT RUN** | no real business, users or traffic |

* Known issue **D-076**: one intermittent failure of an experimental-attribution test. It did not reproduce in 60 runs and its **cause is still unknown**. Platform functionality is not affected.
* Full gates and evidence: [`docs/v2.0/GATE_MATRIX.md`](docs/v2.0/GATE_MATRIX.md). Release report (Chinese): [`docs/rc2/RELEASE_REPORT_RC3.md`](docs/rc2/RELEASE_REPORT_RC3.md).

## Measured results

Every number below comes from raw artifacts kept in this repository. Measurements were taken on one Windows workstation running Docker Desktop.

| Area | Result | Evidence |
|---|---|---|
| Automated tests | **304 passed, 2 skipped**; PostgreSQL suite **16 passed**; mutation checks 6/6, 7/7 | `experiments/rc2/release/full_suite_rc3.txt`, `pg_suite_rc3.txt` |
| End-to-end async concurrency | async API / OTLP ingest, async PostgreSQL driver and pool, trace writing decoupled from execution, bounded backpressure, in-flight limit, model concurrency quota; all 11 concurrency checks PASS | [`docs/rc2/ASYNC_CONCURRENCY_REPORT.md`](docs/rc2/ASYNC_CONCURRENCY_REPORT.md) |
| 1000 in-flight tasks | all 1000 reached a terminal state, 1000 complete traces, each task executed once; at most 32 running at once (queued vs running reported separately) | same report, item 4 |
| Horizontal scaling | 1 → 4 worker containers: backlog throughput **≈ 3.94×** (3.72 → 14.72 tasks/s) | [`docs/rc2/P2_PERF_FOLLOWUP.md`](docs/rc2/P2_PERF_FOLLOWUP.md) §6 |
| Frozen-load SLOs | all SLOs pass at 100 % of the frozen load; latency on par with rc.1 when both run in the same environment | same document, §5 |
| Distributed tracing | OpenTelemetry SDK + OTLP/HTTP ingest, LangGraph and OpenAI Agents SDK adapters; span completeness 100 % (36000/36000) under the frozen load | `tests/integration/test_v15_*` |
| Multi-tenancy | PostgreSQL row-level security, RBAC, token and OIDC authentication, audit log; 0 successful cross-tenant accesses under concurrency; in-cluster isolation test passes on Kubernetes | [`docs/rc2/KUBERNETES_REPORT.md`](docs/rc2/KUBERNETES_REPORT.md) |
| WAL / PITR | measured **RPO 14.5 s, RTO 19.2 s**; point-in-time restore identical to the snapshot. **Limitation: the archive was on the same host and disk, so the drill covers container/volume loss, not host loss** | [`docs/rc2/DR_REPORT.md`](docs/rc2/DR_REPORT.md) |
| Kubernetes | real Helm deployment on kind; rolling update with 0 failed probes out of 585; 2 → 4 workers ≈ 2× faster; recovery after force-killed pods; worker drain; rollback; non-root, read-only root FS, NetworkPolicy enforced | same |
| Monitoring & alerting | Prometheus scraping with a least-privilege token + Alertmanager: database-down alert **fired, delivered, de-duplicated and resolved** end to end | same |

## Architecture

```mermaid
flowchart LR
  subgraph Clients
    SDK["Agents / SDK<br/>OpenTelemetry"]
    UI["React UI"]
    PROM["Prometheus"]
  end
  subgraph API["API (FastAPI, async)"]
    MW["auth · RBAC · in-flight limit · body limits"]
    OTLP["OTLP ingest<br/>(span limit, de-dup)"]
    CTRL["work / trace / evaluation APIs"]
    MET["/metrics<br/>(metrics_reader)"]
  end
  subgraph Workers["Workers (multi-process, bounded concurrency)"]
    ORCH["orchestrator<br/>(DAG, backpressure, retries, timeouts)"]
    TW["TraceWriter<br/>(per-tenant batches)"]
    QUOTA["model concurrency quota<br/>(process / global)"]
  end
  PG[("PostgreSQL<br/>RLS · durable queue · leases & fencing")]
  AM["Alertmanager"]
  SDK -->|OTLP/HTTP| OTLP
  UI --> CTRL
  PROM -->|scrape| MET
  PROM --> AM
  MW --> OTLP & CTRL & MET
  OTLP --> PG
  CTRL -->|enqueue| PG
  PG -->|claim / lease| ORCH
  ORCH --> TW --> PG
  ORCH --> QUOTA
```

Design decisions: [`docs/architecture/adr-003-async-concurrency.md`](docs/architecture/adr-003-async-concurrency.md).

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest -q tests/                            # tests that need no PostgreSQL
python -m agent_observability serve                   # development mode: http://127.0.0.1:8000
```

* Production profile (Docker Compose + PostgreSQL): `docker-compose.prod.yml`; runbooks in `docs/v1.6/runbooks.md`.
* Kubernetes: `deploy/helm/mao`. Before enabling monitoring, read `docs/rc2/KUBERNETES_REPORT.md` and the `values.yaml` notes on `networkPolicy.metricsFromNamespaceLabel`, `metrics-token-sha256` and the `<release>-api-metrics` Service. Issue the scraper token with `mao admin issue-metrics-token`.

## License

This repository **does not include an open-source license yet**. Until the author adds one, all rights are reserved and the code is published for viewing only.
