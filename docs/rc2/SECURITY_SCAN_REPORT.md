# rc.2 Security Scan Report

All scans were run locally with free open-source tools on 2026-11-29. Raw outputs are in `experiments/rc2/security/`.
**No third-party or human security review was performed (NOT RUN)**; everything below is automated scanning plus the
development agent's own analysis.

## Summary
| Area | Tool | Before (rc.1 code) | After (rc.2) | Evidence |
|---|---|---|---|---|
| Python dependencies (runtime, exact `pip freeze` of the production image, 43 pkgs) | pip-audit | 0 | 0 | `pip_audit_runtime.json` |
| Python environment of the image | pip-audit | 12 records, all `pip 25.0.1` (6 IDs, fix ≥ 26.2) | pip removed from the production image | `pip_audit_test_env.json` |
| Frontend dependencies | pnpm audit | 0 critical, **1 high** (vite, dev), 8 moderate (vite/esbuild dev; **echarts runtime XSS** GHSA-fgmj-fm8m-jvvx), 1 low | **0 / 0 / 0 / 0** (echarts 6.1, vite 6.4.6, plugin-react 4.7) | `pnpm_audit_raw.txt` + rebuild |
| Production image OS + language packages | Trivy (vuln) | Debian 13 slim: **0 critical, 54 high**, 84 medium, 82 low, 15 unknown (OS packages; 1 high with an upstream fix) | **0** (Alpine 3.24, pip removed) | `trivy_app_before.json`, `trivy_app_after.json`, `trivy_app_after_rootfs.json` |
| Secrets / misconfiguration in the image | Trivy (secret, misconfig) | — | 0 / 0 | `trivy_app_after.json` |
| SBOM | Syft | 2910 components (Debian) | 1139 components (CycloneDX + SPDX) | `sbom_app_before.*`, `sbom_app.cdx.json`, `sbom_app.spdx.json` |
| Secrets in all Git history (47 commits, all refs) | Gitleaks | 0 | 0 | `gitleaks_history.json` |
| Secrets in the working tree incl. untracked artefacts | Gitleaks | 4 (public PGP fingerprints in Trivy reports, false positive) | 0 (narrow allowlist `.gitleaks.toml`) | `gitleaks_worktree_fs.json` |
| Static analysis (medium/high) | Bandit | 0 | 0 | `suite_after_alpine.txt` |
| Dockerfile configuration | Trivy (config) | — | 27 checks passed, 0 failures | `trivy_config.json` |
| Helm chart configuration | Trivy (config) | **chart does not parse** (D-058) | see `docs/rc2/KUBERNETES_REPORT.md` | `trivy_config_helm.json` |
| Dynamic API scan (authenticated, OpenAPI-driven, active + passive) | OWASP ZAP 2.x `zap-api-scan` | 0 FAIL, **4 WARN classes**, 117 PASS | 0 FAIL, 1 WARN (accepted), 119 PASS | `zap_api_scan_run1.log`, `zap_api_scan.log`, HTML/JSON reports |
| Authorization boundary matrix (real stack, 2 tenants × 5 roles) | own script | — | **168 cells, 0 failed** | `authz_matrix.json` |
| Historic privilege-escalation fixes (R3-001…009) | mutation check | 7/7 effective (v1.6) | **7/7 effective** on rc.2 code | `mutation_check_r3_rc2.txt` |

## Defects found and fixed in this round
| ID | Severity | Found by | Defect | Fix | Regression evidence |
|---|---|---|---|---|---|
| D-055 | high (image) | Trivy, pip-audit | Debian base image carried 54 high OS-package CVEs (mostly without fix) and pip 25.0.1 | Alpine base, `apk upgrade`, pip/setuptools upgraded for the build, **pip removed** from the production image | Trivy 0; identical test-suite result on Alpine (253 passed / 2 skipped) |
| D-055b | medium (runtime XSS) | pnpm audit | echarts < 6.1.0 XSS (shipped to browsers); vite/esbuild dev-server issues | echarts 6.1, vite 6.4.6 | pnpm audit 0; `tsc -b && vite build` passes |
| D-056 | low (information disclosure) | review while preparing DAST | `/docs`, `/redoc`, `/openapi.json` served unauthenticated in production | off by default when `MAO_ENV=production` (`MAO_EXPOSE_API_DOCS` to enable) | `tests/security/test_api_docs_exposure.py` |
| D-057 | medium | ZAP | NUL in query/path/JSON reached PostgreSQL → 500; missing `X-Content-Type-Options`, `Cross-Origin-Resource-Policy`; SPA served HTML for `/api`, `/v1` | pure-ASGI `HardeningMiddleware`: 400 for NUL, security headers (+ `Cache-Control: no-store` on API, CSP on the UI); 404 JSON for API roots | `tests/security/test_input_hardening.py`; ZAP re-scan |
| D-058 | high (deployability) | Trivy config | Helm chart does not render (YAML error) — the "template" was never valid | rewritten and verified on a local cluster | `docs/rc2/KUBERNETES_REPORT.md` |

## Accepted / not applicable (with reasons)
* ZAP 100001 "Unexpected Content-Type" on `/` and random non-API paths: the web UI is a single-page app; unknown UI
  routes return `index.html` by design. API roots return 404 JSON.
* setuptools 70.3.0 (CVE-2025-47273 high, CVE-2026-59890 medium, GHSA-xmj3-9gf7-h52w low) reported in the first Alpine
  build: it was pip's *vendored manifest* (`pip/_vendor/vendor.txt`); pip only vendors `pkg_resources`, the vulnerable
  modules (`package_index`, `FileList`, legacy wheel install) are not present. Resolved anyway by removing pip.
* Bandit, Gitleaks history: clean, nothing to accept.

## Not run (and why)
* Third-party penetration test / human security review: requires an external reviewer (NOT RUN).
* Container runtime scanning in a real cluster (admission policies, runtime detection): no production cluster.
* Authenticated ZAP scan as each tenant role: the platform-admin scan covers all operations; per-role authorization is
  covered by the 168-cell matrix instead.
