"""Auto-update system — Version check, download, and apply updates.

Reference: src/infra/update-global.ts + CLI update command.

Enhances the existing CLI update with:
  - Automatic version comparison (current vs. latest)
  - Scheduled background checking
  - Install-method detection
  - Changelog fetch
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

CHECK_INTERVAL_HOURS = 24
PYPI_JSON_URL = "https://pypi.org/pypi/openclaw-py/json"


@dataclass
class VersionInfo:
    """Version comparison result."""
    current: str = "0.0.0"
    latest: str = "0.0.0"
    update_available: bool = False
    install_method: str = "unknown"  # git | pip | uv
    last_check: float = 0.0
    changelog: str = ""


class InstallMethod:
    GIT = "git"
    PIP = "pip"
    UV = "uv"
    UNKNOWN = "unknown"


def detect_install_method() -> str:
    """Detect how openclaw-py was installed.

    Reference: _detect_install_kind() in cli/app.py
    """
    # Check for git repo
    import importlib.util
    spec = importlib.util.find_spec("openclaw")
    if spec and spec.origin:
        pkg_dir = os.path.dirname(os.path.dirname(spec.origin))
        if os.path.isdir(os.path.join(pkg_dir, ".git")):
            return InstallMethod.GIT

    # Check for uv
    try:
        result = subprocess.run(
            ["uv", "--version"], capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            return InstallMethod.UV
    except FileNotFoundError:
        pass

    return InstallMethod.PIP


def get_current_version() -> str:
    """Get the currently installed version."""
    try:
        from openclaw import __version__
        return __version__
    except (ImportError, AttributeError):
        return "0.0.0"


async def check_latest_version() -> str:
    """Check the latest version on PyPI."""
    try:
        import httpx
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(PYPI_JSON_URL)
            if resp.status_code == 200:
                data = resp.json()
                return data.get("info", {}).get("version", "0.0.0")
    except Exception as exc:
        log.debug("version_check_error", extra={"error": str(exc)})
    return "0.0.0"


def compare_versions(current: str, latest: str) -> bool:
    """Return True if latest > current (semantic comparison)."""
    try:
        from packaging.version import Version
        return Version(latest) > Version(current)
    except Exception:
        # Fallback: simple string comparison
        return latest != current and latest != "0.0.0"


async def check_for_updates() -> VersionInfo:
    """Full update check: detect method, compare versions."""
    current = get_current_version()
    latest = await check_latest_version()
    method = detect_install_method()

    return VersionInfo(
        current=current,
        latest=latest,
        update_available=compare_versions(current, latest),
        install_method=method,
        last_check=time.time(),
    )


async def apply_update(method: str | None = None) -> tuple[bool, str]:
    """Apply an update using the detected install method.

    Returns (success, message).
    """
    if method is None:
        method = detect_install_method()

    try:
        if method == InstallMethod.GIT:
            return await _update_via_git()
        elif method == InstallMethod.UV:
            return await _update_via_uv()
        else:
            return await _update_via_pip()
    except Exception as exc:
        return False, f"Update failed: {exc}"


async def _update_via_git() -> tuple[bool, str]:
    proc = await asyncio.create_subprocess_exec(
        "git", "pull", "--rebase",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
    if proc.returncode != 0:
        return False, f"git pull failed: {stderr.decode()[:500]}"

    # Reinstall
    proc2 = await asyncio.create_subprocess_exec(
        "pip", "install", "-e", ".",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout2, stderr2 = await asyncio.wait_for(proc2.communicate(), timeout=120)
    if proc2.returncode != 0:
        return False, f"pip install failed: {stderr2.decode()[:500]}"

    return True, "Updated via git"


async def _update_via_uv() -> tuple[bool, str]:
    proc = await asyncio.create_subprocess_exec(
        "uv", "pip", "install", "--upgrade", "openclaw-py",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
    if proc.returncode != 0:
        return False, f"uv update failed: {stderr.decode()[:500]}"
    return True, "Updated via uv"


async def _update_via_pip() -> tuple[bool, str]:
    proc = await asyncio.create_subprocess_exec(
        "pip", "install", "--upgrade", "openclaw-py",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
    if proc.returncode != 0:
        return False, f"pip update failed: {stderr.decode()[:500]}"
    return True, "Updated via pip"


class AutoUpdateScheduler:
    """Background auto-update checker.

    Periodically checks for updates and notifies via a callback.
    """

    def __init__(
        self,
        check_interval_hours: int = CHECK_INTERVAL_HOURS,
        on_update_available: Any = None,
    ) -> None:
        self._interval = check_interval_hours * 3600
        self._on_update = on_update_available
        self._task: asyncio.Task | None = None
        self._running = False
        self._last_info: VersionInfo | None = None

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log.info("auto_update_scheduler_started", extra={
            "interval_hours": self._interval / 3600,
        })

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while self._running:
            try:
                info = await check_for_updates()
                self._last_info = info
                if info.update_available and self._on_update:
                    await self._on_update(info)
            except Exception as exc:
                log.debug("auto_update_check_error", extra={"error": str(exc)})

            await asyncio.sleep(self._interval)

    @property
    def last_info(self) -> VersionInfo | None:
        return self._last_info
