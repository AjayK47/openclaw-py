"""Cron tool — Agent can create, manage, and run scheduled jobs.

Reference: cron-tool.ts in reference repo.

Allows the agent to create cron jobs that run on a schedule,
list existing jobs, update them, or trigger immediate execution.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Awaitable

from .base import (
    ToolDefinition,
    ToolResult,
    text_result,
    json_result,
    error_result,
    read_string_param,
    read_bool_param,
)

log = logging.getLogger(__name__)


# =============================================================================
# SCHEMA
# =============================================================================

CRON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "description": "Action: 'list', 'add', 'update', 'remove', 'run', 'status'",
            "enum": ["list", "add", "update", "remove", "run", "status"],
        },
        "name": {
            "type": "string",
            "description": "Name for the cron job (required for 'add')",
        },
        "schedule": {
            "type": "string",
            "description": "Cron expression (e.g., '0 9 * * *') or interval (e.g., 'every 30m'). Required for 'add'.",
        },
        "payload": {
            "type": "string",
            "description": "The message/command to execute when the cron fires",
        },
        "job_id": {
            "type": "string",
            "description": "Job ID (required for 'update', 'remove', 'run')",
        },
        "enabled": {
            "type": "boolean",
            "description": "Whether the job is enabled (default: true)",
        },
    },
    "required": ["action"],
}

CRON_DESCRIPTION = (
    "Manage scheduled tasks (cron jobs). You can list jobs, add new ones with cron "
    "expressions or intervals, update existing jobs, remove them, or force-run a job "
    "immediately. Cron jobs can send messages, run commands, or trigger agent actions."
)


# =============================================================================
# CRON SERVICE ACCESSOR
# =============================================================================

CronServiceRef = Any  # Lazy reference to CronService


def _get_cron_service() -> Any:
    """Lazy import to avoid circular dependencies."""
    try:
        from openclaw.cron.service import get_cron_service
        return get_cron_service()
    except Exception:
        return None


# =============================================================================
# EXECUTE
# =============================================================================

async def cron_execute(
    tool_call_id: str,
    args: dict[str, Any],
) -> ToolResult:
    """Execute the 'cron' tool."""
    action = read_string_param(args, "action") or "list"

    svc = _get_cron_service()
    if svc is None:
        return error_result("Cron service is not available. Ensure the cron module is configured.")

    try:
        if action == "list":
            include_disabled = read_bool_param(args, "include_disabled", default=True) or True
            jobs = svc.list_jobs(include_disabled=include_disabled)
            if not jobs:
                return text_result("No cron jobs configured.")

            lines = [f"Cron jobs ({len(jobs)} total):\n"]
            for job in jobs:
                status = "✓ enabled" if job.enabled else "✗ disabled"
                schedule_str = ""
                if hasattr(job, "schedule") and job.schedule:
                    s = job.schedule
                    if hasattr(s, "cron") and s.cron:
                        schedule_str = f"cron: {s.cron}"
                    elif hasattr(s, "every") and s.every:
                        schedule_str = f"every: {s.every}"
                    elif hasattr(s, "at") and s.at:
                        schedule_str = f"at: {s.at}"

                lines.append(f"  [{job.id}] {job.name} — {status}")
                if schedule_str:
                    lines.append(f"    Schedule: {schedule_str}")
                if hasattr(job, "payload") and job.payload:
                    payload_preview = str(job.payload)[:80]
                    lines.append(f"    Payload: {payload_preview}")
                lines.append("")

            return text_result("\n".join(lines), jobCount=len(jobs))

        elif action == "status":
            status = svc.get_status()
            return json_result(status)

        elif action == "add":
            name = read_string_param(args, "name")
            schedule = read_string_param(args, "schedule")
            payload = read_string_param(args, "payload")
            enabled = read_bool_param(args, "enabled", default=True) or True

            if not name:
                return error_result("'name' is required for adding a cron job")

            job = svc.add(
                name=name,
                schedule=schedule,
                payload=payload,
                enabled=enabled,
            )
            return json_result({
                "status": "created",
                "job_id": job.id,
                "name": job.name,
                "message": f"Cron job '{name}' created with ID {job.id}",
            })

        elif action == "update":
            job_id = read_string_param(args, "job_id")
            if not job_id:
                return error_result("'job_id' is required for updating a cron job")

            updates: dict[str, Any] = {}
            name = read_string_param(args, "name")
            schedule = read_string_param(args, "schedule")
            payload = read_string_param(args, "payload")
            enabled = read_bool_param(args, "enabled")

            if name is not None:
                updates["name"] = name
            if schedule is not None:
                updates["schedule"] = schedule
            if payload is not None:
                updates["payload"] = payload
            if enabled is not None:
                updates["enabled"] = enabled

            result = svc.update(job_id, **updates)
            if result is None:
                return error_result(f"Cron job not found: {job_id}")

            return json_result({
                "status": "updated",
                "job_id": job_id,
                "message": f"Cron job '{job_id}' updated",
            })

        elif action == "remove":
            job_id = read_string_param(args, "job_id")
            if not job_id:
                return error_result("'job_id' is required for removing a cron job")

            ok = svc.remove(job_id)
            if not ok:
                return error_result(f"Cron job not found: {job_id}")

            return json_result({
                "status": "removed",
                "job_id": job_id,
                "message": f"Cron job '{job_id}' removed",
            })

        elif action == "run":
            job_id = read_string_param(args, "job_id")
            if not job_id:
                return error_result("'job_id' is required for running a cron job")

            # Find the job and run it
            jobs = svc.list_jobs(include_disabled=True)
            target = next((j for j in jobs if j.id == job_id), None)
            if not target:
                return error_result(f"Cron job not found: {job_id}")

            await svc._run_job(target)
            return json_result({
                "status": "executed",
                "job_id": job_id,
                "message": f"Cron job '{target.name}' executed immediately",
            })

        else:
            return error_result(f"Unknown cron action: {action}")

    except Exception as exc:
        log.error("cron_tool_error", extra={"action": action, "error": str(exc)})
        return error_result(f"Cron operation failed: {exc}")


# =============================================================================
# TOOL FACTORY
# =============================================================================

def create_cron_tool() -> ToolDefinition:
    """Create the 'cron' tool definition."""
    return ToolDefinition(
        name="cron",
        label="cron",
        description=CRON_DESCRIPTION,
        parameters=CRON_SCHEMA,
        execute=cron_execute,
    )
