"""System events / presence — OS-level device presence tracking.

Reference: src/infra/system-presence.ts

Provides:
  - Self-presence initialization (hostname, IP, platform, hardware)
  - In-memory presence store with TTL
  - Change tracking for presence updates
"""

from __future__ import annotations

import logging
import os
import platform
import socket
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

PRESENCE_TTL_SECONDS = 300  # 5 minutes
MAX_PRESENCE_ENTRIES = 200


@dataclass
class SystemPresence:
    """Device/system presence information.

    Reference: SystemPresence type in system-presence.ts
    """
    host: str = ""
    ip: str = ""
    version: str = ""
    platform_name: str = ""
    device_family: str = ""
    model_id: str = ""
    last_input_seconds: float = 0.0
    mode: str = "active"     # active | idle | away
    reason: str = ""
    roles: list[str] = field(default_factory=list)
    scopes: list[str] = field(default_factory=list)
    last_updated: float = field(default_factory=time.time)


@dataclass
class PresenceEntry:
    """Entry in the presence store with TTL."""
    presence: SystemPresence
    expires_at: float = 0.0

    @property
    def is_expired(self) -> bool:
        return time.time() > self.expires_at


def init_self_presence(version: str = "0.0.0") -> SystemPresence:
    """Initialize presence for the local machine.

    Reference: initSelfPresence() in system-presence.ts

    Resolves: hostname, primary IPv4, hardware model (macOS sysctl).
    """
    host = socket.gethostname()
    ip = _get_primary_ipv4()
    plat = platform.system().lower()
    device_family = _get_device_family()
    model_id = _get_model_id()

    presence = SystemPresence(
        host=host,
        ip=ip,
        version=version,
        platform_name=plat,
        device_family=device_family,
        model_id=model_id,
        mode="active",
        roles=["gateway"],
    )
    log.info("self_presence_init", extra={
        "host": host,
        "ip": ip,
        "platform": plat,
    })
    return presence


def _get_primary_ipv4() -> str:
    """Get the primary IPv4 address of this machine."""
    try:
        # Connect to public DNS to find the default route interface
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def _get_device_family() -> str:
    """Get the device family (desktop/laptop/server)."""
    system = platform.system().lower()
    if system == "darwin":
        return "mac"
    elif system == "linux":
        # Check for Docker/VM indicators
        if os.path.exists("/.dockerenv"):
            return "container"
        return "linux"
    elif system == "windows":
        return "windows"
    return "unknown"


def _get_model_id() -> str:
    """Get hardware model identifier (macOS only via sysctl)."""
    if platform.system().lower() != "darwin":
        return ""
    try:
        result = subprocess.run(
            ["sysctl", "-n", "hw.model"],
            capture_output=True, text=True, timeout=5,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""


class PresenceStore:
    """In-memory presence store with TTL eviction.

    Reference: In-memory presence store in system-presence.ts
    """

    def __init__(self, ttl: int = PRESENCE_TTL_SECONDS, max_entries: int = MAX_PRESENCE_ENTRIES) -> None:
        self._entries: dict[str, PresenceEntry] = {}
        self._ttl = ttl
        self._max_entries = max_entries

    def update(self, key: str, presence: SystemPresence) -> bool:
        """Update or insert a presence entry.

        Returns True if the presence actually changed.
        """
        self._evict_expired()

        existing = self._entries.get(key)
        changed = existing is None or _presence_changed(existing.presence, presence)

        presence.last_updated = time.time()
        self._entries[key] = PresenceEntry(
            presence=presence,
            expires_at=time.time() + self._ttl,
        )

        # Enforce max entries
        if len(self._entries) > self._max_entries:
            self._evict_oldest()

        return changed

    def get(self, key: str) -> SystemPresence | None:
        entry = self._entries.get(key)
        if entry and not entry.is_expired:
            return entry.presence
        return None

    def remove(self, key: str) -> None:
        self._entries.pop(key, None)

    def list_active(self) -> list[SystemPresence]:
        """List all non-expired presence entries."""
        self._evict_expired()
        return [e.presence for e in self._entries.values()]

    @property
    def count(self) -> int:
        self._evict_expired()
        return len(self._entries)

    def _evict_expired(self) -> None:
        now = time.time()
        expired = [k for k, v in self._entries.items() if now > v.expires_at]
        for k in expired:
            del self._entries[k]

    def _evict_oldest(self) -> None:
        if not self._entries:
            return
        oldest_key = min(
            self._entries, key=lambda k: self._entries[k].presence.last_updated
        )
        del self._entries[oldest_key]


def _presence_changed(old: SystemPresence, new: SystemPresence) -> bool:
    """Check if presence has meaningfully changed."""
    return (
        old.mode != new.mode
        or old.ip != new.ip
        or old.roles != new.roles
        or old.reason != new.reason
    )


# ── Singleton ──────────────────────────────────────────────
_presence_store: PresenceStore | None = None


def get_presence_store() -> PresenceStore:
    global _presence_store
    if _presence_store is None:
        _presence_store = PresenceStore()
    return _presence_store


def reset_presence_store() -> None:
    global _presence_store
    _presence_store = None
