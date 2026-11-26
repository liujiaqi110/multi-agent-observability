"""OIDC bearer-token validation (resource-server side) with PyJWT + JWKS.

Configured issuers are an allowlist (``MAO_OIDC_ISSUER``, ``MAO_OIDC_AUDIENCE``, ``MAO_OIDC_JWKS_URL``); the JWKS URL
comes from configuration only, never from the token (no SSRF via ``jku``/``x5u`` headers). Validates signature
(RS256/ES256 only, ``alg=none`` and HMAC algorithms refused), ``iss``, ``aud``, ``exp``, ``nbf``, ``iat`` with small
leeway. The tenant is NOT taken from the token: the user is looked up by (iss, sub) and its tenant comes from its
role bindings; a request may select one of its bound tenants with ``X-MAO-Tenant``.

Browser login (authorization-code flow, session cookie, CSRF, nonce) is not implemented in v1.4: the UI uses API
tokens. A local test IdP (tests) is NOT a real enterprise SSO integration.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import jwt

ALLOWED_ALGS = ["RS256", "ES256"]


class OIDCError(Exception):
    pass


@dataclass
class OIDCConfig:
    issuer: str
    audience: str
    jwks_url: str
    leeway_s: int = 30
    jwks_ttl_s: int = 300
    http_timeout_s: float = 3.0


class OIDCVerifier:
    def __init__(self, cfg: OIDCConfig, fetch=None):
        self.cfg = cfg
        self._client = jwt.PyJWKClient(cfg.jwks_url, cache_keys=True, lifespan=cfg.jwks_ttl_s,
                                       timeout=cfg.http_timeout_s) if fetch is None else None
        self._fetch = fetch  # tests: callable(kid) -> key

    def verify(self, token: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise OIDCError(f"malformed token: {exc}") from exc
        if header.get("alg") not in ALLOWED_ALGS:
            raise OIDCError(f"algorithm {header.get('alg')} not allowed")
        try:
            key = self._fetch(header.get("kid")) if self._fetch else self._client.get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, key, algorithms=ALLOWED_ALGS, audience=self.cfg.audience,
                                issuer=self.cfg.issuer, leeway=self.cfg.leeway_s,
                                options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        except jwt.PyJWTError as exc:
            raise OIDCError(str(exc)) from exc
        if claims.get("iat", 0) > time.time() + self.cfg.leeway_s:
            raise OIDCError("token issued in the future")
        return claims


def looks_like_jwt(raw: str) -> bool:
    return raw.count(".") == 2 and not raw.startswith("mao_")
