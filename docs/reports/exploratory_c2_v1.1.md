# EXPLORATORY decomposition on stored traces of `bm2-20261126T143921-8ac332` (deepseek)

Not pre-registered; computed after the v1.1 results were known, in response to the independent review. Population: 63 triggered+manifested faulty tasks, 24 clean tasks.

| variant | Top-1 [95% Wilson CI] | clean FP | diff vs graph (v1.0) [paired bootstrap] | McNemar p |
|---|---|---|---|---|
| semantic_graph (frozen) | 88.9% [78.8, 94.5] | 0.0% | +0.222 [+0.127, +0.333] | 0.000122 |
| - fact_check | 84.1% [73.2, 91.1] | 0.0% | +0.175 [+0.095, +0.270] | 0.000977 |
| - coverage | 85.7% [75.0, 92.3] | 0.0% | +0.190 [+0.095, +0.286] | 0.000488 |
| - hop | 82.5% [71.4, 90.0] | 0.0% | +0.159 [+0.079, +0.254] | 0.00195 |
| - validators | 88.9% [78.8, 94.5] | 0.0% | +0.222 [+0.127, +0.333] | 0.000122 |
| - all four (non-shared signals only: grounding + v1 signals + lineage of detector events) | 74.6% [62.7, 83.7] | 0.0% | +0.079 [+0.016, +0.143] | 0.0625 |
| - all four - grounding | 71.4% [59.3, 81.1] | 0.0% | +0.048 [+0.000, +0.111] | 0.25 |
| graph (v1.0) | 66.7% [54.4, 77.1] | 4.2% | +0.000 [+0.000, +0.000] | 1 |

Top-1 by fault class:

| fault class | n | graph (v1.0) | semantic (frozen) | non-shared signals only |
|---|---|---|---|---|
| constraint_omission | 2 | 0.0% | 0.0% | 0.0% |
| duplicate_call | 20 | 95.0% | 95.0% | 95.0% |
| fact_tampering | 7 | 57.1% | 100.0% | 57.1% |
| information_loss | 5 | 20.0% | 80.0% | 20.0% |
| invalid_args | 3 | 100.0% | 100.0% | 100.0% |
| message_corruption | 3 | 66.7% | 100.0% | 66.7% |
| model_generation_error | 9 | 11.1% | 77.8% | 55.6% |
| timeout | 18 | 94.4% | 94.4% | 94.4% |
| tool_error | 9 | 88.9% | 100.0% | 100.0% |
