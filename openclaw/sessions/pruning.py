"""Session pruning / reaping — Clean up stale sessions.

Reference: Periodic session garbage collection.

Provides:
  - Prune sessions older than a configurable age
  - Auto-reaping on a schedule
  - Session TTL enforcement
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_MAX_AGE_HOURS = 24
REAP_INTERVAL_SECONDS = 3600  # Check every hour


async def prune_stale_sessions(
    *,
    max_age_hours: int = DEFAULT_MAX_AGE_HOURS,
    session_store: Any = None,
) -> int:
    """Remove sessions older than max_age_hours.

    Args:
        max_age_hours: Maximum session age in hours
        session_store: The session store to prune (auto-resolved if None)

    Returns: Number of pruned sessions
    """
    if session_store is None:
        try:
            from openclaw.sessions import get_session_manager
            session_store = get_session_manager()
        except ImportError:
            log.warning("session_manager_not_available")
            return 0

    cutoff = time.time() - (max_age_hours * 3600)
    pruned = 0

    try:
        # Get all sessions
        if hasattr(session_store, "list_sessions"):
            sessions = await session_store.list_sessions() if asyncio.iscoroutinefunction(session_store.list_sessions) else session_store.list_sessions()
        elif hasattr(session_store, "sessions"):
            sessions = list(session_store.sessions.values()) if isinstance(session_store.sessions, dict) else session_store.sessions
        else:
            return 0

        for session in sessions:
            updated = getattr(session, "updated_at", 0) or getattr(session, "last_activity", 0)
            if isinstance(updated, str):
                try:
                    from datetime import datetime
                    updated = datetime.fromisoformat(updated).timestamp()
                except Exception:
                    continue

            if updated and updated < cutoff:
                session_key = getattr(session, "session_key", None) or getattr(session, "key", None) or getattr(session, "id", "")
                if session_key:
                    try:
                        if hasattr(session_store, "delete_session"):
                            if asyncio.iscoroutinefunction(session_store.delete_session):
                                await session_store.delete_session(session_key)
                            else:
                                session_store.delete_session(session_key)
                            pruned += 1
                        elif hasattr(session_store, "remove"):
                            session_store.remove(session_key)
                            pruned += 1
                    except Exception as exc:
                        log.debug("prune_error", extra={
                            "session_key": session_key,
                            "error": str(exc),
                        })
    except Exception as exc:
        log.error("prune_sessions_error", extra={"error": str(exc)})

    if pruned > 0:
        log.info("sessions_pruned", extra={"pruned": pruned, "max_age_hours": max_age_hours})

    return pruned


class SessionReaper:
    """Background task that periodically prunes stale sessions."""

    def __init__(
        self,
        max_age_hours: int = DEFAULT_MAX_AGE_HOURS,
        interval_seconds: int = REAP_INTERVAL_SECONDS,
    ) -> None:
        self.max_age_hours = max_age_hours
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task | None = None
        self._running = False
        self._total_pruned = 0

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log.info("session_reaper_started", extra={
            "max_age_hours": self.max_age_hours,
            "interval_seconds": self.interval_seconds,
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
                pruned = await prune_stale_sessions(max_age_hours=self.max_age_hours)
                self._total_pruned += pruned
            except Exception as exc:
                log.debug("reaper_error", extra={"error": str(exc)})
            await asyncio.sleep(self.interval_seconds)

    @property
    def total_pruned(self) -> int:
        return self._total_pruned
