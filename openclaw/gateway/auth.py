"""
Gateway Auth: Authentication for WebSocket and HTTP connections
================================================================

HOW AUTH WORKS (from reference-repo/src/gateway/auth.ts):

1. Gateway reads auth config: mode is either "token" or "password"
2. On each WebSocket connect, the client sends auth credentials in ConnectParams
3. Server validates using timing-safe comparison (prevents timing attacks)
4. Local requests (127.0.0.1 → localhost) MAY bypass auth if config allows

AUTH MODES:
    - "password" → client sends password in connect params
    - "token"    → client sends token in connect params
    - If neither is configured and `allow_unauthenticated` is True → allow all

SECURITY:
    - We use hmac.compare_digest() for timing-safe string comparison
    - This prevents attackers from guessing passwords character-by-character
      by measuring response time differences
"""

from __future__ import annotations

import hmac
import os
from dataclasses import dataclass, field
from typing import Literal

from openclaw.infra import get_logger

log = get_logger("auth")


# =============================================================================
# TYPES
# =============================================================================

@dataclass
class ResolvedGatewayAuth:
    """Resolved auth configuration at runtime.

    Reference: ResolvedGatewayAuth in auth.ts
    """
    mode: Literal["token", "password"] = "password"
    token: str | None = None
    password: str | None = None
    allow_unauthenticated: bool = False


@dataclass
class GatewayAuthResult:
    """Result of an auth check.

    Reference: GatewayAuthResult in auth.ts
    """
    ok: bool
    method: Literal["token", "password", "local", "unauthenticated"] | None = None
    user: str | None = None
    reason: str | None = None


# =============================================================================
# AUTH RESOLUTION — Read config + env vars to determine auth settings
# =============================================================================

def resolve_gateway_auth(
    *,
    password: str | None = None,
    token: str | None = None,
    allow_unauthenticated: bool = False,
) -> ResolvedGatewayAuth:
    """Resolve gateway auth from config and environment variables.

    Priority: config value > env var > default

    Reference: resolveGatewayAuth() in auth.ts
    """
    # Check env vars as fallback (same env var names as the reference)
    resolved_token = (
        token
        or os.environ.get("OPENCLAW_GATEWAY_TOKEN")
        or None
    )
    resolved_password = (
        password
        or os.environ.get("OPENCLAW_GATEWAY_PASSWORD")
        or None
    )

    # Determine mode: if password is set, use password mode; otherwise token mode
    mode: Literal["token", "password"] = "password" if resolved_password else "token"

    return ResolvedGatewayAuth(
        mode=mode,
        token=resolved_token,
        password=resolved_password,
        allow_unauthenticated=allow_unauthenticated,
    )


# =============================================================================
# AUTH VALIDATION
# =============================================================================

def _safe_equal(a: str, b: str) -> bool:
    """Timing-safe string comparison.

    Reference: safeEqual() in auth.ts — uses crypto.timingSafeEqual()
    Python's hmac.compare_digest does the same thing.
    """
    return hmac.compare_digest(a.encode(), b.encode())


def is_local_request(
    client_host: str | None = None,
) -> bool:
    """Check if a request is from localhost (loopback).

    Reference: isLocalDirectRequest() in auth.ts
    """
    if not client_host:
        return False
    local_addresses = {"127.0.0.1", "::1", "localhost", "0.0.0.0"}
    return client_host in local_addresses


def authorize_gateway_connect(
    *,
    auth: ResolvedGatewayAuth,
    connect_token: str | None = None,
    connect_password: str | None = None,
    client_host: str | None = None,
) -> GatewayAuthResult:
    """Authorize a WebSocket connect handshake.

    Reference: authorizeGatewayConnect() in auth.ts

    Flow:
    1. If allow_unauthenticated → always allow
    2. If local request AND no auth configured → allow (dev convenience)
    3. If password mode → check password
    4. If token mode → check token
    5. Otherwise → reject
    """
    # Allow unauthenticated if configured (default for dev)
    if auth.allow_unauthenticated:
        log.debug("auth_unauthenticated_allowed")
        return GatewayAuthResult(ok=True, method="unauthenticated")

    # Password auth mode
    if auth.mode == "password":
        if not auth.password:
            return GatewayAuthResult(ok=False, reason="password_missing_config")
        if not connect_password:
            return GatewayAuthResult(ok=False, reason="password_missing")
        if not _safe_equal(connect_password, auth.password):
            return GatewayAuthResult(ok=False, reason="password_mismatch")
        return GatewayAuthResult(ok=True, method="password")

    # Token auth mode
    if auth.mode == "token":
        if not auth.token:
            # No token configured — check if it's a local request
            if is_local_request(client_host):
                return GatewayAuthResult(ok=True, method="local")
            return GatewayAuthResult(ok=False, reason="token_missing_config")
        if not connect_token:
            return GatewayAuthResult(ok=False, reason="token_missing")
        if not _safe_equal(connect_token, auth.token):
            return GatewayAuthResult(ok=False, reason="token_mismatch")
        return GatewayAuthResult(ok=True, method="token")

    return GatewayAuthResult(ok=False, reason="unauthorized")


def authorize_http_request(
    *,
    auth: ResolvedGatewayAuth,
    bearer_token: str | None = None,
    client_host: str | None = None,
) -> GatewayAuthResult:
    """Authorize an HTTP request (for REST endpoints).

    Similar to WS auth but uses Bearer token from Authorization header.
    """
    if auth.allow_unauthenticated:
        return GatewayAuthResult(ok=True, method="unauthenticated")

    if is_local_request(client_host):
        return GatewayAuthResult(ok=True, method="local")

    if bearer_token:
        return authorize_gateway_connect(
            auth=auth,
            connect_token=bearer_token,
            connect_password=bearer_token,
            client_host=client_host,
        )

    return GatewayAuthResult(ok=False, reason="unauthorized")
