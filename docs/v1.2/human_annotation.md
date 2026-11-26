# v1.2 human annotation

**HUMAN_ANNOTATION = NOT RUN.** No real annotators were available. No LLM was used to simulate annotators and no
agreement statistic is reported.

Delivered tooling (tested): blind annotation API + UI page (`/api/annotation/*`, UI "Blind Annotation"), opaque
item ids, allowlisted blind view (request, spans, events, messages, synthetic fact reference; no ground truth, no
attribution output, no evaluation results, no other annotators, no trace attributes), immutable labels
(single/multi root, non-fatal, environment, no fault, insufficient; confidence; evidence spans; rationale), per-
annotator queues, Cohen's κ on status and Jaccard/exact agreement on root sets, `NOT RUN` when < 2 annotators.
Guideline and arbitration: `annotation_guideline.md`. Tests: API blindness test (no GT/attribution/trace id in the
view), validation tests, κ/Jaccard unit tests, browser E2E with real Chromium (`tests/e2e/test_ui_browser.py`).
From v1.4 the annotator identity is the authenticated principal (not client input).

Required to unblock: ≥ 2 independent human annotators, a sample of eval3 traces (pre-registered for promotion:
κ ≥ 0.6), and an annotation instance with `MAO_EXPOSE_GROUND_TRUTH` off.
