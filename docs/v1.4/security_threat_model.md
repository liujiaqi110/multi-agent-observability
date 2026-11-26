# v1.4 security threat model (STRIDE, scoped to the platform as built)

Assets: traces/spans/messages (customer agent data), evaluation/annotation results, ground truth, API tokens,
model-provider keys, audit log, queue/side-effect records. Actors: tenant users (OIDC), service accounts
(tokens), platform admins, unauthenticated network clients, malicious tenants, compromised agents emitting traces.

| Threat | Vector | Control (code) | Test / evidence | Residual |
|---|---|---|---|---|
| Spoofing: forged / stolen token | bearer token replay | 256-bit secrets, hash-only storage, expiry, revocation, rotation, last-use (`security/identity.py`) | token lifecycle test; secret not in DB | no binding to client/IP; no MFA (IdP's job) |
| Spoofing: forged JWT | alg=none, HS/RS confusion, wrong iss/aud, expired, foreign key | RS256/ES256 allowlist, required claims, configured JWKS only (`security/oidc.py`) | OIDC tests | browser login flow (code+PKCE, CSRF, nonce) not implemented — UI uses tokens |
| Tenant spoofing | client-chosen tenant header | tenant from token / user bindings; header only selects among bindings | OIDC tenant selection test | — |
| Tampering: cross-tenant OTLP injection | trace/span id of another tenant | reject foreign trace ids and colliding span ids (`telemetry/otlp.py`) | OTLP test + mutation check | rejected count is visible (no content) |
| Tampering: audit rewrite | app role UPDATE/DELETE | no API; PG grants SELECT/INSERT only; RLS | PG test | DB owner can still alter; not WORM |
| Repudiation | missing actor on actions | audit row per mutating request + every deny, request id, actor, tenant (`security/audit.py`) | audit tests | reads are audited only for ground truth & cross-tenant admin access |
| Information disclosure: IDOR/BOLA | guess ids of other tenants | ownership check on every trace/work/item/run route, 404 (`api/app.py` helpers) | route-by-route IDOR test + mutation | — |
| Disclosure: lists/aggregates | unfiltered queries | tenant filter on lists, counts, stats, benchmarks, work, annotations, audit, retention; PG RLS defence in depth | list test, PG RLS tests | calibration aggregate is platform-only (no tenant version yet) |
| Disclosure: cache / idempotency keys | cross-tenant key collision returns another tenant's result | queue + side-effect keys namespaced by tenant | key namespacing tests + mutation | — |
| Disclosure: secrets in payloads/logs | prompts containing keys/cards/JWT/emails | value-pattern + key-name redaction, Luhn cards, capture mode `metadata` (`utils.py`) | leakage test | free-text secrets of unknown formats are not detected |
| Disclosure: ground truth | GT endpoint | platform-only permission + explicit flag, audited | permission test | — |
| DoS | huge/deep bodies, OTLP floods | body limits (1 MB API, 5 MB OTLP), deep JSON → 4xx, queue backpressure per tenant | malicious input test | no per-tenant request rate limit yet (v1.5 OTLP rate limiting) |
| Elevation: role escalation | grant/issue beyond own rights | subset rule, platform-only roles, home-tenant service accounts | escalation test + mutation | — |
| Elevation: dangerous operations | live re-execution / fault injection | `replay:reexecute` only tenant/platform admin; fault injection disabled in production | permission tests | re-execution can still call real tools in a misconfigured deployment (side effects are idempotency-protected, dry-run in counterfactual) |
| Injection | SQL in filters, XSS in stored text, path traversal | SQLAlchemy parameters, JSON-only API, SPA path resolution check, id patterns | malicious input test | UI rendering relies on React escaping (not separately pentested) |
| Prompt injection via traces | trace text instructing the platform | trace content is data; no tool/permission change from content; LLM judge/attribution outputs are advisory and read-only | design | an LLM judge can be manipulated into a wrong score (scores are provisional) |
| SSRF | user-supplied URLs | none accepted; OIDC JWKS URL from config only; provider base URLs from config | design | — |

Scans (`experiments/v1.4/scans/`): pip-audit 0 known vulnerabilities (venv); bandit 0 high/medium, 42 low reviewed
(seeded `random` for simulations, subprocess for git/import audit, B105 false positives); secret scan of 245 tracked
files + full git history: 0 findings, configured DeepSeek key absent. Container image scan: **NOT RUN** (no scanner
installed; downloading one was not done). Known historical item: the test value `docker-e2e-token` appears in v1.1
reports; it is a test token, refused by the production configuration check.
