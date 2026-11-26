# Pilot Report — **PILOT NOT RUN**

No real business integration was authorised for this work: no real tenant, no real users, no real production
traffic, no user feedback. Nothing in this repository is pilot evidence; synthetic tenants (`acme-*`, `beta-*`,
`load`) and mock or local-LLM workloads are test data.

G-PILOT therefore stays **NOT RUN**. Claims that require it — "used in production", "enterprise-proven", customer
outcomes, real SLA attainment — are not made.

## What a pilot would need (prerequisites, not done)
1. Written authorisation and a named owner on the business side; data-processing agreement for trace payloads.
2. Deployment on the target host profile (not the development workstation), WAL archiving, monitoring with alert
   delivery to an on-call rota.
3. Capture mode and retention agreed per data class (`docs/v1.4/data_governance_and_runbook.md`).
4. Success criteria fixed before the pilot (adoption, trace completeness, incident count, operator effort), and a
   feedback channel recorded as data — not summarised by the development agent.
