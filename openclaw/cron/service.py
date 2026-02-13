"""
Cron Service: Job scheduling and execution
============================================

The CronService manages:
  - Loading/saving jobs from the store
  - Computing next-run times
  - Timer-based wake scheduling
  - Job execution (system events and agent turns)
  - CRUD operations (add, update, remove, run)

Reference:
    reference-repo/src/cron/service.ts → CronService
    reference-repo/src/cron/service/ops.ts → CRUD operations
    reference-repo/src/cron/service/timer.ts → timer scheduling
    reference-repo/src/cron/schedule.ts → computeNextRunAtMs()
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Callable, Awaitable

from openclaw.cron.types import CronJob, CronSchedule, CronEvent, CronPayload
from openclaw.cron.store import CronStore
from openclaw.infra import get_logger

log = get_logger("cron.service")

# Type for the callback that runs an agent turn
CronRunFn = Callable[[CronJob], Awaitable[None]]
CronEventFn = Callable[[CronEvent], None]


class CronService:
    """Manages cron job scheduling and execution.

    Reference: CronService class in service.ts
    """

    def __init__(
        self,
        *,
        store: CronStore | None = None,
        on_run: CronRunFn | None = None,
        on_event: CronEventFn | None = None,
    ) -> None:
        self._store = store or CronStore()
        self._on_run = on_run
        self._on_event = on_event
        self._timer_task: asyncio.Task | None = None
        self._running = False

    @property
    def store(self) -> CronStore:
        return self._store

    # ── Lifecycle ──────────────────────────────────────────────────

    async def start(self) -> None:
        """Start the cron service — load jobs and arm timer.

        Reference: start() in service/ops.ts
        """
        self._running = True
        self._store.load()

        # Recompute next-run times for all enabled jobs
        now_ms = time.time() * 1000
        for job in self._store.get_all():
            if job.enabled:
                next_run = compute_next_run(job.schedule, now_ms)
                job.state.next_run_at_ms = next_run

        self._store.save()
        self._arm_timer()

        log.info("cron_service_started", job_count=len(self._store.get_all()))

    async def stop(self) -> None:
        """Stop the cron service."""
        self._running = False
        if self._timer_task and not self._timer_task.done():
            self._timer_task.cancel()
            try:
                await self._timer_task
            except asyncio.CancelledError:
                pass
        log.info("cron_service_stopped")

    # ── CRUD Operations ────────────────────────────────────────────

    def add(
        self,
        *,
        name: str = "",
        schedule: CronSchedule | None = None,
        payload: CronPayload | None = None,
        enabled: bool = True,
    ) -> CronJob:
        """Add a new cron job.

        Reference: add() in service/ops.ts
        """
        now_ms = time.time() * 1000
        job = CronJob(
            id=str(uuid.uuid4()),
            name=name,
            enabled=enabled,
            schedule=schedule or CronSchedule(),
            payload=payload or CronPayload(),
            created_at_ms=now_ms,
            updated_at_ms=now_ms,
        )

        # Compute first next-run
        if enabled:
            job.state.next_run_at_ms = compute_next_run(job.schedule, now_ms)

        # Check if it's a one-shot "at" schedule
        if job.schedule.at is not None:
            job.delete_after_run = True

        self._store.add(job)
        self._store.save()
        self._arm_timer()

        self._emit_event(CronEvent(
            job_id=job.id,
            action="added",
            next_run_at_ms=job.state.next_run_at_ms,
        ))

        log.info("cron_job_added", job_id=job.id, name=name)
        return job

    def update(self, job_id: str, **updates: Any) -> CronJob | None:
        """Update a cron job.

        Reference: update() in service/ops.ts
        """
        job = self._store.get(job_id)
        if not job:
            return None

        for key, value in updates.items():
            if key == "name":
                job.name = value
            elif key == "enabled":
                job.enabled = value
            elif key == "schedule" and isinstance(value, CronSchedule):
                job.schedule = value
            elif key == "payload" and isinstance(value, CronPayload):
                job.payload = value

        job.updated_at_ms = time.time() * 1000

        if job.enabled:
            job.state.next_run_at_ms = compute_next_run(
                job.schedule, time.time() * 1000
            )
        else:
            job.state.next_run_at_ms = None

        self._store.update(job)
        self._store.save()
        self._arm_timer()

        self._emit_event(CronEvent(
            job_id=job.id,
            action="updated",
            next_run_at_ms=job.state.next_run_at_ms,
        ))

        return job

    def remove(self, job_id: str) -> bool:
        """Remove a cron job.

        Reference: remove() in service/ops.ts
        """
        removed = self._store.remove(job_id)
        if removed is None:
            return False

        self._store.save()
        self._arm_timer()

        self._emit_event(CronEvent(job_id=job_id, action="removed"))
        log.info("cron_job_removed", job_id=job_id)
        return True

    def list_jobs(self, *, include_disabled: bool = True) -> list[CronJob]:
        """List all cron jobs."""
        jobs = self._store.get_all()
        if not include_disabled:
            jobs = [j for j in jobs if j.enabled]
        return sorted(jobs, key=lambda j: j.state.next_run_at_ms or float("inf"))

    def get_status(self) -> dict[str, Any]:
        """Get cron service status."""
        jobs = self._store.get_all()
        enabled_count = sum(1 for j in jobs if j.enabled)
        next_wake = min(
            (j.state.next_run_at_ms for j in jobs if j.state.next_run_at_ms),
            default=None,
        )
        return {
            "enabled": self._running,
            "storePath": str(self._store.path),
            "jobCount": len(jobs),
            "enabledCount": enabled_count,
            "nextWakeAtMs": next_wake,
        }

    # ── Timer / Execution ──────────────────────────────────────────

    def _arm_timer(self) -> None:
        """Arm (or re-arm) the timer for the next due job.

        Reference: armTimer() in service/timer.ts
        """
        if not self._running:
            return

        # Cancel existing timer
        if self._timer_task and not self._timer_task.done():
            self._timer_task.cancel()

        # Find the earliest next-run
        now_ms = time.time() * 1000
        earliest = None
        for job in self._store.get_all():
            if job.enabled and job.state.next_run_at_ms:
                if earliest is None or job.state.next_run_at_ms < earliest:
                    earliest = job.state.next_run_at_ms

        if earliest is None:
            return

        delay_ms = max(0, earliest - now_ms)
        delay_s = delay_ms / 1000

        self._timer_task = asyncio.ensure_future(self._timer_wake(delay_s))

    async def _timer_wake(self, delay_s: float) -> None:
        """Wake after delay and execute due jobs.

        Reference: timerWake() in service/timer.ts
        """
        try:
            await asyncio.sleep(delay_s)
        except asyncio.CancelledError:
            return

        if not self._running:
            return

        await self._execute_due_jobs()
        self._arm_timer()  # Re-arm for next due job

    async def _execute_due_jobs(self) -> None:
        """Execute all due jobs.

        Reference: executeDueJobs() in service/timer.ts
        """
        now_ms = time.time() * 1000

        for job in self._store.get_all():
            if not job.enabled:
                continue
            if not job.state.next_run_at_ms:
                continue
            if job.state.next_run_at_ms > now_ms:
                continue
            if job.state.running_at_ms:
                continue  # Already running

            await self._run_job(job)

    async def _run_job(self, job: CronJob) -> None:
        """Execute a single cron job.

        Reference: executeJob() in service/timer.ts
        """
        start_ms = time.time() * 1000
        job.state.running_at_ms = start_ms

        self._emit_event(CronEvent(
            job_id=job.id,
            action="started",
            run_at_ms=start_ms,
        ))

        try:
            if self._on_run:
                await self._on_run(job)

            duration = time.time() * 1000 - start_ms
            job.state.last_run_at_ms = start_ms
            job.state.last_status = "ok"
            job.state.last_error = None
            job.state.consecutive_errors = 0
            job.state.run_count += 1

            self._emit_event(CronEvent(
                job_id=job.id,
                action="finished",
                run_at_ms=start_ms,
                duration_ms=duration,
                status="ok",
            ))

        except Exception as e:
            duration = time.time() * 1000 - start_ms
            job.state.last_run_at_ms = start_ms
            job.state.last_status = "error"
            job.state.last_error = str(e)
            job.state.consecutive_errors += 1
            job.state.run_count += 1

            log.error("cron_job_error", job_id=job.id, error=str(e))

            self._emit_event(CronEvent(
                job_id=job.id,
                action="finished",
                run_at_ms=start_ms,
                duration_ms=duration,
                status="error",
                error=str(e),
            ))

        finally:
            job.state.running_at_ms = None

            # Handle delete-after-run (one-shot jobs)
            if job.delete_after_run:
                self._store.remove(job.id)
                log.info("cron_oneshot_deleted", job_id=job.id)
            else:
                # Compute next run
                job.state.next_run_at_ms = compute_next_run(
                    job.schedule, time.time() * 1000
                )
                self._store.update(job)

            self._store.save()

    def _emit_event(self, event: CronEvent) -> None:
        """Emit a cron event to listeners."""
        if self._on_event:
            try:
                self._on_event(event)
            except Exception as e:
                log.error("cron_event_error", error=str(e))


# =============================================================================
# SCHEDULE COMPUTATION
# =============================================================================

def compute_next_run(schedule: CronSchedule, now_ms: float) -> float | None:
    """Compute the next run time in milliseconds.

    Reference: computeNextRunAtMs() in schedule.ts

    Supports three schedule kinds:
      - "at": one-shot at a specific time
      - "every": interval-based
      - "cron": cron expression (basic support)
    """
    if schedule.at is not None:
        # One-shot: return the target time
        if isinstance(schedule.at, (int, float)):
            target_ms = float(schedule.at)
        else:
            # Parse ISO timestamp
            import datetime
            try:
                dt = datetime.datetime.fromisoformat(str(schedule.at))
                target_ms = dt.timestamp() * 1000
            except ValueError:
                return None

        return target_ms if target_ms > now_ms else None

    if schedule.every is not None:
        # Interval: next_run = now + interval
        return now_ms + schedule.every

    if schedule.cron is not None:
        # Cron expression: use basic parsing
        return _next_cron_run(schedule.cron, now_ms, schedule.timezone)

    return None


def _next_cron_run(
    expression: str,
    now_ms: float,
    timezone: str | None = None,
) -> float | None:
    """Compute next cron run from a cron expression.

    Uses APScheduler's CronTrigger for proper cron parsing.
    """
    try:
        from apscheduler.triggers.cron import CronTrigger
        import datetime

        trigger = CronTrigger.from_crontab(expression)
        now = datetime.datetime.fromtimestamp(now_ms / 1000)
        next_fire = trigger.get_next_fire_time(None, now)
        if next_fire:
            return next_fire.timestamp() * 1000
    except Exception:
        pass
    return None
