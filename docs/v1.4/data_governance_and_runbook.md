# v1.4 data governance policy and administrator runbook

## Data governance (as implemented)
* **Collection**: span/message/checkpoint payloads are stored *after* redaction (key names: password/secret/token/
  authorization/email/phone/passport/credit card; values: bearer tokens, `mao_` tokens, `sk-` keys, JWTs, AWS keys,
  private-key headers, Luhn-valid card numbers, e-mail addresses). `MAO_CAPTURE_PAYLOADS=metadata` stores only
  type/length/SHA-256 (disables replay and attribution evidence). Payloads > 20 000 chars are truncated.
* **Hidden reasoning** is never collected (only observable inputs/outputs, tool calls, events).
* **Retention**: `MAO_RETENTION_DAYS` (payloads blanked or traces deleted); `POST /api/admin/retention` is
  tenant-scoped (`retention:manage`). Backups are not covered by retention deletion — a deleted trace remains in
  backups until those expire (backup policy: v1.6).
* **Tenant deletion**: disable (`POST /api/admin/tenants/{id}/status?status=disabled` → all its tokens stop working);
  data deletion = retention with `older_than_days=0, mode=delete` as that tenant's admin. Hard delete of the tenant row
  is not offered (audit history keeps references).
* **Encryption**: TLS must be terminated by a reverse proxy (compose binds 127.0.0.1); at-rest encryption is the
  responsibility of the volume/database host (not configured by this project). No compliance certification is
  claimed (no SOC 2 / ISO 27001 / GDPR certification).

## Administrator runbook
1. **Bootstrap** (once): `docker compose -f docker-compose.prod.yml -p mao-prod run --rm migrate python -m
   agent_observability admin bootstrap --name <admin> --ttl-days 30` → prints the first platform-admin token once.
2. **Tenant**: `POST /api/admin/tenants {"id": "acme"}`; **service account**: `POST /api/tenants/acme/principals
   {"kind": "service_account", "display_name": "ingest"}` → `POST /api/tenants/acme/members {"principal_id", "role":
   "service_account"}` → `POST /api/tenants/acme/tokens {"principal_id", "scopes": ["ingest:otlp"], "ttl_days": 90}`.
3. **Users (OIDC)**: set `MAO_AUTH_MODE=oidc`, `MAO_OIDC_ISSUER`, `MAO_OIDC_AUDIENCE`, `MAO_OIDC_JWKS_URL`; create the
   principal with its `issuer`/`subject`, then bind roles. The tenant always comes from bindings.
4. **Rotation**: `POST /api/tokens/{id}/rotate` (old token revoked immediately); **leak response**: `POST
   /api/tokens/{id}/revoke` or CLI `admin revoke-token --token-id …`, then review `GET /api/audit-log`.
5. **Audit review**: `GET /api/audit-log?action=…` (tenant-scoped; platform admin sees all). Denials are logged with
   reason; secrets are redacted.
6. **Database roles**: migrations as owner (`MAO_PG_PASSWORD`), API/workers as `mao_app` (`MAO_APP_DB_PASSWORD`,
   non-superuser, RLS applies, audit table INSERT/SELECT only). Never point the app at the owner role in production.
