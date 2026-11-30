"""Roles and permissions (default deny). The matrix is documented in docs/v1.4/permission_matrix.md and asserted
by tests/security/test_v14_rbac.py — change both together."""

from __future__ import annotations

from dataclasses import dataclass, field

PERMISSIONS = {
    "trace:read", "trace:run", "ingest:otlp", "eval:run", "eval:annotate", "attribution:run",
    "replay:sandbox",  # event replay and recorded (no live calls) replay
    "replay:reexecute",  # real re-execution / counterfactual (live model + tool calls): privileged, audited
    "benchmark:run", "benchmark:read", "queue:read", "queue:manage", "annotation:label", "annotation:manage",
    "token:manage", "member:manage", "audit:read", "retention:manage", "groundtruth:read", "tenant:manage",
    "dataset:read", "leakage_audit:read", "metrics:read",
}
ROLES: dict[str, set[str]] = {
    "viewer": {"trace:read", "benchmark:read", "queue:read", "dataset:read"},
    "evaluator": {"trace:read", "benchmark:read", "queue:read", "dataset:read", "eval:run", "eval:annotate",
                  "attribution:run", "annotation:label", "replay:sandbox"},
    "operator": {"trace:read", "benchmark:read", "queue:read", "dataset:read", "trace:run", "eval:run",
                 "attribution:run", "replay:sandbox", "benchmark:run", "queue:manage", "ingest:otlp"},
    "tenant_admin": {"trace:read", "benchmark:read", "queue:read", "dataset:read", "trace:run", "eval:run",
                     "eval:annotate", "attribution:run", "replay:sandbox", "replay:reexecute", "benchmark:run",
                     "queue:manage", "ingest:otlp", "annotation:label", "annotation:manage", "token:manage",
                     "member:manage", "audit:read", "retention:manage", "leakage_audit:read"},
    "service_account": {"ingest:otlp", "trace:run", "trace:read", "queue:read"},
}
ROLES["platform_admin"] = set(PERMISSIONS)
# D-078: a platform-level, read-only role for metric scrapers (Prometheus) -- before it, scraping /metrics needed a
# full platform_admin token stored in the monitoring system. Bound to tenant "*" only, granted only by a platform admin.
ROLES["metrics_reader"] = {"metrics:read"}
PLATFORM_ROLES = {"platform_admin", "metrics_reader"}
TENANT_ROLES = set(ROLES) - PLATFORM_ROLES
# a role may only grant roles whose permissions are a subset of its own (no escalation)
assert all(p <= PERMISSIONS for p in ROLES.values())


class Denied(Exception):
    def __init__(self, permission: str, reason: str = "forbidden"):
        super().__init__(f"{reason}: {permission}")
        self.permission, self.reason = permission, reason


@dataclass
class Principal:
    id: str
    kind: str  # user | service_account | legacy_static | dev_anonymous
    tenant_id: str  # active tenant of this request ("*" only for platform admins acting globally)
    roles: set[str] = field(default_factory=set)
    scopes: set[str] | None = None  # token scopes (None = unrestricted within roles)
    token_id: str | None = None

    @property
    def permissions(self) -> set[str]:
        perms = set().union(*(ROLES.get(r, set()) for r in self.roles)) if self.roles else set()
        return perms & self.scopes if self.scopes is not None else perms

    @property
    def is_platform_admin(self) -> bool:
        return "platform_admin" in self.roles and (self.scopes is None or "tenant:manage" in self.scopes)

    def can(self, perm: str) -> bool:
        if perm not in PERMISSIONS:
            raise ValueError(f"unknown permission {perm}")  # programming error, never a silent allow
        return perm in self.permissions

    def require(self, perm: str) -> None:
        if not self.can(perm):
            raise Denied(perm)

    def owns(self, tenant_id: str | None) -> bool:
        return self.is_platform_admin or (tenant_id is not None and tenant_id == self.tenant_id)


def can_grant(granter: Principal, role: str, tenant_id: str) -> bool:
    if role not in ROLES:
        return False
    if role in PLATFORM_ROLES and tenant_id != "*":
        return False  # D-078: platform roles exist only globally
    if role == "platform_admin" or tenant_id == "*":
        return granter.is_platform_admin
    if not granter.owns(tenant_id) or not granter.can("member:manage"):
        return False
    return ROLES[role] <= granter.permissions
