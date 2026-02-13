"""
Cron Store: JSON file persistence for cron jobs
=================================================

Jobs are stored as a JSON file at:
  <config-dir>/cron/jobs.json

Reference:
    reference-repo/src/cron/store.ts
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openclaw.config.paths import get_config_dir
from openclaw.cron.types import CronJob
from openclaw.infra import get_logger

log = get_logger("cron.store")


class CronStore:
    """Persistent storage for cron jobs.

    Reference: store.ts — loadCronStore(), persistCronStore()
    """

    def __init__(self, store_path: Path | None = None) -> None:
        self._path = store_path or (get_config_dir() / "cron" / "jobs.json")
        self._jobs: dict[str, CronJob] = {}

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> list[CronJob]:
        """Load jobs from disk.

        Reference: loadCronStore() in store.ts
        """
        if not self._path.exists():
            self._jobs = {}
            return []

        try:
            data = json.loads(self._path.read_text())
            jobs_data = data.get("jobs", [])
            self._jobs = {}
            for jd in jobs_data:
                try:
                    job = CronJob.from_dict(jd)
                    self._jobs[job.id] = job
                except Exception as e:
                    log.error("cron_job_parse_error", error=str(e), data=jd)
            log.info("cron_store_loaded", count=len(self._jobs))
            return list(self._jobs.values())
        except (json.JSONDecodeError, OSError) as e:
            log.error("cron_store_load_error", error=str(e))
            return []

    def save(self) -> None:
        """Persist all jobs to disk.

        Reference: persistCronStore() in store.ts
        """
        self._path.parent.mkdir(parents=True, exist_ok=True)

        store = {
            "version": 1,
            "jobs": [job.to_dict() for job in self._jobs.values()],
        }

        # Atomic write: write to temp then rename
        tmp_path = self._path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(store, indent=2) + "\n")
        tmp_path.rename(self._path)

    def get(self, job_id: str) -> CronJob | None:
        """Get a job by ID."""
        return self._jobs.get(job_id)

    def get_all(self) -> list[CronJob]:
        """Get all jobs."""
        return list(self._jobs.values())

    def add(self, job: CronJob) -> None:
        """Add a job to the store."""
        self._jobs[job.id] = job

    def update(self, job: CronJob) -> None:
        """Update a job in the store."""
        self._jobs[job.id] = job

    def remove(self, job_id: str) -> CronJob | None:
        """Remove a job from the store."""
        return self._jobs.pop(job_id, None)
