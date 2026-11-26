# STATUS (live breakpoint)

Last update: 2026-11-26 (+08:00), before a user-initiated host restart.

| Version | State | Gate | Evidence |
|---|---|---|---|
| v1.1 baseline | verified | — | BASELINE_AUDIT.md (149 passed re-run) |
| v1.2 freeze | done | — | tag `v1.2-freeze` = f7ba288; eval3 generated after it (9fa0fb2) |
| v1.2 mock eval | DONE `bm3-20261126T191133-d5a633` (+ B3 DeepSeek 10 calls) | interim G-ALG FAIL (see below) | experiments/v1.2/logs/interim_mock_report.md |
| v1.2 DeepSeek runtime smoke | DONE `bm3-20261126T192256-d30664` (3 tasks) | full run BLOCKED (no budget) | — |
| v1.2 Ollama eval | **INTERRUPTED by host restart at ≈126/240** (run JSON is only written at the end → no result file; partial traces remain in experiments/v1.2/eval_ollama_main.db and harness DB) | must be re-run in full (new run id); the interrupted attempt is reported, not hidden | logs/eval3_ollama.err |
| v1.2 P4 annotation | done (c45478d) | HUMAN_ANNOTATION NOT RUN | — |
| v1.3 | branch `feature/v1.3-production-runtime`, worktree `E:\AI\mao-v13`, commit d9e2a4e | engineering gate PASS (single-host profile) pending one full offline-suite re-run | docs/v1.3/* |
| v1.4 … v2.0 | not started | — | VERSION_PLAN.md |

Interim v1.2 mock verdicts (pre-registered, frozen): H1 NOT SUPPORTED (+0.039, CI [0.000, 0.087], Holm p 0.089,
n = 129 faulty-identifiable — under-powered vs the planned ≈ 290); H3 SUPPORTED; H4 SUPPORTED (A 58/69 vs B/C/D 0/69);
H5 NOT SUPPORTED (coverage cost −6.2 pp); clean FPR 10.3 % (D-026 possessive tokenisation bug in robust generic
coverage) and non-fatal misattribution 23.8 % → FAIL; G-ALG FAIL.

## Resume after restart

1. Docker Desktop: test containers `mao-pg-test` and project `mao-prodtest` were removed before the restart.
2. Re-run the Ollama evaluation (≈ 2 h, GPU heavy — ask the user first if they are using the PC):
   ```
   cd E:\AI\multi-agent-observability
   MAO_DB_URL=sqlite:///experiments/v1.2/eval_ollama2_main.db MAO_GROUND_TRUTH_DB_URL=sqlite:///experiments/v1.2/eval_ollama2_gt.db \
     .venv/Scripts/python experiments/v1.2/run_v12.py --split eval3 --provider ollama --limit 240 --subset-seed 1202 --twins 2 --name eval3-ollama-C-O-rerun
   ```
3. Then B3o: `llm_pass.py experiments/v1.2/runs/bm3-20261126T191133-d5a633.json --provider ollama --label B3o_llm_ollama --limit 300 --subset-seed 77` (MAO_DB_URL = eval_mock_main.db).
4. Final report: `report_v12.py --mock <mock> --ollama <ollama> --deepseek <deepseek smoke> --out docs/v1.2/statistics_v1.2.md`; write remaining v1.2 docs; merge v1.2 into v1.3 branch.
5. v1.3: re-run `PYTHONPATH=src pytest -q` in the worktree (was interrupted), then start v1.4.
