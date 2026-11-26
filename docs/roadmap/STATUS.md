# STATUS (live breakpoint)

Last update: 2026-11-26 19:20 (+08:00). Branch `feature/v1.2-independent-validation`.

| Version | State | Gate | Evidence |
|---|---|---|---|
| v1.1 baseline | verified | — | BASELINE_AUDIT.md (149 passed re-run) |
| v1.2 P0 protocol | done | — | commit 8c4f7b4; docs/v1.2/{research_protocol,threat_model}.md |
| v1.2 freeze | done | — | tag `v1.2-freeze` = f7ba288; prereg sha256 fe7add88…; thresholds 712fd788…; robust.yaml 9efb37f9…; manifest 0f37e0b7… |
| v1.2 eval3 data | generated after freeze | audit 2 findings (reported) | commit 9fa0fb2 |
| v1.2 formal runs | RUNNING | — | logs experiments/v1.2/logs/eval3_{mock,ollama}.{out,err} |
| v1.2 P4 annotation tooling | in progress | — | — |
| v1.3 … v2.0 | not started | — | VERSION_PLAN.md |

## Resume commands (if interrupted)

```
# formal runs (separate DBs; outputs experiments/v1.2/runs/bm3-*.json; run id printed to *.out)
MAO_DB_URL=sqlite:///experiments/v1.2/eval_mock_main.db MAO_GROUND_TRUTH_DB_URL=sqlite:///experiments/v1.2/eval_mock_gt.db \
  .venv/Scripts/python experiments/v1.2/run_v12.py --split eval3 --provider mock --name eval3-mock-C-M
MAO_DB_URL=sqlite:///experiments/v1.2/eval_ollama_main.db MAO_GROUND_TRUTH_DB_URL=sqlite:///experiments/v1.2/eval_ollama_gt.db \
  .venv/Scripts/python experiments/v1.2/run_v12.py --split eval3 --provider ollama --limit 240 --subset-seed 1202 --twins 2 --name eval3-ollama-C-O
# then: LLM passes (B3o 300 traces subset_seed 77; B3 DeepSeek <= 10 more calls), DeepSeek runtime smoke (3 tasks),
# report: experiments/v1.2/report_v12.py --mock … --ollama … --deepseek … --out docs/v1.2/statistics_v1.2.md
```
A rerun of an interrupted formal run is a new run id; the interrupted partial run is reported, not silently replaced.
