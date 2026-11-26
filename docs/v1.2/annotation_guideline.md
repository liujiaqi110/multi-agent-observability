# Blind root-cause annotation guideline (v1.2)

## What you see / do not see

You see the task request, the final output, every span (agent, operation, kind, status, error, input/output),
events, agent messages and — when available — records of an **independent fact reference** (synthetic; may be
missing, stale, uncertain or conflicting). You never see injected-fault labels, algorithm rankings or
confidences, evaluation results or other annotators' labels. Do not try to obtain them (the ground-truth endpoint
is disabled on annotation instances; access is audited from v1.4).

## Labels (one per item, immutable once submitted)

| status | use when | root spans |
|---|---|---|
| `single_root` | one anomaly caused the final result to be wrong or the task to fail | exactly 1 |
| `multi_root` | two or more independent anomalies each contributed | ≥ 2 |
| `environment` | the cause is an environment problem (timeouts, rate limits, outages, database failures, stale data) | the first failing call(s), optional |
| `non_fatal` | anomalies exist (e.g. a retried error) but the final result is not affected | none (mark them as non-fatal spans) |
| `no_fault` | nothing anomalous and the result looks right | none |
| `insufficient` | something is wrong but the trace and reference do not allow locating it | none |

Also give: confidence 1–5, the spans you used as evidence, and a short rationale (required).

Rules: pick the span where a wrong value or error **originates**, not where it is detected; a retried call that
later succeeded is non-fatal unless the retry itself caused harm; do not infer causality from timing alone — use
data dependencies and messages; when the reference conflicts with the tool and nothing else decides, prefer
`insufficient` over guessing.

## Process and agreement

1. Each item is labelled independently by ≥ 2 annotators (queues are per annotator).
2. Agreement (`GET /api/annotation/agreement`): Cohen's κ on `status`, Jaccard and exact-match on root-span sets.
3. Disagreements are listed per pair. **Arbitration**: a third annotator labels the disputed items blind; the
   majority label becomes the adjudicated label; if no majority, the item is recorded as `disputed` and excluded
   from human-reference metrics (count reported). Original labels are never edited or deleted.
4. Promotion threshold (pre-registered): κ ≥ 0.6 between real annotators.

LLM-assisted labels, if ever produced, must use a distinct annotator id prefix `llm:` and are reported separately;
they never count as human labels.
