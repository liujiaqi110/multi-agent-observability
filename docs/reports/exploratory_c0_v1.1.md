# EXPLORATORY decomposition on stored traces of `bm2-20261126T143110-bc1902` (mock)

Not pre-registered; computed after the v1.1 results were known, in response to the independent review. Population: 305 triggered+manifested faulty tasks, 145 clean tasks.

| variant | Top-1 [95% Wilson CI] | clean FP | diff vs graph (v1.0) [paired bootstrap] | McNemar p |
|---|---|---|---|---|
| semantic_graph (frozen) | 89.2% [85.2, 92.2] | 0.0% | +0.239 [+0.190, +0.289] | 2.12e-22 |
| - fact_check | 84.3% [79.8, 87.9] | 0.0% | +0.190 [+0.148, +0.236] | 6.94e-18 |
| - coverage | 86.6% [82.3, 89.9] | 0.0% | +0.213 [+0.167, +0.262] | 5.42e-20 |
| - hop | 79.3% [74.4, 83.5] | 0.0% | +0.141 [+0.105, +0.180] | 2.27e-13 |
| - validators | 89.2% [85.2, 92.2] | 0.0% | +0.239 [+0.190, +0.289] | 2.12e-22 |
| - all four (non-shared signals only: grounding + v1 signals + lineage of detector events) | 71.1% [65.8, 75.9] | 0.0% | +0.059 [+0.033, +0.085] | 7.63e-06 |
| - all four - grounding | 65.9% [60.4, 71.0] | 0.0% | +0.007 [+0.000, +0.016] | 0.5 |
| graph (v1.0) | 65.2% [59.7, 70.4] | 0.0% | +0.000 [+0.000, +0.000] | 1 |

Top-1 by fault class:

| fault class | n | graph (v1.0) | semantic (frozen) | non-shared signals only |
|---|---|---|---|---|
| constraint_omission | 20 | 20.0% | 50.0% | 20.0% |
| duplicate_call | 71 | 98.6% | 100.0% | 100.0% |
| fact_tampering | 28 | 42.9% | 100.0% | 42.9% |
| information_loss | 39 | 15.4% | 69.2% | 17.9% |
| invalid_args | 12 | 100.0% | 100.0% | 100.0% |
| message_corruption | 21 | 14.3% | 95.2% | 23.8% |
| model_generation_error | 39 | 10.3% | 66.7% | 51.3% |
| timeout | 85 | 97.6% | 100.0% | 98.8% |
| tool_error | 45 | 100.0% | 100.0% | 100.0% |
