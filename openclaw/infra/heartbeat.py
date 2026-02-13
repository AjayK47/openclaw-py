"""Heartbeat system — Periodic health-check messages from agents.

Reference: src/infra/heartbeat-runner.ts + heartbeat-events.ts + heartbeat-active-hours.ts

Provides:
  - Per-agent periodic heartbeat scheduler
  - Prompt-based heartbeat (reads heartbeat.md)
  - Multi-channel delivery
  - Active-hours gating (skip outside configured hours)
  - On-demand heartbeat triggering (wake)
  - Heartbeat events and status tracking
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Coroutine

log = logging.getLogger(__name__)

HEARTBEAT_FILENAME = "heartbeat.md"
DEFAULT_INTERVAL_SECONDS = 3600  # 1 hour


class HeartbeatStatus(str, Enum):
    SENT = "sent"
    OK_EMPTY = "ok-empty"
    OK_TOKEN = "ok-token"
    SKIPPED = "skipped"
    FAILED = "failed"


class HeartbeatIndicator(str, Enum):
    OK = "ok"
    ALERT = "alert"
    ERROR = "error"


@dataclass
class HeartbeatEvent:
    """A heartbeat event record."""
    agent_id: str
    status: HeartbeatStatus
    indicator: HeartbeatIndicator = HeartbeatIndicator.OK
    message: str = ""
    timestamp: float = field(default_factory=time.time)
    delivery_targets: list[str] = field(default_factory=list)


@dataclass
class ActiveHoursConfig:
    """Time window for active heartbeat delivery."""
    enabled: bool = False
    start_hour: int = 8    # 8 AM
    end_hour: int = 22     # 10 PM
    timezone: str = "local"


@dataclass
class HeartbeatConfig:
    """Configuration for the heartbeat system."""
    enabled: bool = True
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS
    workspace_dir: str = ""
    active_hours: ActiveHoursConfig = field(default_factory=ActiveHoursConfig)
    delivery_targets: list[str] = field(default_factory=list)  # channel IDs


def is_within_active_hours(config: ActiveHoursConfig) -> bool:
    """Check if current time is within active hours.

    Reference: heartbeat-active-hours.ts
    """
    if not config.enabled:
        return True  # No restriction

    from datetime import datetime
    now = datetime.now()
    current_hour = now.hour

    if config.start_hour <= config.end_hour:
        return config.start_hour <= current_hour < config.end_hour
    else:
        # Wraps past midnight (e.g., 22:00–06:00)
        return current_hour >= config.start_hour or current_hour < config.end_hour


# Type for the LLM invoke callback
HeartbeatLlmCallback = Callable[[str, str], Coroutine[Any, Any, str]]
# Type for the message delivery callback
HeartbeatDeliverCallback = Callable[[str, str, list[str]], Coroutine[Any, Any, None]]


class HeartbeatRunner:
    """Per-agent heartbeat scheduler.

    Reference: heartbeat-runner.ts (~940 lines)

    Reads a heartbeat.md prompt from the workspace, calls the LLM,
    and delivers the result through configured channels.
    """

    def __init__(
        self,
        agent_id: str,
        config: HeartbeatConfig,
        *,
        llm_callback: HeartbeatLlmCallback | None = None,
        deliver_callback: HeartbeatDeliverCallback | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.config = config
        self._llm_callback = llm_callback
        self._deliver_callback = deliver_callback
        self._task: asyncio.Task | None = None
        self._running = False
        self._events: list[HeartbeatEvent] = []
        self._wake_event = asyncio.Event()
        self._last_beat: float = 0.0

    async def start(self) -> None:
        """Start the heartbeat scheduler."""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        log.info("heartbeat_started", extra={
            "agent_id": self.agent_id,
            "interval": self.config.interval_seconds,
        })

    async def stop(self) -> None:
        """Stop the heartbeat scheduler."""
        self._running = False
        self._wake_event.set()  # Unblock wait
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        log.info("heartbeat_stopped", extra={"agent_id": self.agent_id})

    def wake(self, reason: str = "manual") -> None:
        """Request an immediate heartbeat.

        Reference: requestHeartbeatNow() in heartbeat-wake.ts
        """
        log.debug("heartbeat_wake", extra={
            "agent_id": self.agent_id,
            "reason": reason,
        })
        self._wake_event.set()

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def events(self) -> list[HeartbeatEvent]:
        return list(self._events)

    @property
    def last_beat(self) -> float:
        return self._last_beat

    async def _run_loop(self) -> None:
        """Main heartbeat loop."""
        while self._running:
            try:
                # Wait for interval or wake
                try:
                    await asyncio.wait_for(
                        self._wake_event.wait(),
                        timeout=self.config.interval_seconds,
                    )
                except asyncio.TimeoutError:
                    pass
                self._wake_event.clear()

                if not self._running:
                    break

                await self._execute_heartbeat()

            except asyncio.CancelledError:
                break
            except Exception as exc:
                log.error("heartbeat_loop_error", extra={
                    "agent_id": self.agent_id,
                    "error": str(exc),
                })
                await asyncio.sleep(5)

    async def _execute_heartbeat(self) -> None:
        """Execute a single heartbeat cycle."""
        # Check active hours
        if not is_within_active_hours(self.config.active_hours):
            event = HeartbeatEvent(
                agent_id=self.agent_id,
                status=HeartbeatStatus.SKIPPED,
                message="Outside active hours",
            )
            self._events.append(event)
            log.debug("heartbeat_skipped_hours", extra={"agent_id": self.agent_id})
            return

        # Read heartbeat prompt
        prompt = self._read_heartbeat_prompt()
        if not prompt:
            event = HeartbeatEvent(
                agent_id=self.agent_id,
                status=HeartbeatStatus.OK_EMPTY,
                message="No heartbeat.md found",
            )
            self._events.append(event)
            return

        # Call LLM
        message = ""
        if self._llm_callback:
            try:
                message = await self._llm_callback(self.agent_id, prompt)
            except Exception as exc:
                event = HeartbeatEvent(
                    agent_id=self.agent_id,
                    status=HeartbeatStatus.FAILED,
                    indicator=HeartbeatIndicator.ERROR,
                    message=f"LLM error: {exc}",
                )
                self._events.append(event)
                return

        if not message:
            event = HeartbeatEvent(
                agent_id=self.agent_id,
                status=HeartbeatStatus.OK_TOKEN,
                message="LLM returned empty response",
            )
            self._events.append(event)
            return

        # Deliver
        targets = self.config.delivery_targets
        if self._deliver_callback and targets:
            try:
                await self._deliver_callback(self.agent_id, message, targets)
            except Exception as exc:
                event = HeartbeatEvent(
                    agent_id=self.agent_id,
                    status=HeartbeatStatus.FAILED,
                    indicator=HeartbeatIndicator.ERROR,
                    message=f"Delivery error: {exc}",
                    delivery_targets=targets,
                )
                self._events.append(event)
                return

        self._last_beat = time.time()
        event = HeartbeatEvent(
            agent_id=self.agent_id,
            status=HeartbeatStatus.SENT,
            indicator=HeartbeatIndicator.OK,
            message=message[:200],
            delivery_targets=targets,
        )
        self._events.append(event)
        log.info("heartbeat_sent", extra={
            "agent_id": self.agent_id,
            "targets": len(targets),
        })

    def _read_heartbeat_prompt(self) -> str:
        """Read heartbeat.md from workspace."""
        if not self.config.workspace_dir:
            return ""
        path = os.path.join(self.config.workspace_dir, HEARTBEAT_FILENAME)
        try:
            with open(path, "r") as f:
                return f.read().strip()
        except FileNotFoundError:
            return ""
        except Exception as exc:
            log.debug("heartbeat_read_error", extra={"error": str(exc)})
            return ""


# ── Manager (global) ──────────────────────────────────────
class HeartbeatManager:
    """Manages heartbeat runners for multiple agents."""

    def __init__(self) -> None:
        self._runners: dict[str, HeartbeatRunner] = {}

    def register(self, runner: HeartbeatRunner) -> None:
        self._runners[runner.agent_id] = runner

    def unregister(self, agent_id: str) -> None:
        self._runners.pop(agent_id, None)

    def get(self, agent_id: str) -> HeartbeatRunner | None:
        return self._runners.get(agent_id)

    async def start_all(self) -> None:
        for runner in self._runners.values():
            await runner.start()

    async def stop_all(self) -> None:
        for runner in self._runners.values():
            await runner.stop()

    @property
    def runners(self) -> dict[str, HeartbeatRunner]:
        return dict(self._runners)

    def summary(self) -> dict[str, Any]:
        return {
            "total_agents": len(self._runners),
            "agents": {
                agent_id: {
                    "running": r.is_running,
                    "last_beat": r.last_beat,
                    "events": len(r.events),
                }
                for agent_id, r in self._runners.items()
            },
        }


_heartbeat_manager: HeartbeatManager | None = None


def get_heartbeat_manager() -> HeartbeatManager:
    global _heartbeat_manager
    if _heartbeat_manager is None:
        _heartbeat_manager = HeartbeatManager()
    return _heartbeat_manager


def reset_heartbeat_manager() -> None:
    global _heartbeat_manager
    _heartbeat_manager = None
