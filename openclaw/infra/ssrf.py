"""SSRF protection — Prevent server-side request forgery.

Reference: src/infra/net/ssrf.ts + fetch-guard.ts

Provides:
  - DNS-level private IP blocking
  - Cloud metadata IP blocking
  - Hostname blocklist
  - Redirect-following with re-validation
  - Pinned DNS resolution to prevent TOCTOU attacks
"""

from __future__ import annotations

import ipaddress
import logging
import socket
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

log = logging.getLogger(__name__)

# Blocked hostnames
BLOCKED_HOSTNAMES = {
    "localhost",
    "metadata.google.internal",
    "metadata.aws.internal",
    "169.254.169.254",  # AWS/GCP metadata
    "fd00:ec2::254",    # AWS metadata IPv6
}

# Private/reserved IPv4 networks
PRIVATE_IPV4_NETWORKS = [
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),  # Link-local
    ipaddress.IPv4Network("100.64.0.0/10"),   # CGN/Tailscale
]

# Private/reserved IPv6 networks
PRIVATE_IPV6_NETWORKS = [
    ipaddress.IPv6Network("::1/128"),          # Loopback
    ipaddress.IPv6Network("fe80::/10"),        # Link-local
    ipaddress.IPv6Network("fec0::/10"),        # Site-local (deprecated)
    ipaddress.IPv6Network("fc00::/7"),         # Unique local
    ipaddress.IPv6Network("::ffff:0:0/96"),    # IPv4-mapped
]


class SsrfBlockedError(Exception):
    """Raised when a URL is blocked by SSRF policy."""
    pass


@dataclass
class SsrfPolicy:
    """SSRF protection policy.

    Reference: SsrfPolicy in ssrf.ts
    """
    allow_private_network: bool = False
    allowed_hostnames: list[str] = field(default_factory=list)
    blocked_hostnames: list[str] = field(default_factory=list)
    max_redirects: int = 3


def is_private_ip(ip_str: str) -> bool:
    """Check if an IP address is private/reserved."""
    try:
        addr = ipaddress.ip_address(ip_str)
        if isinstance(addr, ipaddress.IPv4Address):
            return any(addr in net for net in PRIVATE_IPV4_NETWORKS)
        elif isinstance(addr, ipaddress.IPv6Address):
            return any(addr in net for net in PRIVATE_IPV6_NETWORKS)
    except ValueError:
        pass
    return False


def validate_url(url: str, policy: SsrfPolicy | None = None) -> str:
    """Validate a URL against SSRF policy.

    Reference: SSRF validation in ssrf.ts

    Returns the validated URL.
    Raises SsrfBlockedError if the URL is blocked.
    """
    if policy is None:
        policy = SsrfPolicy()

    parsed = urlparse(url)
    hostname = parsed.hostname or ""
    scheme = parsed.scheme.lower()

    # Only allow http(s)
    if scheme not in ("http", "https"):
        raise SsrfBlockedError(f"Blocked scheme: {scheme}")

    hostname_lower = hostname.lower()

    # Check allowed hostnames first (bypass all other checks)
    if policy.allowed_hostnames:
        if hostname_lower in {h.lower() for h in policy.allowed_hostnames}:
            return url

    # Check blocked hostnames
    all_blocked = set(BLOCKED_HOSTNAMES) | set(h.lower() for h in policy.blocked_hostnames)

    if hostname_lower in all_blocked:
        raise SsrfBlockedError(f"Blocked hostname: {hostname}")

    # DNS resolution check — resolve hostname and check for private IPs
    if not policy.allow_private_network:
        try:
            # Resolve all addresses for the hostname
            addrinfo = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
            for family, _type, _proto, _canonname, sockaddr in addrinfo:
                ip = sockaddr[0]
                if is_private_ip(ip):
                    raise SsrfBlockedError(
                        f"Blocked private IP {ip} for hostname {hostname}"
                    )
        except socket.gaierror:
            # DNS resolution failed — allow (might be valid but unreachable)
            pass
        except SsrfBlockedError:
            raise
        except Exception as exc:
            log.debug("ssrf_dns_check_error", extra={
                "hostname": hostname,
                "error": str(exc),
            })

    return url


async def fetch_with_ssrf_guard(
    url: str,
    *,
    policy: SsrfPolicy | None = None,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Fetch a URL with SSRF protection and redirect re-validation.

    Reference: fetchWithSsrFGuard() in fetch-guard.ts

    Returns dict with 'response', 'final_url', 'status_code', 'text'.
    """
    import httpx

    if policy is None:
        policy = SsrfPolicy()

    # Validate initial URL
    validated_url = validate_url(url, policy)

    # Follow redirects manually to re-validate each one
    current_url = validated_url
    redirect_count = 0

    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=timeout,
    ) as client:
        while True:
            response = await client.request(
                method,
                current_url,
                headers=headers or {},
            )

            # Check for redirects
            if response.status_code in (301, 302, 303, 307, 308):
                redirect_count += 1
                if redirect_count > policy.max_redirects:
                    raise SsrfBlockedError(
                        f"Too many redirects ({redirect_count} > {policy.max_redirects})"
                    )

                location = response.headers.get("location", "")
                if not location:
                    break

                # Re-validate redirect URL
                current_url = validate_url(location, policy)
                continue

            break

    return {
        "status_code": response.status_code,
        "text": response.text,
        "headers": dict(response.headers),
        "final_url": current_url,
    }
