"""Tenants, principals, role bindings and API tokens.

Token format ``mao_<id>_<secret>``: ``id`` (16 hex) is public and stored; ``secret`` (256 bit, url-safe) is shown
once at creation and only its SHA-256 is stored (high-entropy secret, so a fast hash is adequate). Tokens carry
an owning tenant, optional permission scopes, an expiry, revocation and last-use time; rotation issues a new token
and revokes the old one.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

from sqlalchemy import and_, insert, select, update
from sqlalchemy.exc import IntegrityError

from ..storage import schema as s
from ..storage.store import Store
from ..utils import utc_now_iso
from .rbac import PERMISSIONS, PLATFORM_ROLES, ROLES, Principal

TOKEN_PREFIX = "mao_"


class IdentityError(Exception):
    code = "identity_error"


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def parse_token(raw: str) -> tuple[str, str] | None:
    if not raw.startswith(TOKEN_PREFIX):
        return None
    parts = raw[len(TOKEN_PREFIX):].split("_", 1)
    if len(parts) != 2 or len(parts[0]) != 16 or not parts[1]:
        return None
    return parts[0], parts[1]


class IdentityStore:
    def __init__(self, store: Store):
        self.engine = store.engine

    # ---------------------------------------------------------------- tenants
    def create_tenant(self, tenant_id: str, name: str | None = None) -> dict[str, Any]:
        row = {"id": tenant_id, "name": name or tenant_id, "status": "active", "created_at": utc_now_iso()}
        try:
            with self.engine.begin() as c:
                c.execute(insert(s.tenants).values(**row))
        except IntegrityError as exc:
            raise IdentityError(f"tenant {tenant_id} exists") from exc
        return row

    def tenant(self, tenant_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.tenants).where(s.tenants.c.id == tenant_id)).first()
            return dict(r._mapping) if r else None

    def set_tenant_status(self, tenant_id: str, status: str) -> None:
        with self.engine.begin() as c:
            c.execute(update(s.tenants).where(s.tenants.c.id == tenant_id).values(status=status))

    def create_project(self, tenant_id: str, name: str, environment: str = "default") -> dict[str, Any]:
        row = {"id": f"prj-{secrets.token_hex(6)}", "tenant_id": tenant_id, "name": name, "environment": environment,
               "created_at": utc_now_iso()}
        with self.engine.begin() as c:
            c.execute(insert(s.projects).values(**row))
        return row

    def project(self, project_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.projects).where(s.projects.c.id == project_id)).first()
            return dict(r._mapping) if r else None

    # ------------------------------------------------------------- principals
    def create_principal(self, kind: str, display_name: str, *, home_tenant_id: str | None = None,
                         issuer: str | None = None, subject: str | None = None) -> dict[str, Any]:
        if kind not in ("user", "service_account"):
            raise IdentityError("kind must be user|service_account")
        row = {"id": f"{'usr' if kind == 'user' else 'sa'}-{secrets.token_hex(8)}", "kind": kind,
               "home_tenant_id": home_tenant_id, "display_name": display_name, "issuer": issuer, "subject": subject,
               "disabled": False, "created_at": utc_now_iso()}
        with self.engine.begin() as c:
            c.execute(insert(s.principals).values(**row))
        return row

    def principal(self, principal_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.principals).where(s.principals.c.id == principal_id)).first()
            return dict(r._mapping) if r else None

    def principal_by_oidc(self, issuer: str, subject: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.principals).where(and_(s.principals.c.issuer == issuer,
                                                          s.principals.c.subject == subject))).first()
            return dict(r._mapping) if r else None

    def disable_principal(self, principal_id: str) -> None:
        with self.engine.begin() as c:
            c.execute(update(s.principals).where(s.principals.c.id == principal_id).values(disabled=True))

    def bind(self, principal_id: str, tenant_id: str, role: str, created_by: str | None) -> None:
        if role not in ROLES:
            raise IdentityError(f"unknown role {role}")
        if (role in PLATFORM_ROLES) != (tenant_id == "*"):  # D-078: metrics_reader is platform-level too
            raise IdentityError("platform roles (platform_admin, metrics_reader) are bound to tenant '*' and only they")
        try:
            with self.engine.begin() as c:
                c.execute(insert(s.role_bindings).values(principal_id=principal_id, tenant_id=tenant_id, role=role,
                                                         created_by=created_by, created_at=utc_now_iso()))
        except IntegrityError:
            pass  # idempotent

    def unbind(self, principal_id: str, tenant_id: str, role: str) -> None:
        with self.engine.begin() as c:
            c.execute(s.role_bindings.delete().where(and_(s.role_bindings.c.principal_id == principal_id,
                                                          s.role_bindings.c.tenant_id == tenant_id,
                                                          s.role_bindings.c.role == role)))

    def roles(self, principal_id: str) -> dict[str, set[str]]:
        with self.engine.connect() as c:
            out: dict[str, set[str]] = {}
            for r in c.execute(select(s.role_bindings).where(s.role_bindings.c.principal_id == principal_id)):
                out.setdefault(r.tenant_id, set()).add(r.role)
            return out

    # ----------------------------------------------------------------- tokens
    def issue_token(self, principal_id: str, tenant_id: str, *, scopes: list[str] | None = None,
                    ttl_s: float | None = 90 * 86400, created_by: str | None = None,
                    rotated_from: str | None = None) -> tuple[str, dict[str, Any]]:
        bad = set(scopes or []) - PERMISSIONS
        if bad:
            raise IdentityError(f"unknown scopes {sorted(bad)}")
        tid, secret = secrets.token_hex(8), secrets.token_urlsafe(32)
        row = {"id": tid, "principal_id": principal_id, "tenant_id": tenant_id, "secret_hash": _hash(secret),
               "scopes": sorted(scopes) if scopes is not None else None,
               "expires_ns": time.time_ns() + int(ttl_s * 1e9) if ttl_s else None, "revoked_at": None,
               "last_used_at": None, "rotated_from": rotated_from, "created_by": created_by,
               "created_at": utc_now_iso()}
        with self.engine.begin() as c:
            c.execute(insert(s.api_tokens).values(**row))
        return f"{TOKEN_PREFIX}{tid}_{secret}", self.public(row)

    @staticmethod
    def public(row: dict[str, Any]) -> dict[str, Any]:
        """Token metadata without the hash (and the secret is never stored)."""
        return {k: v for k, v in row.items() if k != "secret_hash"} | {"display": f"{TOKEN_PREFIX}{row['id']}_…"}

    def token(self, token_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.api_tokens).where(s.api_tokens.c.id == token_id)).first()
            return dict(r._mapping) if r else None

    def list_tokens(self, tenant_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            return [self.public(dict(r._mapping)) for r in
                    c.execute(select(s.api_tokens).where(s.api_tokens.c.tenant_id == tenant_id))]

    def revoke(self, token_id: str) -> None:
        with self.engine.begin() as c:
            c.execute(update(s.api_tokens).where(and_(s.api_tokens.c.id == token_id,
                                                      s.api_tokens.c.revoked_at.is_(None)))
                      .values(revoked_at=utc_now_iso()))

    def rotate(self, token_id: str, created_by: str | None) -> tuple[str, dict[str, Any]]:
        old = self.token(token_id)
        if not old or old["revoked_at"]:
            raise IdentityError("token not found or revoked")
        ttl = (old["expires_ns"] - time.time_ns()) / 1e9 if old["expires_ns"] else None
        new = self.issue_token(old["principal_id"], old["tenant_id"], scopes=old["scopes"],
                               ttl_s=max(ttl, 3600) if ttl else None, created_by=created_by, rotated_from=token_id)
        self.revoke(token_id)
        return new

    @staticmethod
    def _tx_lookup(tid: str):
        """D-044: one joined query (token + principal + tenant) + the principal's bindings; no cache, so a revocation
        takes effect on the very next request."""
        t_ = s.api_tokens
        q = (select(t_, s.principals.c.disabled, s.principals.c.kind, s.tenants.c.status.label("tenant_status"))
             .join(s.principals, s.principals.c.id == t_.c.principal_id)
             .outerjoin(s.tenants, s.tenants.c.id == t_.c.tenant_id).where(t_.c.id == tid))
        row = yield ("first", q)
        if row is None:
            return None, []
        binds = yield ("rows", select(s.role_bindings.c.tenant_id, s.role_bindings.c.role).where(
            s.role_bindings.c.principal_id == row["principal_id"]))
        return row, binds

    @staticmethod
    def _decide(row: dict[str, Any] | None, binds, secret: str, tid: str) -> Principal | None:
        if row is None or not hmac.compare_digest(row["secret_hash"], _hash(secret)):
            return None
        if row["revoked_at"] or (row["expires_ns"] and row["expires_ns"] <= time.time_ns()):
            return None
        if row["disabled"]:
            return None
        if row["tenant_id"] != "*" and row["tenant_status"] != "active":
            return None
        # R3-001/002: a token carries ONLY the roles bound in its own tenant. Global ("*") bindings apply only to tokens
        # issued for tenant "*" (which only a platform admin can issue); otherwise a tenant admin could mint or rotate a
        # tenant-scoped token of a platform admin and obtain platform rights.
        roles = {b[1] for b in binds if b[0] == row["tenant_id"]}
        if not roles:
            return None
        return Principal(row["principal_id"], row["kind"], row["tenant_id"], roles,
                         set(row["scopes"]) if row["scopes"] is not None else None, tid)

    @staticmethod
    def _touch_stmt(row: dict[str, Any]):
        """last_used_at, throttled to one write per minute per token (None = nothing to write)."""
        last = row.get("last_used_at")
        now = utc_now_iso()
        if last and last[:16] == now[:16]:
            return None
        return update(s.api_tokens).where(s.api_tokens.c.id == row["id"]).values(last_used_at=now)

    def authenticate_token(self, raw: str) -> Principal | None:
        from ..storage.dual import run_sync

        parsed = parse_token(raw)
        if not parsed:
            return None
        tid, secret = parsed
        row, binds = run_sync(self.engine, self._tx_lookup(tid), write=False)
        p = self._decide(row, binds, secret, tid)
        if p is not None:
            self._touch(row)
        return p

    async def aauthenticate_token(self, db, raw: str) -> Principal | None:
        """ADR-003: the same authentication on the asynchronous driver."""
        from ..storage.dual import run_async

        parsed = parse_token(raw)
        if not parsed:
            return None
        tid, secret = parsed
        row, binds = await run_async(db, self._tx_lookup(tid), write=False)
        p = self._decide(row, binds, secret, tid)
        if p is not None and (st := self._touch_stmt(row)) is not None:
            async with db.begin() as c:
                await c.execute(st)
        return p

    def _touch(self, row: dict[str, Any]) -> None:
        st = self._touch_stmt(row)
        if st is not None:
            with self.engine.begin() as c:
                c.execute(st)
