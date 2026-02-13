"""mDNS / Bonjour discovery — Advertise and discover OpenClaw gateways on LAN.

Reference: src/infra/bonjour.ts + bonjour-discovery.ts + bonjour-ciao.ts

Provides:
  - Gateway advertisement as _openclaw-gw._tcp
  - TXT records (port, TLS, fingerprint, etc.)
  - Gateway discovery (browse for peers)
  - Minimal mode for reduced info disclosure
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import socket
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

SERVICE_TYPE = "_openclaw-gw._tcp.local."
SERVICE_NAME_PREFIX = "OpenClaw"
DISCOVERY_TIMEOUT_SECONDS = 5


@dataclass
class BonjourBeacon:
    """Discovered gateway information.

    Reference: GatewayBonjourBeacon in bonjour-discovery.ts
    """
    name: str = ""
    host: str = ""
    port: int = 0
    ip: str = ""
    tls_enabled: bool = False
    tls_fingerprint: str = ""
    tailnet_dns: str = ""
    gateway_version: str = ""
    minimal: bool = False


@dataclass
class MdnsConfig:
    """mDNS configuration."""
    enabled: bool = True
    minimal: bool = False
    instance_name: str = ""  # Custom instance name; auto-generated if empty


class MdnsAdvertiser:
    """Advertise the gateway via mDNS (zeroconf).

    Reference: Bonjour advertisement in bonjour.ts

    Uses python-zeroconf if available, falls back to dns-sd on macOS.
    """

    def __init__(
        self,
        port: int,
        *,
        config: MdnsConfig | None = None,
        tls_enabled: bool = False,
        tls_fingerprint: str = "",
        tailnet_dns: str = "",
        version: str = "0.0.0",
    ) -> None:
        self.port = port
        self.config = config or MdnsConfig()
        self.tls_enabled = tls_enabled
        self.tls_fingerprint = tls_fingerprint
        self.tailnet_dns = tailnet_dns
        self.version = version
        self._zeroconf: Any = None
        self._service_info: Any = None
        self._process: subprocess.Popen | None = None

    @property
    def instance_name(self) -> str:
        if self.config.instance_name:
            return self.config.instance_name
        hostname = socket.gethostname().split(".")[0]
        return f"{SERVICE_NAME_PREFIX}-{hostname}"

    def _build_txt_records(self) -> dict[str, str]:
        """Build TXT records for mDNS advertisement."""
        txt: dict[str, str] = {
            "port": str(self.port),
            "version": self.version,
        }
        if not self.config.minimal:
            txt["tls"] = "1" if self.tls_enabled else "0"
            if self.tls_fingerprint:
                txt["fp"] = self.tls_fingerprint[:32]
            if self.tailnet_dns:
                txt["tailnet"] = self.tailnet_dns
        return txt

    async def start(self) -> bool:
        """Start advertising."""
        if not self.config.enabled:
            return False

        # Check for OPENCLAW_DISABLE_BONJOUR env var
        if os.environ.get("OPENCLAW_DISABLE_BONJOUR", "").lower() in ("1", "true"):
            log.info("mdns_disabled_by_env")
            return False

        # Try python-zeroconf first
        try:
            return await self._start_zeroconf()
        except ImportError:
            log.debug("zeroconf_not_installed, trying dns-sd fallback")

        # Fallback: dns-sd on macOS
        if platform.system().lower() == "darwin":
            return self._start_dns_sd()

        log.warning("mdns_not_available")
        return False

    async def _start_zeroconf(self) -> bool:
        """Start advertising using python-zeroconf."""
        from zeroconf import Zeroconf, ServiceInfo

        txt = self._build_txt_records()
        self._service_info = ServiceInfo(
            SERVICE_TYPE,
            f"{self.instance_name}.{SERVICE_TYPE}",
            port=self.port,
            properties=txt,
            server=f"{socket.gethostname()}.local.",
        )
        self._zeroconf = Zeroconf()
        self._zeroconf.register_service(self._service_info)
        log.info("mdns_advertise_started", extra={
            "name": self.instance_name,
            "port": self.port,
        })
        return True

    def _start_dns_sd(self) -> bool:
        """Fallback: use macOS dns-sd command."""
        txt_parts = []
        for k, v in self._build_txt_records().items():
            txt_parts.append(f"{k}={v}")

        try:
            self._process = subprocess.Popen(
                [
                    "dns-sd", "-R",
                    self.instance_name,
                    "_openclaw-gw._tcp",
                    "local",
                    str(self.port),
                ] + txt_parts,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            log.info("mdns_dns_sd_started", extra={
                "name": self.instance_name,
                "pid": self._process.pid,
            })
            return True
        except FileNotFoundError:
            return False

    async def stop(self) -> None:
        """Stop advertising."""
        if self._zeroconf and self._service_info:
            self._zeroconf.unregister_service(self._service_info)
            self._zeroconf.close()
            self._zeroconf = None
            self._service_info = None

        if self._process and self._process.poll() is None:
            self._process.terminate()
            self._process = None

        log.info("mdns_advertise_stopped")


async def discover_gateways(timeout: float = DISCOVERY_TIMEOUT_SECONDS) -> list[BonjourBeacon]:
    """Discover OpenClaw gateways on the LAN.

    Reference: bonjour-discovery.ts

    Uses python-zeroconf if available, falls back to dns-sd on macOS.
    """
    try:
        return await _discover_zeroconf(timeout)
    except ImportError:
        pass

    if platform.system().lower() == "darwin":
        return await _discover_dns_sd(timeout)

    return []


async def _discover_zeroconf(timeout: float) -> list[BonjourBeacon]:
    """Discover using python-zeroconf."""
    from zeroconf import Zeroconf, ServiceBrowser, ServiceStateChange
    import threading

    beacons: list[BonjourBeacon] = []
    found_event = threading.Event()

    def on_service_state_change(
        zeroconf: Zeroconf,
        service_type: str,
        name: str,
        state_change: ServiceStateChange,
    ) -> None:
        if state_change == ServiceStateChange.Added:
            info = zeroconf.get_service_info(service_type, name)
            if info:
                beacon = BonjourBeacon(
                    name=name.split(".")[0] if "." in name else name,
                    host=info.server or "",
                    port=info.port,
                    ip=", ".join(str(addr) for addr in info.parsed_addresses()),
                )
                # Parse TXT records
                props = info.properties or {}
                for bkey, bval in props.items():
                    key = bkey.decode() if isinstance(bkey, bytes) else str(bkey)
                    val = bval.decode() if isinstance(bval, bytes) else str(bval)
                    if key == "tls":
                        beacon.tls_enabled = val == "1"
                    elif key == "fp":
                        beacon.tls_fingerprint = val
                    elif key == "tailnet":
                        beacon.tailnet_dns = val
                    elif key == "version":
                        beacon.gateway_version = val
                beacons.append(beacon)

    zc = Zeroconf()
    ServiceBrowser(zc, SERVICE_TYPE, handlers=[on_service_state_change])

    await asyncio.sleep(timeout)
    zc.close()
    return beacons


async def _discover_dns_sd(timeout: float) -> list[BonjourBeacon]:
    """Discover using macOS dns-sd command."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "dns-sd", "-B", "_openclaw-gw._tcp", "local",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.sleep(timeout)
        proc.terminate()
        stdout, _ = await proc.communicate()

        beacons: list[BonjourBeacon] = []
        for line in stdout.decode().splitlines():
            line = line.strip()
            if "Add" in line and SERVICE_NAME_PREFIX in line:
                parts = line.split()
                if len(parts) >= 7:
                    name = parts[-1]
                    beacons.append(BonjourBeacon(name=name))
        return beacons
    except Exception as exc:
        log.debug("dns_sd_discover_error", extra={"error": str(exc)})
        return []
