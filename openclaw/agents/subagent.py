"""
Sub-Agent Registry: Track and manage spawned sub-agent runs
=============================================================

Manages the lifecycle of sub-agent runs:
  - Register new runs
  - Track status (pending, running, completed, error)
  - Archive finished runs
  - Announce results back to the requester

Reference:
    reference-repo/src/agents/subagent-registry.ts
    reference-repo/src/agents/subagent-announce.ts
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from openclaw.config.paths import get_state_dir
from openclaw.infra import get_logger

log = get_logger("agents.subagent")


@dataclass
class SubagentRun:
    """A tracked sub-agent run.

    Reference: SubagentRunRecord in subagent-registry.ts
    """
    run_id: str
    child_session_key: str
    requester_session_key: str
    task: str
    label: str = ""
    cleanup: Literal["delete", "keep"] = "delete"
    agent_id: str = "main"
    target_agent_id: str = "main"
    status: Literal["pending", "running", "completed", "error", "timeout"] = "pending"
    created_at: float = 0
    started_at: float = 0
    ended_at: float = 0
    result_text: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "runId": self.run_id,
            "childSessionKey": self.child_session_key,
            "requesterSessionKey": self.requester_session_key,
            "task": self.task,
            "label": self.label,
            "status": self.status,
            "agentId": self.agent_id,
            "targetAgentId": self.target_agent_id,
            "createdAt": self.created_at,
            "startedAt": self.started_at,
            "endedAt": self.ended_at,
        }


class SubagentRegistry:
    """Manages spawned sub-agent runs.

    Reference: SubagentRegistry class in subagent-registry.ts
    """

    def __init__(self) -> None:
        self._runs: dict[str, SubagentRun] = {}
        self._store_path = get_state_dir() / "subagents" / "runs.json"

    def spawn(
        self,
        *,
        requester_session_key: str,
        task: str,
        agent_id: str = "main",
        target_agent_id: str = "main",
        label: str = "",
        cleanup: Literal["delete", "keep"] = "delete",
    ) -> SubagentRun:
        """Register a new sub-agent run.

        Reference: registerSubagentRun() in subagent-registry.ts
        """
        run_id = str(uuid.uuid4())
        child_session_key = f"agent:{target_agent_id}:subagent:{run_id}"
        now = time.time()

        run = SubagentRun(
            run_id=run_id,
            child_session_key=child_session_key,
            requester_session_key=requester_session_key,
            task=task,
            label=label,
            cleanup=cleanup,
            agent_id=agent_id,
            target_agent_id=target_agent_id,
            status="pending",
            created_at=now,
        )

        self._runs[run_id] = run
        self._save()

        log.info(
            "subagent_spawned",
            run_id=run_id,
            agent=agent_id,
            target=target_agent_id,
            task=task[:100],
        )

        return run

    def mark_started(self, run_id: str) -> None:
        """Mark a run as started."""
        run = self._runs.get(run_id)
        if run:
            run.status = "running"
            run.started_at = time.time()
            self._save()

    def mark_completed(
        self,
        run_id: str,
        *,
        result_text: str = "",
    ) -> None:
        """Mark a run as completed."""
        run = self._runs.get(run_id)
        if run:
            run.status = "completed"
            run.ended_at = time.time()
            run.result_text = result_text
            self._save()
            log.info("subagent_completed", run_id=run_id)

    def mark_error(self, run_id: str, error: str) -> None:
        """Mark a run as failed."""
        run = self._runs.get(run_id)
        if run:
            run.status = "error"
            run.ended_at = time.time()
            run.error = error
            self._save()
            log.error("subagent_error", run_id=run_id, error=error)

    def mark_timeout(self, run_id: str) -> None:
        """Mark a run as timed out."""
        run = self._runs.get(run_id)
        if run:
            run.status = "timeout"
            run.ended_at = time.time()
            self._save()

    def get(self, run_id: str) -> SubagentRun | None:
        """Get a run by ID."""
        return self._runs.get(run_id)

    def get_by_session(self, session_key: str) -> SubagentRun | None:
        """Get a run by child session key."""
        for run in self._runs.values():
            if run.child_session_key == session_key:
                return run
        return None

    def list_runs(
        self,
        *,
        requester: str | None = None,
        status: str | None = None,
    ) -> list[SubagentRun]:
        """List sub-agent runs with optional filters."""
        runs = list(self._runs.values())
        if requester:
            runs = [r for r in runs if r.requester_session_key == requester]
        if status:
            runs = [r for r in runs if r.status == status]
        return sorted(runs, key=lambda r: r.created_at, reverse=True)

    def list_active(self) -> list[SubagentRun]:
        """List currently active (pending/running) runs."""
        return [
            r for r in self._runs.values()
            if r.status in ("pending", "running")
        ]

    def cleanup_completed(self, *, max_age_hours: int = 24) -> int:
        """Remove old completed runs.

        Reference: Sweeper in subagent-registry.ts
        """
        cutoff = time.time() - (max_age_hours * 3600)
        to_remove = [
            run_id for run_id, run in self._runs.items()
            if run.status in ("completed", "error", "timeout")
            and run.ended_at < cutoff
        ]
        for run_id in to_remove:
            del self._runs[run_id]
        if to_remove:
            self._save()
        return len(to_remove)

    def _save(self) -> None:
        """Persist runs to disk."""
        self._store_path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "version": 2,
            "runs": {rid: r.to_dict() for rid, r in self._runs.items()},
        }
        self._store_path.write_text(json.dumps(data, indent=2))

    def _load(self) -> None:
        """Load runs from disk."""
        if not self._store_path.exists():
            return
        try:
            data = json.loads(self._store_path.read_text())
            # Simplified restore — just load metadata
            for run_id, rdata in data.get("runs", {}).items():
                self._runs[run_id] = SubagentRun(
                    run_id=rdata.get("runId", run_id),
                    child_session_key=rdata.get("childSessionKey", ""),
                    requester_session_key=rdata.get("requesterSessionKey", ""),
                    task=rdata.get("task", ""),
                    label=rdata.get("label", ""),
                    status=rdata.get("status", "completed"),
                    created_at=rdata.get("createdAt", 0),
                    started_at=rdata.get("startedAt", 0),
                    ended_at=rdata.get("endedAt", 0),
                )
        except (json.JSONDecodeError, OSError):
            pass
