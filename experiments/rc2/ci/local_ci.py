"""Local replica of the CI jobs in .github/workflows/ci.yml that need neither Docker nor PostgreSQL (rc.2 P4).

Each job runs as in the workflow; stdout/stderr go to ``<out>/<job>.log``, a summary to ``<out>/summary.json``
(exit code, duration, last line). The host here is Windows + the project venv -- NOT the workflow's ubuntu-latest
runner -- so this is recorded as a local Windows replica; jobs that need Docker / PostgreSQL / kind / pnpm are listed
as NOT RUN with the reason. The output directory must not exist (D-064: never overwrite evidence).

    python experiments/rc2/ci/local_ci.py --out experiments/rc2/ci/local-<label>
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PY = sys.executable
HELM = os.environ.get("MAO_HELM") or shutil.which("helm") or r"E:\AI\.tools\helm.exe"

JOBS = [
    ("lint_ruff", [PY, "-m", "ruff", "check", "src", "tests", "experiments", "sdk"]),
    ("unit_security", [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/unit", "tests/security"]),
    ("leakage_audit_v1", [PY, "-m", "agent_observability", "audit"]),
    ("leakage_audit_v2", [PY, "-m", "agent_observability", "audit2"]),
    ("leakage_audit_v3", [PY, "-m", "agent_observability.benchmark.v3.audit"]),
    ("integration_e2e_no_pg", [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/integration", "tests/e2e"]),
    ("sdk_contract", [PY, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider",
                      "tests/integration/test_v15_ingest_sdk.py", "tests/integration/test_v15_adapters.py"]),
    ("bandit", [PY, "-m", "bandit", "-r", "src", "-q", "-ll"]),
    ("helm_lint", [HELM, "lint", "deploy/helm/mao"]),
    ("helm_template", [HELM, "template", "t", "deploy/helm/mao"]),
]
NOT_RUN = {
    "pg_suite": "needs PostgreSQL (mao-pg-test container) -- run separately with -m pg",
    "migration_check": "needs an isolated PostgreSQL instance (DROPs the schema)",
    "frontend_build / browser_e2e / pnpm_audit": "pnpm + Playwright Chromium not part of this replica",
    "gitleaks / trivy_config / image / sbom": "run as Docker containers in the workflow",
    "kind_deploy": "needs Docker (kind)",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        raise SystemExit(f"{out} exists; pick a new label (D-064)")
    out.mkdir(parents=True)
    only = {x for x in a.only.split(",") if x}
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    env.pop("MAO_TEST_PG_URL", None)  # the no-PG jobs must not reach the PG test instance
    summary = {"host": platform.platform(), "python": sys.version.split()[0], "replica": "local Windows (not "
               "ubuntu-latest)", "git_head": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                                         text=True).stdout.strip(), "jobs": {}, "not_run": NOT_RUN}
    for name, cmd in JOBS:
        if only and name not in only:
            continue
        t0 = time.time()
        with open(out / f"{name}.log", "w", encoding="utf-8", newline="\n") as f:
            try:
                rc = subprocess.run(cmd, cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT, timeout=3600).returncode
            except (OSError, subprocess.TimeoutExpired) as exc:
                f.write(f"\n[local_ci] {type(exc).__name__}: {exc}\n")
                rc = -1
        lines = [ln for ln in (out / f"{name}.log").read_text(encoding="utf-8", errors="replace").splitlines()
                 if ln.strip()]
        summary["jobs"][name] = {"exit": rc, "status": "PASS" if rc == 0 else "FAIL",
                                 "seconds": round(time.time() - t0, 1), "last": lines[-1][:300] if lines else ""}
        print(name, summary["jobs"][name]["status"], summary["jobs"][name]["last"][:120], flush=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0 if all(j["exit"] == 0 for j in summary["jobs"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
