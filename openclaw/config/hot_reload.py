"""Config hot-reload — Watch config file for changes and reload automatically.

Reference: configPrefixes hot-reload in reference repo server.

Monitors the config file for changes and triggers callbacks when
the configuration is modified, enabling runtime reconfiguration
without restarting the gateway.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from typing import Any, Callable, Awaitable

log = logging.getLogger(__name__)


# =============================================================================
# CALLBACK TYPES
# =============================================================================

ConfigChangeCallback = Callable[
    [dict[str, Any], dict[str, Any]],  # (old_config, new_config)
    Awaitable[None] | None
]


# =============================================================================
# CONFIG WATCHER
# =============================================================================

class ConfigWatcher:
    """Watches a config file for changes and triggers reload callbacks.

    Reference: configPrefixes hot-reload in the reference gateway server.

    Uses file modification time + content hash for efficient change detection.
    """

    def __init__(
        self,
        config_path: str,
        *,
        poll_interval: float = 2.0,
        debounce_ms: float = 500.0,
    ) -> None:
        self._config_path = config_path
        self._poll_interval = poll_interval
        self._debounce_ms = debounce_ms
        self._callbacks: list[ConfigChangeCallback] = []
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._last_hash: str = ""
        self._last_mtime: float = 0.0
        self._last_config: dict[str, Any] = {}

    @property
    def is_running(self) -> bool:
        """Whether the watcher is currently active."""
        return self._running

    def on_change(self, callback: ConfigChangeCallback) -> None:
        """Register a callback for config changes."""
        self._callbacks.append(callback)

    def remove_callback(self, callback: ConfigChangeCallback) -> None:
        """Remove a previously registered callback."""
        self._callbacks = [cb for cb in self._callbacks if cb is not callback]

    async def start(self) -> None:
        """Start watching the config file."""
        if self._running:
            return

        self._running = True
        self._last_hash = self._compute_hash()
        self._last_mtime = self._get_mtime()
        self._last_config = self._load_config()

        self._task = asyncio.create_task(self._watch_loop())
        log.info("config_watcher_started", path=self._config_path, interval=self._poll_interval)

    async def stop(self) -> None:
        """Stop watching."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        log.info("config_watcher_stopped")

    async def _watch_loop(self) -> None:
        """Main polling loop."""
        while self._running:
            try:
                await asyncio.sleep(self._poll_interval)

                if not self._running:
                    break

                # Quick check: has mtime changed?
                current_mtime = self._get_mtime()
                if current_mtime == self._last_mtime:
                    continue

                # Debounce: wait a bit for writes to settle
                await asyncio.sleep(self._debounce_ms / 1000.0)

                # Full check: has content hash changed?
                current_hash = self._compute_hash()
                if current_hash == self._last_hash:
                    self._last_mtime = current_mtime
                    continue

                # Config has changed!
                log.info("config_change_detected", path=self._config_path)

                old_config = self._last_config
                new_config = self._load_config()

                self._last_hash = current_hash
                self._last_mtime = current_mtime
                self._last_config = new_config

                # Fire callbacks
                await self._notify_callbacks(old_config, new_config)

            except asyncio.CancelledError:
                break
            except Exception as e:
                log.error("config_watcher_error", error=str(e))
                await asyncio.sleep(self._poll_interval * 2)

    async def _notify_callbacks(
        self, old_config: dict[str, Any], new_config: dict[str, Any],
    ) -> None:
        """Notify all registered callbacks of a config change."""
        for callback in self._callbacks:
            try:
                result = callback(old_config, new_config)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                log.error("config_callback_error", error=str(e))

    def _get_mtime(self) -> float:
        """Get config file modification time."""
        try:
            return os.path.getmtime(self._config_path)
        except OSError:
            return 0.0

    def _compute_hash(self) -> str:
        """Compute SHA-256 hash of config file content."""
        try:
            with open(self._config_path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        except OSError:
            return ""

    def _load_config(self) -> dict[str, Any]:
        """Load and parse config file."""
        try:
            from openclaw.config.io import load_config
            config = load_config()
            return config.model_dump(by_alias=True)
        except Exception as e:
            log.warning("config_load_error_in_watcher", error=str(e))
            return {}

    def force_reload(self) -> dict[str, Any]:
        """Force an immediate config reload (synchronous)."""
        self._last_hash = ""
        self._last_mtime = 0.0
        new_config = self._load_config()
        self._last_config = new_config
        self._last_hash = self._compute_hash()
        self._last_mtime = self._get_mtime()
        return new_config


# =============================================================================
# MODULE-LEVEL SINGLETON
# =============================================================================

_watcher_instance: ConfigWatcher | None = None


def get_config_watcher() -> ConfigWatcher | None:
    """Get the global config watcher instance."""
    return _watcher_instance


def create_config_watcher(config_path: str, **kwargs: Any) -> ConfigWatcher:
    """Create and set the global config watcher."""
    global _watcher_instance
    _watcher_instance = ConfigWatcher(config_path, **kwargs)
    return _watcher_instance
