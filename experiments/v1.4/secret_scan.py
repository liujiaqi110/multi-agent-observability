"""Secret scan of tracked files and of the full git history (local repository).

Checks (1) generic secret patterns in every tracked file, (2) that the values of configured secret environment
variables (e.g. DEEPSEEK_API_KEY) occur nowhere in tracked files or in any commit of any branch. Secret values
are never printed. Writes experiments/v1.4/scans/secret_scan.json.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATTERNS = {
    "openai_like_key": r"sk-[A-Za-z0-9_-]{20,}",
    "aws_access_key": r"AKIA[0-9A-Z]{16}",
    "private_key": r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    "mao_token": r"mao_[0-9a-f]{16}_[A-Za-z0-9_-]{30,}",
    "jwt": r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    "password_assignment": r"(?i)(password|passwd|secret)\s*[=:]\s*['\"][^'\"\s$]{8,}['\"]",
}
ENV_SECRETS = ["DEEPSEEK_API_KEY", "MAO_DEEPSEEK_API_KEY", "MAO_OPENAI_API_KEY", "MAO_API_TOKEN"]
ALLOW = {"tests/", "docs/"}  # findings there are reported but reviewed as fixtures/docs (still listed)


def main() -> int:
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    findings = []
    for f in files:
        p = ROOT / f
        if not p.is_file() or p.stat().st_size > 5_000_000:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for name, rx in PATTERNS.items():
            for m in re.finditer(rx, text):
                findings.append({"file": f, "pattern": name, "line": text.count("\n", 0, m.start()) + 1,
                                 "in_test_or_doc": any(f.startswith(a) for a in ALLOW)})
    env_hits = {}
    for var in ENV_SECRETS:
        val = os.environ.get(var, "")
        if len(val) < 8:
            env_hits[var] = "not set (not checked)"
            continue
        in_files = [f for f in files if (ROOT / f).is_file() and val in (ROOT / f).read_text("utf-8", "ignore")]
        hist = subprocess.run(["git", "log", "--all", "-p", "-S", val, "--format=%h"], cwd=ROOT, capture_output=True,
                              text=True).stdout.split()
        env_hits[var] = {"tracked_files": in_files, "commits_containing": [h for h in hist if len(h) <= 12][:20]}
    out = {"tracked_files": len(files), "pattern_findings": findings, "env_secret_values": env_hits}
    (ROOT / "experiments" / "v1.4" / "scans").mkdir(parents=True, exist_ok=True)
    (ROOT / "experiments" / "v1.4" / "scans" / "secret_scan.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps({"tracked_files": len(files), "n_pattern_findings": len(findings),
                      "findings_outside_tests_docs": [x for x in findings if not x["in_test_or_doc"]],
                      "env_secret_values": env_hits}, indent=1))
    leaked = any(isinstance(v, dict) and (v["tracked_files"] or v["commits_containing"]) for v in env_hits.values())
    return 1 if leaked or any(not x["in_test_or_doc"] for x in findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
