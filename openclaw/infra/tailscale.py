"""Tailscale integration — Expose gateway via Tailscale Serve/Funnel.

Reference: src/infra/tailscale.ts + tailnet.ts + server-tailscale.ts

Provides:
  - Tailscale binary discovery (multi-strategy)
  - Tailnet hostname resolution
  - Serve mode (expose within tailnet)
  - Funnel mode (expose to public internet)
  - Network interface detection
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

# Tailscale network ranges
TAILSCALE_IPV4_RANGE = ipaddress.IPv4Network("100.64.0.0/10")
TAILSCALE_IPV6_PREFIX = "fd7a:115c:a1e0::"

# Common binary locations
TAILSCALE_PATHS_MACOS = [
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "/usr/local/bin/tailscale",
]
TAILSCALE_PATHS_LINUX = [
    "/usr/bin/tailscale",
    "/usr/local/bin/tailscale",
    "/snap/bin/tailscale",
]


@dataclass
class TailscaleStatus:
    """Tailscale status summary."""
    installed: bool = False
    running: bool = False
    binary_path: str = ""
    hostname: str = ""
    tailnet_ip: str = ""
    tailnet_name: str = ""
    version: str = ""


def find_tailscale_binary() -> str:
    """Find the Tailscale binary.

    Reference: findTailscaleBinary() in tailscale.ts
    Multi-strategy: PATH → well-known locations → macOS app bundle.
    """
    # Strategy 1: PATH lookup
    found = shutil.which("tailscale")
    if found:
        return found

    # Strategy 2: Well-known locations
    system = platform.system().lower()
    paths = TAILSCALE_PATHS_MACOS if system == "darwin" else TAILSCALE_PATHS_LINUX

    for path in paths:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path

    return ""


def get_tailscale_status() -> TailscaleStatus:
    """Get current Tailscale status.

    Reference: tailscale status parsing.
    """
    binary = find_tailscale_binary()
    if not binary:
        return TailscaleStatus(installed=False)

    status = TailscaleStatus(installed=True, binary_path=binary)

    try:
        result = subprocess.run(
            [binary, "status", "--json"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            import json
            data = json.loads(result.stdout)
            status.running = True
            self_data = data.get("Self", {})
            status.hostname = self_data.get("HostName", "")
            status.tailnet_name = self_data.get("DNSName", "").rstrip(".")
            status.version = data.get("Version", "")

            # Get tailnet IP
            addrs = self_data.get("TailscaleIPs", [])
            if addrs:
                status.tailnet_ip = addrs[0]
        else:
            status.running = False
    except Exception as exc:
        log.debug("tailscale_status_error", extra={"error": str(exc)})

    return status


def get_tailnet_hostname() -> str:
    """Get the Tailnet DNS hostname.

    Reference: getTailnetHostname() in tailscale.ts
    """
    status = get_tailscale_status()
    return status.tailnet_name


def is_tailscale_ip(ip_str: str) -> bool:
    """Check if an IP address belongs to Tailscale's CGNAT range.

    Reference: Tailnet IP detection in tailnet.ts
    """
    try:
        addr = ipaddress.ip_address(ip_str)
        if isinstance(addr, ipaddress.IPv4Address):
            return addr in TAILSCALE_IPV4_RANGE
        elif isinstance(addr, ipaddress.IPv6Address):
            return str(addr).startswith("fd7a:115c:a1e0:")
    except ValueError:
        pass
    return False


async def enable_tailscale_serve(port: int) -> bool:
    """Expose gateway port via Tailscale Serve (tailnet-only).

    Reference: enableTailscaleServe() in tailscale.ts
    """
    binary = find_tailscale_binary()
    if not binary:
        log.error("tailscale_not_found")
        return False

    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "serve", "--yes", str(port),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        if proc.returncode == 0:
            log.info("tailscale_serve_enabled", extra={"port": port})
            return True
        else:
            log.error("tailscale_serve_failed", extra={
                "stderr": stderr.decode()[:500],
            })
            return False
    except Exception as exc:
        log.error("tailscale_serve_error", extra={"error": str(exc)})
        return False


async def enable_tailscale_funnel(port: int) -> bool:
    """Expose gateway port via Tailscale Funnel (public internet).

    Reference: enableTailscaleFunnel() in tailscale.ts
    """
    binary = find_tailscale_binary()
    if not binary:
        log.error("tailscale_not_found")
        return False

    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "funnel", "--yes", str(port),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        if proc.returncode == 0:
            log.info("tailscale_funnel_enabled", extra={"port": port})
            return True
        else:
            log.error("tailscale_funnel_failed", extra={
                "stderr": stderr.decode()[:500],
            })
            return False
    except Exception as exc:
        log.error("tailscale_funnel_error", extra={"error": str(exc)})
        return False


async def disable_tailscale_serve() -> bool:
    """Disable Tailscale Serve.

    Reference: disableTailscaleServe() in tailscale.ts
    """
    binary = find_tailscale_binary()
    if not binary:
        return False

    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "serve", "--yes", "off",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.communicate(), timeout=15)
        return proc.returncode == 0
    except Exception:
        return False


async def disable_tailscale_funnel() -> bool:
    """Disable Tailscale Funnel.

    Reference: disableTailscaleFunnel() in tailscale.ts
    """
    binary = find_tailscale_binary()
    if not binary:
        return False

    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "funnel", "--yes", "off",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.communicate(), timeout=15)
        return proc.returncode == 0
    except Exception:
        return False
