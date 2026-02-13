"""
Command Queue / Lane Serialization
====================================

Serializes command executions within named "lanes" to prevent interleaving.

Reference: process/command-queue.ts

KEY DESIGN DECISIONS (from reference):
  - Each lane serializes tasks (one at a time by default).
  - Default lane ("main") for primary agent work.
  - Separate lanes for low-risk parallelism (e.g., cron jobs).
  - Max concurrency per lane is configurable.
  - Warns if a task waits too long in the queue.
  - Supports draining all active tasks with a timeout.

NOTE: We already have per-session locks in server.py for the basic case.
This module provides the FULL reference-compatible queue system with:
  - Multiple named lanes
  - Configurable per-lane concurrency
  - Queue size monitoring
  - Wait time warnings
  - Active task tracking and draining
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, TypeVar

log = logging.getLogger("openclaw.process.command_queue")

T = TypeVar("T")


# =============================================================================
# LANE NAMES — Reference: process/lanes.ts
# =============================================================================

class CommandLane:
    """Well-known lane names.

    Reference: CommandLane enum in process/lanes.ts
    """
    MAIN = "main"
    CRON = "cron"

    @staticmethod
    def session(session_key: str) -> str:
        """Lane name for a specific session."""
        return f"session:{session_key}"

    @staticmethod
    def auth_probe(provider: str) -> str:
        """Lane name for auth probe tasks."""
        return f"auth-probe:{provider}"


# =============================================================================
# QUEUE ENTRY — Reference: command-queue.ts lines 9-16
# =============================================================================

@dataclass
class _QueueEntry:
    """A single entry in the command queue."""
    task: Callable[[], Awaitable[Any]]
    future: asyncio.Future[Any]
    enqueued_at: float
    warn_after_ms: float = 2000.0
    on_wait: Callable[[float, int], None] | None = None


# =============================================================================
# LANE STATE — Reference: command-queue.ts lines 18-25
# =============================================================================

@dataclass
class _LaneState:
    """State for a single command lane."""
    lane: str
    queue: list[_QueueEntry] = field(default_factory=list)
    active: int = 0
    active_task_ids: set[int] = field(default_factory=set)
    max_concurrent: int = 1
    draining: bool = False


# =============================================================================
# COMMAND QUEUE — Reference: command-queue.ts
# =============================================================================

class CommandQueue:
    """In-process queue to serialize command executions per lane.

    Reference: Module-level functions in command-queue.ts, refactored into a class
    for testability and avoiding global state.
    """

    def __init__(self) -> None:
        self._lanes: dict[str, _LaneState] = {}
        self._next_task_id: int = 1
        self._lock = asyncio.Lock()

    def _get_lane_state(self, lane: str) -> _LaneState:
        """Get or create lane state.

        Reference: getLaneState() in command-queue.ts
        """
        if lane not in self._lanes:
            self._lanes[lane] = _LaneState(lane=lane)
        return self._lanes[lane]

    async def _drain_lane(self, lane: str) -> None:
        """Process queued tasks in a lane up to its concurrency limit.

        Reference: drainLane() in command-queue.ts
        """
        state = self._get_lane_state(lane)
        if state.draining:
            return
        state.draining = True

        try:
            while state.active < state.max_concurrent and state.queue:
                entry = state.queue.pop(0)
                waited_ms = (time.time() - entry.enqueued_at) * 1000

                if waited_ms >= entry.warn_after_ms:
                    if entry.on_wait:
                        entry.on_wait(waited_ms, len(state.queue))
                    log.warning(
                        "lane_wait_exceeded",
                        extra={
                            "lane": lane,
                            "waited_ms": int(waited_ms),
                            "queue_ahead": len(state.queue),
                        },
                    )

                task_id = self._next_task_id
                self._next_task_id += 1
                state.active += 1
                state.active_task_ids.add(task_id)

                # Fire and forget — the task will self-report and pump next
                asyncio.create_task(
                    self._run_task(lane, task_id, entry)
                )
        finally:
            state.draining = False

    async def _run_task(
        self,
        lane: str,
        task_id: int,
        entry: _QueueEntry,
    ) -> None:
        """Execute a single task and pump the lane afterward.

        Reference: The async IIFE inside drainLane() in command-queue.ts
        """
        state = self._get_lane_state(lane)
        start_time = time.time()

        try:
            result = await entry.task()
            state.active -= 1
            state.active_task_ids.discard(task_id)

            duration_ms = int((time.time() - start_time) * 1000)
            log.debug(
                "lane_task_done",
                extra={
                    "lane": lane,
                    "duration_ms": duration_ms,
                    "active": state.active,
                    "queued": len(state.queue),
                },
            )

            # Pump next tasks
            await self._drain_lane(lane)

            # Resolve the future
            if not entry.future.done():
                entry.future.set_result(result)

        except Exception as err:
            state.active -= 1
            state.active_task_ids.discard(task_id)

            is_probe = lane.startswith("auth-probe:") or lane.startswith("session:probe-")
            if not is_probe:
                log.error(
                    "lane_task_error",
                    extra={
                        "lane": lane,
                        "duration_ms": int((time.time() - start_time) * 1000),
                        "error": str(err),
                    },
                )

            # Pump next tasks (don't let error block the lane)
            await self._drain_lane(lane)

            # Reject the future
            if not entry.future.done():
                entry.future.set_exception(err)

    # =========================================================================
    # PUBLIC API — Reference: command-queue.ts exported functions
    # =========================================================================

    async def enqueue_in_lane(
        self,
        lane: str,
        task: Callable[[], Awaitable[T]],
        *,
        warn_after_ms: float = 2000.0,
        on_wait: Callable[[float, int], None] | None = None,
    ) -> T:
        """Enqueue a task in a specific lane and wait for its result.

        Reference: enqueueCommandInLane() in command-queue.ts
        """
        cleaned = lane.strip() or CommandLane.MAIN
        loop = asyncio.get_running_loop()
        future: asyncio.Future[T] = loop.create_future()

        state = self._get_lane_state(cleaned)
        state.queue.append(_QueueEntry(
            task=task,
            future=future,
            enqueued_at=time.time(),
            warn_after_ms=warn_after_ms,
            on_wait=on_wait,
        ))

        log.debug(
            "lane_enqueue",
            extra={
                "lane": cleaned,
                "total": len(state.queue) + state.active,
            },
        )

        await self._drain_lane(cleaned)
        return await future

    async def enqueue(
        self,
        task: Callable[[], Awaitable[T]],
        *,
        warn_after_ms: float = 2000.0,
        on_wait: Callable[[float, int], None] | None = None,
    ) -> T:
        """Enqueue a task in the main lane.

        Reference: enqueueCommand() in command-queue.ts
        """
        return await self.enqueue_in_lane(
            CommandLane.MAIN, task,
            warn_after_ms=warn_after_ms,
            on_wait=on_wait,
        )

    def set_lane_concurrency(self, lane: str, max_concurrent: int) -> None:
        """Set the max concurrency for a lane.

        Reference: setCommandLaneConcurrency() in command-queue.ts
        """
        cleaned = lane.strip() or CommandLane.MAIN
        state = self._get_lane_state(cleaned)
        state.max_concurrent = max(1, int(max_concurrent))

    def get_queue_size(self, lane: str = CommandLane.MAIN) -> int:
        """Get the total size (queued + active) for a lane.

        Reference: getQueueSize() in command-queue.ts
        """
        resolved = lane.strip() or CommandLane.MAIN
        state = self._lanes.get(resolved)
        if not state:
            return 0
        return len(state.queue) + state.active

    def get_total_queue_size(self) -> int:
        """Get the total size across all lanes.

        Reference: getTotalQueueSize() in command-queue.ts
        """
        total = 0
        for state in self._lanes.values():
            total += len(state.queue) + state.active
        return total

    def get_active_task_count(self) -> int:
        """Total actively executing tasks (excludes queued-but-not-started).

        Reference: getActiveTaskCount() in command-queue.ts
        """
        return sum(s.active for s in self._lanes.values())

    def clear_lane(self, lane: str = CommandLane.MAIN) -> int:
        """Clear all queued (not active) tasks from a lane.

        Reference: clearCommandLane() in command-queue.ts

        Returns the number of removed entries.
        """
        cleaned = lane.strip() or CommandLane.MAIN
        state = self._lanes.get(cleaned)
        if not state:
            return 0
        removed = len(state.queue)
        # Cancel futures for removed entries
        for entry in state.queue:
            if not entry.future.done():
                entry.future.cancel()
        state.queue.clear()
        return removed

    async def wait_for_active_tasks(self, timeout_ms: float) -> bool:
        """Wait for all currently active tasks to finish.

        Reference: waitForActiveTasks() in command-queue.ts

        Returns True if all tasks drained, False if timeout elapsed.
        """
        poll_interval = 0.25  # 250ms
        deadline = time.time() + (timeout_ms / 1000)

        # Snapshot active task IDs at call time
        active_at_start: set[int] = set()
        for state in self._lanes.values():
            active_at_start.update(state.active_task_ids)

        if not active_at_start:
            return True

        while True:
            # Check if any of the original tasks are still active
            has_pending = False
            for state in self._lanes.values():
                if active_at_start & state.active_task_ids:
                    has_pending = True
                    break

            if not has_pending:
                return True
            if time.time() >= deadline:
                return False

            await asyncio.sleep(poll_interval)

    def reset_for_tests(self) -> None:
        """Reset all state — for tests only."""
        self._lanes.clear()
        self._next_task_id = 1


# =============================================================================
# MODULE-LEVEL SINGLETON
# =============================================================================

_global_queue: CommandQueue | None = None


def get_command_queue() -> CommandQueue:
    """Get the global command queue singleton."""
    global _global_queue
    if _global_queue is None:
        _global_queue = CommandQueue()
    return _global_queue
