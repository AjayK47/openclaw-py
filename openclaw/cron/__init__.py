"""Cron management — Schedule and manage periodic tasks.

Reference: Cron scheduling for heartbeats, session pruning, etc.

Provides:
  - CronJob definition with cron-like schedules
  - CronManager for registering, listing, triggering jobs
  - CLI + UI integration
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine

log = logging.getLogger(__name__)

CronCallback = Callable[[], Coroutine[Any, Any, None]]


@dataclass
class CronJob:
    """A scheduled cron job."""
    id: str
    schedule: str  # Cron expression or simple interval like "every 1h"
    callback: CronCallback | None = None
    enabled: bool = True
    description: str = ""
    last_run: float = 0.0
    next_run: float = 0.0
    run_count: int = 0
    last_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "schedule": self.schedule,
            "enabled": self.enabled,
            "description": self.description,
            "last_run": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.last_run)) if self.last_run else None,
            "next_run": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.next_run)) if self.next_run else None,
            "run_count": self.run_count,
            "last_error": self.last_error,
        }


def _parse_interval(schedule: str) -> float:
    """Parse a simple interval schedule like 'every 1h', 'every 30m', 'every 60s'."""
    s = schedule.lower().strip()
    if s.startswith("every "):
        val = s[6:].strip()
        if val.endswith("h"):
            return float(val[:-1]) * 3600
        elif val.endswith("m"):
            return float(val[:-1]) * 60
        elif val.endswith("s"):
            return float(val[:-1])
        else:
            return float(val)
    # Default: treat as seconds
    try:
        return float(s)
    except ValueError:
        return 3600  # 1 hour default


class CronManager:
    """Manages scheduled cron jobs.

    Supports simple interval-based scheduling.
    For full cron expressions, integrate with APScheduler.
    """

    def __init__(self) -> None:
        self._jobs: dict[str, CronJob] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._running = False

    def register(self, job: CronJob) -> None:
        """Register a cron job."""
        self._jobs[job.id] = job
        log.info("cron_registered", extra={"job_id": job.id, "schedule": job.schedule})

    def unregister(self, job_id: str) -> None:
        """Unregister a cron job."""
        self._jobs.pop(job_id, None)
        task = self._tasks.pop(job_id, None)
        if task:
            task.cancel()

    def list_jobs(self) -> list[CronJob]:
        return list(self._jobs.values())

    def list_jobs_serializable(self) -> list[dict[str, Any]]:
        return [j.to_dict() for j in self._jobs.values()]

    def get_job(self, job_id: str) -> CronJob | None:
        return self._jobs.get(job_id)

    async def trigger(self, job_id: str) -> None:
        """Manually trigger a job."""
        job = self._jobs.get(job_id)
        if not job:
            raise ValueError(f"Job not found: {job_id}")
        await self._execute_job(job)

    async def start(self) -> None:
        """Start all enabled cron jobs."""
        self._running = True
        for job in self._jobs.values():
            if job.enabled and job.id not in self._tasks:
                self._tasks[job.id] = asyncio.create_task(self._job_loop(job))
        log.info("cron_started", extra={"jobs": len(self._tasks)})

    async def stop(self) -> None:
        """Stop all running cron jobs."""
        self._running = False
        for task in self._tasks.values():
            task.cancel()
        for task in self._tasks.values():
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks.clear()

    async def _job_loop(self, job: CronJob) -> None:
        interval = _parse_interval(job.schedule)
        job.next_run = time.time() + interval

        while self._running and job.enabled:
            try:
                await asyncio.sleep(interval)
                if not self._running or not job.enabled:
                    break
                await self._execute_job(job)
                job.next_run = time.time() + interval
            except asyncio.CancelledError:
                break
            except Exception as exc:
                job.last_error = str(exc)
                log.error("cron_job_error", extra={"job_id": job.id, "error": str(exc)})
                await asyncio.sleep(min(interval, 60))  # Back off on error

    async def _execute_job(self, job: CronJob) -> None:
        if job.callback:
            try:
                await job.callback()
                job.last_run = time.time()
                job.run_count += 1
                job.last_error = ""
                log.debug("cron_job_executed", extra={"job_id": job.id})
            except Exception as exc:
                job.last_error = str(exc)
                job.last_run = time.time()
                raise


# ── Singleton ──────────────────────────────────────────────
_cron_manager: CronManager | None = None


def get_cron_manager() -> CronManager:
    global _cron_manager
    if _cron_manager is None:
        _cron_manager = CronManager()
    return _cron_manager


def reset_cron_manager() -> None:
    global _cron_manager
    _cron_manager = None
