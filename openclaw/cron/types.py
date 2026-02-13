"""
Cron Types: Data structures for scheduled jobs
================================================

Reference:
    reference-repo/src/cron/types.ts
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class CronSchedule:
    """Schedule definition for a cron job.

    Exactly one of `at`, `every`, or `cron` must be set.

    Reference: CronSchedule type in types.ts
    """
    # One-shot: run at a specific ISO timestamp or epoch ms
    at: str | float | None = None
    # Interval: run every N milliseconds
    every: int | None = None
    # Cron expression: standard cron syntax with optional timezone
    cron: str | None = None
    timezone: str | None = None


@dataclass
class CronPayload:
    """What to do when the cron job fires.

    Reference: CronPayload type in types.ts
    """
    # "systemEvent": Inject text into the main session as a system event
    # "agentTurn": Run a full agent turn with a message
    kind: Literal["systemEvent", "agentTurn"] = "systemEvent"
    text: str = ""
    agent_id: str | None = None  # Override which agent handles this


@dataclass
class CronDelivery:
    """Where to deliver the cron job result.

    Reference: CronDelivery type in types.ts
    """
    mode: Literal["none", "announce"] = "none"
    channel: str | None = None
    to: str | None = None


@dataclass
class CronJobState:
    """Runtime state of a cron job.

    Reference: CronJobState type in types.ts
    """
    next_run_at_ms: float | None = None
    running_at_ms: float | None = None
    last_run_at_ms: float | None = None
    last_status: str | None = None  # "ok", "error", "skipped"
    last_error: str | None = None
    consecutive_errors: int = 0
    run_count: int = 0


@dataclass
class CronJob:
    """A scheduled cron job.

    Reference: CronJob type in types.ts
    """
    id: str
    name: str = ""
    enabled: bool = True
    schedule: CronSchedule = field(default_factory=CronSchedule)
    payload: CronPayload = field(default_factory=CronPayload)
    delivery: CronDelivery = field(default_factory=CronDelivery)
    state: CronJobState = field(default_factory=CronJobState)
    session_target: Literal["main", "isolated"] = "main"
    delete_after_run: bool = False  # For one-shot "at" jobs
    created_at_ms: float = 0
    updated_at_ms: float = 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize to dictionary."""
        return {
            "id": self.id,
            "name": self.name,
            "enabled": self.enabled,
            "schedule": {
                "at": self.schedule.at,
                "every": self.schedule.every,
                "cron": self.schedule.cron,
                "timezone": self.schedule.timezone,
            },
            "payload": {
                "kind": self.payload.kind,
                "text": self.payload.text,
                "agentId": self.payload.agent_id,
            },
            "delivery": {
                "mode": self.delivery.mode,
                "channel": self.delivery.channel,
                "to": self.delivery.to,
            },
            "state": {
                "nextRunAtMs": self.state.next_run_at_ms,
                "lastRunAtMs": self.state.last_run_at_ms,
                "lastStatus": self.state.last_status,
                "runCount": self.state.run_count,
                "consecutiveErrors": self.state.consecutive_errors,
            },
            "sessionTarget": self.session_target,
            "deleteAfterRun": self.delete_after_run,
            "createdAtMs": self.created_at_ms,
            "updatedAtMs": self.updated_at_ms,
        }

    @staticmethod
    def from_dict(data: dict[str, Any]) -> CronJob:
        """Deserialize from dictionary."""
        sched_data = data.get("schedule", {})
        payload_data = data.get("payload", {})
        delivery_data = data.get("delivery", {})
        state_data = data.get("state", {})

        return CronJob(
            id=data["id"],
            name=data.get("name", ""),
            enabled=data.get("enabled", True),
            schedule=CronSchedule(
                at=sched_data.get("at"),
                every=sched_data.get("every"),
                cron=sched_data.get("cron"),
                timezone=sched_data.get("timezone"),
            ),
            payload=CronPayload(
                kind=payload_data.get("kind", "systemEvent"),
                text=payload_data.get("text", ""),
                agent_id=payload_data.get("agentId"),
            ),
            delivery=CronDelivery(
                mode=delivery_data.get("mode", "none"),
                channel=delivery_data.get("channel"),
                to=delivery_data.get("to"),
            ),
            state=CronJobState(
                next_run_at_ms=state_data.get("nextRunAtMs"),
                last_run_at_ms=state_data.get("lastRunAtMs"),
                last_status=state_data.get("lastStatus"),
                run_count=state_data.get("runCount", 0),
                consecutive_errors=state_data.get("consecutiveErrors", 0),
            ),
            session_target=data.get("sessionTarget", "main"),
            delete_after_run=data.get("deleteAfterRun", False),
            created_at_ms=data.get("createdAtMs", 0),
            updated_at_ms=data.get("updatedAtMs", 0),
        )


@dataclass
class CronEvent:
    """Event emitted when a cron job changes state.

    Reference: CronEvent type in service/state.ts
    """
    job_id: str
    action: str  # "added", "updated", "removed", "started", "finished"
    run_at_ms: float | None = None
    duration_ms: float | None = None
    status: str | None = None  # "ok", "error", "skipped"
    error: str | None = None
    next_run_at_ms: float | None = None
