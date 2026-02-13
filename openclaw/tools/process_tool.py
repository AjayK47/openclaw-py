"""Process management tool — list, poll, log, write, kill, clear, remove sessions.

Reference: bash-tools.process.ts (666 lines)

Provides the 'process' tool that manages running exec sessions via the process registry.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Literal

from .base import (
    ToolDefinition,
    ToolResult,
    ToolResultContent,
    text_result,
    json_result,
    error_result,
    read_string_param,
    read_number_param,
    read_bool_param,
)
from .process_registry import (
    ProcessRegistry,
    ProcessSession,
    FinishedSession,
    get_process_registry,
    tail_text,
    slice_log_lines,
)

log = logging.getLogger(__name__)


# =============================================================================
# SCHEMA — Reference: processSchema in bash-tools.process.ts
# =============================================================================

PROCESS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": ["list", "poll", "log", "write", "kill", "clear", "remove"],
            "description": "Action to perform on sessions",
        },
        "session": {
            "type": "string",
            "description": "Session ID (required for poll/log/write/kill/remove)",
        },
        "data": {
            "type": "string",
            "description": "Data to write to session stdin (for write action)",
        },
        "offset": {
            "type": "number",
            "description": "Line offset for log action",
        },
        "limit": {
            "type": "number",
            "description": "Line limit for log action (default: tail from end)",
        },
        "wait": {
            "type": "number",
            "description": "Seconds to wait for new output before returning (for poll action, 0-30)",
        },
    },
    "required": ["action"],
}

PROCESS_DESCRIPTION = (
    "Manage running exec sessions. Actions: "
    "list (show all sessions), "
    "poll (get session status and new output), "
    "log (view aggregated output with offset/limit), "
    "write (send data to stdin), "
    "kill (terminate), "
    "clear (remove all finished), "
    "remove (remove a specific finished session)."
)


# =============================================================================
# ACTION IMPLEMENTATIONS — Reference: processExecute() in bash-tools.process.ts
# =============================================================================

def _action_list(registry: ProcessRegistry) -> ToolResult:
    """List all running and finished sessions.

    Reference: case "list" in bash-tools.process.ts
    """
    running = registry.list_running_sessions()
    finished = registry.list_finished_sessions()

    sessions: list[dict[str, Any]] = []

    for s in running:
        elapsed = time.time() - s.started_at
        sessions.append({
            "id": s.id,
            "command": s.command[:100],
            "status": "running",
            "pid": s.pid,
            "cwd": s.cwd,
            "elapsed_seconds": round(elapsed, 1),
            "output_chars": s.total_output_chars,
        })

    for s in finished:
        sessions.append({
            "id": s.id,
            "command": s.command[:100],
            "status": s.status,
            "exit_code": s.exit_code,
            "cwd": s.cwd,
            "duration_seconds": round(s.ended_at - s.started_at, 1) if s.ended_at else None,
            "output_chars": s.total_output_chars,
        })

    if not sessions:
        return text_result("No sessions.")

    return json_result({"sessions": sessions, "total": len(sessions)})


def _action_poll(
    registry: ProcessRegistry,
    session_id: str,
    wait_seconds: float = 0,
) -> ToolResult:
    """Poll a session for status and new output.

    Reference: case "poll" in bash-tools.process.ts
    """
    session = registry.get_session(session_id)
    if session:
        stdout, stderr = registry.drain_session(session)
        output = stdout + stderr
        elapsed = time.time() - session.started_at
        return json_result({
            "id": session.id,
            "status": "running" if not session.exited else session.exit_code,
            "exited": session.exited,
            "exit_code": session.exit_code,
            "pid": session.pid,
            "elapsed_seconds": round(elapsed, 1),
            "pending_output": output or "(no new output)",
            "total_output_chars": session.total_output_chars,
            "truncated": session.truncated,
        })

    finished = registry.get_finished_session(session_id)
    if finished:
        return json_result({
            "id": finished.id,
            "status": finished.status,
            "exited": True,
            "exit_code": finished.exit_code,
            "exit_signal": finished.exit_signal,
            "duration_seconds": round(finished.ended_at - finished.started_at, 1),
            "tail": finished.tail or "(no output)",
            "total_output_chars": finished.total_output_chars,
            "truncated": finished.truncated,
        })

    return error_result(f"Session '{session_id}' not found.")


def _action_log(
    registry: ProcessRegistry,
    session_id: str,
    offset: int | None = None,
    limit: int | None = None,
) -> ToolResult:
    """View aggregated log output for a session.

    Reference: case "log" in bash-tools.process.ts
    """
    session = registry.get_session(session_id)
    aggregated: str | None = None

    if session:
        aggregated = session.aggregated
    else:
        finished = registry.get_finished_session(session_id)
        if finished:
            aggregated = finished.aggregated

    if aggregated is None:
        return error_result(f"Session '{session_id}' not found.")

    result = slice_log_lines(aggregated, offset=offset, limit=limit)
    return json_result({
        "session": session_id,
        "log": result["slice"] or "(no output)",
        "total_lines": result["total_lines"],
        "total_chars": result["total_chars"],
    })


async def _action_write(
    registry: ProcessRegistry,
    session_id: str,
    data: str,
) -> ToolResult:
    """Write data to a running session's stdin.

    Reference: case "write" in bash-tools.process.ts
    """
    session = registry.get_session(session_id)
    if not session:
        return error_result(f"Session '{session_id}' not found or not running.")

    proc = session.process
    if not proc or not proc.stdin:
        return error_result(f"Session '{session_id}' has no writable stdin.")

    try:
        proc.stdin.write(data.encode("utf-8"))
        await proc.stdin.drain()
    except Exception as exc:
        return error_result(f"Failed to write to session '{session_id}': {exc}")

    return text_result(f"Sent {len(data)} chars to session '{session_id}'.")


async def _action_kill(
    registry: ProcessRegistry,
    session_id: str,
) -> ToolResult:
    """Kill a running session.

    Reference: case "kill" in bash-tools.process.ts
    """
    session = registry.get_session(session_id)
    if not session:
        # Check finished
        finished = registry.get_finished_session(session_id)
        if finished:
            return text_result(
                f"Session '{session_id}' already finished "
                f"(status={finished.status}, exit_code={finished.exit_code})."
            )
        return error_result(f"Session '{session_id}' not found.")

    proc = session.process
    if proc:
        try:
            proc.kill()
        except ProcessLookupError:
            pass

    registry.mark_exited(session, None, "SIGKILL", "killed")
    return text_result(f"Session '{session_id}' killed.")


def _action_clear(registry: ProcessRegistry) -> ToolResult:
    """Clear all finished sessions.

    Reference: case "clear" in bash-tools.process.ts
    """
    registry.clear_finished()
    return text_result("All finished sessions cleared.")


def _action_remove(registry: ProcessRegistry, session_id: str) -> ToolResult:
    """Remove a specific session.

    Reference: case "remove" in bash-tools.process.ts
    """
    registry.delete_session(session_id)
    return text_result(f"Session '{session_id}' removed.")


# =============================================================================
# MAIN EXECUTE HANDLER
# =============================================================================

async def process_execute(tool_call_id: str, args: dict[str, Any]) -> ToolResult:
    """Execute the 'process' tool.

    Reference: createProcessTool().execute() in bash-tools.process.ts
    """
    try:
        action = read_string_param(args, "action", required=True, label="action")
    except ValueError as exc:
        return error_result(str(exc))

    registry = get_process_registry()

    if action == "list":
        return _action_list(registry)

    # All other actions require a session ID (except 'clear')
    if action == "clear":
        return _action_clear(registry)

    session_id = read_string_param(args, "session")
    if not session_id:
        return error_result(f"session is required for action '{action}'")

    if action == "poll":
        wait_sec = read_number_param(args, "wait") or 0
        wait_sec = min(max(wait_sec, 0), 30)

        if wait_sec > 0:
            # Wait for output or process exit
            session = registry.get_session(session_id)
            if session and not session.exited:
                initial_chars = session.total_output_chars
                deadline = time.time() + wait_sec
                while time.time() < deadline:
                    if session.exited or session.total_output_chars > initial_chars:
                        break
                    await asyncio.sleep(0.1)

        return _action_poll(registry, session_id)

    if action == "log":
        offset = read_number_param(args, "offset", integer=True)
        limit = read_number_param(args, "limit", integer=True)
        return _action_log(
            registry, session_id,
            offset=int(offset) if offset is not None else None,
            limit=int(limit) if limit is not None else None,
        )

    if action == "write":
        data = read_string_param(args, "data", required=True, label="data", allow_empty=True)
        if data is None:
            data = ""
        return await _action_write(registry, session_id, data)

    if action == "kill":
        return await _action_kill(registry, session_id)

    if action == "remove":
        return _action_remove(registry, session_id)

    return error_result(f"Unknown process action: {action}")


# =============================================================================
# TOOL FACTORY
# =============================================================================

def create_process_tool() -> ToolDefinition:
    """Create the 'process' tool definition.

    Reference: createProcessTool() in bash-tools.process.ts
    """
    return ToolDefinition(
        name="process",
        label="process",
        description=PROCESS_DESCRIPTION,
        parameters=PROCESS_SCHEMA,
        execute=process_execute,
    )
