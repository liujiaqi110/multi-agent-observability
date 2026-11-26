"""v1.4 identity & governance endpoints. Every check runs server-side on each request; tenants are derived from
the authenticated principal; cross-tenant objects answer 404 (no existence oracle)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from ..security.audit import AuditLog
from ..security.identity import IdentityError, IdentityStore
from ..security.rbac import PERMISSIONS, ROLES, Principal, can_grant

ID_PATTERN = r"^[a-z0-9][a-z0-9-]{1,62}$"


class TenantIn(BaseModel):
    id: str = Field(pattern=ID_PATTERN)
    name: str | None = Field(default=None, max_length=128)


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    environment: Literal["dev", "staging", "prod", "default"] = "default"


class PrincipalIn(BaseModel):
    kind: Literal["user", "service_account"]
    display_name: str = Field(min_length=1, max_length=128)
    issuer: str | None = Field(default=None, max_length=256)
    subject: str | None = Field(default=None, max_length=256)


class MemberIn(BaseModel):
    principal_id: str = Field(min_length=1, max_length=64)
    role: str


class TokenIn(BaseModel):
    principal_id: str = Field(min_length=1, max_length=64)
    scopes: list[str] | None = None
    ttl_days: float | None = Field(default=90, gt=0, le=366)


def install_security_routes(app: FastAPI, ctx, identity: IdentityStore, auditlog: AuditLog, need, scope_of) -> None:
    def in_tenant(p: Principal, tenant_id: str) -> None:
        if not p.owns(tenant_id) or identity.tenant(tenant_id) is None:
            raise HTTPException(404, "tenant not found")

    def member_of(principal_id: str, tenant_id: str) -> bool:
        return tenant_id in identity.roles(principal_id)

    @app.post("/api/admin/tenants")
    def create_tenant(request: Request, body: TenantIn) -> dict[str, Any]:
        need(request, "tenant:manage")
        try:
            return identity.create_tenant(body.id, body.name)
        except IdentityError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/admin/tenants/{tenant_id}/status")
    def tenant_status(request: Request, tenant_id: str, status: Literal["active", "disabled"]) -> dict[str, Any]:
        need(request, "tenant:manage")
        if identity.tenant(tenant_id) is None:
            raise HTTPException(404, "tenant not found")
        identity.set_tenant_status(tenant_id, status)
        return {"id": tenant_id, "status": status}

    @app.post("/api/tenants/{tenant_id}/projects")
    def create_project(request: Request, tenant_id: str, body: ProjectIn) -> dict[str, Any]:
        p = need(request, "member:manage")
        in_tenant(p, tenant_id)
        return identity.create_project(tenant_id, body.name, body.environment)

    @app.post("/api/tenants/{tenant_id}/principals")
    def create_principal(request: Request, tenant_id: str, body: PrincipalIn) -> dict[str, Any]:
        p = need(request, "member:manage")
        in_tenant(p, tenant_id)
        if body.kind == "user" and not (body.issuer and body.subject):
            raise HTTPException(422, "users need the OIDC issuer and subject")
        if body.kind == "user" and identity.principal_by_oidc(body.issuer, body.subject):
            raise HTTPException(409, "a principal with this issuer/subject already exists")
        return identity.create_principal(body.kind, body.display_name,
                                         home_tenant_id=tenant_id if body.kind == "service_account" else None,
                                         issuer=body.issuer, subject=body.subject)

    @app.post("/api/tenants/{tenant_id}/members")
    def add_member(request: Request, tenant_id: str, body: MemberIn) -> dict[str, Any]:
        p = need(request, "member:manage")
        in_tenant(p, tenant_id)
        target = identity.principal(body.principal_id)
        if not target:
            raise HTTPException(404, "principal not found")
        if target["kind"] == "service_account" and target["home_tenant_id"] != tenant_id:
            raise HTTPException(404, "principal not found")  # service accounts never leave their tenant
        if body.role not in ROLES or not can_grant(p, body.role, tenant_id):
            raise HTTPException(403, f"you cannot grant role {body.role}")
        identity.bind(body.principal_id, tenant_id, body.role, created_by=p.id)
        return {"principal_id": body.principal_id, "tenant_id": tenant_id, "role": body.role}

    @app.delete("/api/tenants/{tenant_id}/members")
    def remove_member(request: Request, tenant_id: str, principal_id: str, role: str) -> dict[str, Any]:
        p = need(request, "member:manage")
        in_tenant(p, tenant_id)
        if not can_grant(p, role, tenant_id):
            raise HTTPException(403, f"you cannot revoke role {role}")
        identity.unbind(principal_id, tenant_id, role)
        return {"removed": True}

    @app.post("/api/tenants/{tenant_id}/tokens")
    def issue_token(request: Request, tenant_id: str, body: TokenIn) -> dict[str, Any]:
        p = need(request, "token:manage")
        in_tenant(p, tenant_id)
        target = identity.principal(body.principal_id)
        if not target or not member_of(body.principal_id, tenant_id):
            raise HTTPException(404, "principal not found in tenant")
        target_perms = set().union(*(ROLES[r] for r in identity.roles(body.principal_id).get(tenant_id, set())))
        if not target_perms <= p.permissions:
            raise HTTPException(403, "cannot issue a token for a principal with more permissions than yours")
        if body.scopes is not None:
            bad = set(body.scopes) - PERMISSIONS
            if bad:
                raise HTTPException(422, f"unknown scopes {sorted(bad)}")
            if not set(body.scopes) <= p.permissions:
                raise HTTPException(403, "scopes exceed your own permissions")
        raw, meta = identity.issue_token(body.principal_id, tenant_id, scopes=body.scopes,
                                         ttl_s=body.ttl_days * 86400 if body.ttl_days else None, created_by=p.id)
        return {"token": raw, "token_meta": meta, "note": "shown once; store it in a secret manager"}

    @app.get("/api/tenants/{tenant_id}/tokens")
    def list_tokens(request: Request, tenant_id: str) -> list[dict[str, Any]]:
        p = need(request, "token:manage")
        in_tenant(p, tenant_id)
        request.state.audit_read = {"credential_listing": tenant_id}  # R3-012 (key avoids the redaction rule)
        return identity.list_tokens(tenant_id)

    def _own_token(request: Request, token_id: str) -> tuple[Principal, dict[str, Any]]:
        p: Principal = request.state.principal
        t = identity.token(token_id)
        if not t:
            raise HTTPException(404, "token not found")
        self_owned = p.token_id == token_id
        if not self_owned and not (p.can("token:manage") and p.owns(t["tenant_id"])):
            raise HTTPException(404, "token not found")
        return p, t

    @app.post("/api/tokens/{token_id}/revoke")
    def revoke_token(request: Request, token_id: str) -> dict[str, Any]:
        _own_token(request, token_id)
        identity.revoke(token_id)
        return {"id": token_id, "revoked": True}

    @app.post("/api/tokens/{token_id}/rotate")
    def rotate_token(request: Request, token_id: str) -> dict[str, Any]:
        p, t = _own_token(request, token_id)
        if p.token_id != token_id:
            # R3-001: rotating someone else's token returns a NEW secret -> same rule as issuing one: the target's
            # permissions in that tenant and the token scopes must be within the caller's permissions
            target = set().union(*(ROLES[r] for r in identity.roles(t["principal_id"]).get(t["tenant_id"], set())))
            if t["scopes"] is not None:
                target &= set(t["scopes"])
            if t["tenant_id"] == "*" or not target <= p.permissions:
                raise HTTPException(403, "cannot rotate a token with more permissions than yours")
        try:
            raw, meta = identity.rotate(token_id, created_by=p.id)
        except IdentityError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"token": raw, "token_meta": meta, "revoked": token_id}

    @app.get("/api/audit-log")
    def audit_log(request: Request, action: str | None = None, limit: int = 100, before_id: int | None = None
                  ) -> dict[str, Any]:
        p = need(request, "audit:read")
        rows = auditlog.query(scope_of(p), action=action, limit=limit, before_id=before_id)
        return {"items": rows, "next_before_id": rows[-1]["id"] if rows else None}
