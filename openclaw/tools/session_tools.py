"""Session management tools — List, switch, reset, and manage sessions.

Reference: session-tools.ts in reference repo.

Allows the agent to manage conversation sessions: list all sessions,
get session details, switch between sessions, reset or delete them.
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
    read_number_param,
    read_bool_param,
)

log = logging.getLogger(__name__)


# =============================================================================
# SCHEMA
# =============================================================================

SESSION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "description": "Action: 'list', 'get', 'reset', 'delete', 'compact', 'switch'",
            "enum": ["list", "get", "reset", "delete", "compact", "switch"],
        },
        "session_key": {
            "type": "string",
            "description": "Session key (required for 'get', 'reset', 'delete', 'compact', 'switch')",
        },
        "search": {
            "type": "string",
            "description": "Search query to filter sessions (used with 'list' action)",
        },
        "limit": {
            "type": "integer",
            "description": "Maximum number of sessions to return (default: 20, used with 'list')",
        },
    },
    "required": ["action"],
}

SESSION_DESCRIPTION = (
    "Manage conversation sessions. List all sessions, get details of a specific session, "
    "reset a session (clear transcript), delete a session entirely, compact a session "
    "(summarize old messages), or switch to a different session."
)


# =============================================================================
# SESSION MANAGER ACCESSOR
# =============================================================================

def _get_session_manager() -> Any:
    """Lazy import to get the session manager."""
    try:
        from openclaw.session.manager import get_session_manager
        return get_session_manager()
    except Exception:
        return None


# =============================================================================
# EXECUTE
# =============================================================================

async def session_execute(
    tool_call_id: str,
    args: dict[str, Any],
) -> ToolResult:
    """Execute the 'session' tool."""
    action = read_string_param(args, "action") or "list"

    mgr = _get_session_manager()
    if mgr is None:
        return error_result("Session manager is not available.")

    try:
        if action == "list":
            search = read_string_param(args, "search")
            limit = read_number_param(args, "limit", integer=True) or 20

            result = mgr.list_sessions(search=search, limit=limit)
            sessions = result.sessions if hasattr(result, "sessions") else []

            if not sessions:
                return text_result("No sessions found.")

            lines = [f"Sessions ({len(sessions)} found):\n"]
            for s in sessions:
                title = getattr(s, "derived_title", None) or getattr(s, "display_name", None) or s.key
                channel = getattr(s, "channel", "unknown")
                updated = getattr(s, "updated_at", "")
                lines.append(f"  [{s.key}]")
                lines.append(f"    Title: {title}")
                lines.append(f"    Channel: {channel}")
                if updated:
                    lines.append(f"    Updated: {updated}")
                lines.append("")

            return text_result("\n".join(lines), sessionCount=len(sessions))

        elif action == "get":
            session_key = read_string_param(args, "session_key")
            if not session_key:
                return error_result("'session_key' is required for 'get' action")

            entry = mgr.load_session(session_key)
            if not entry:
                return error_result(f"Session not found: {session_key}")

            # Load last few messages for preview
            messages = mgr.load_messages(session_key, limit_turns=5)
            msg_preview = []
            for msg in messages[-5:]:
                role = getattr(msg, "role", "unknown")
                text = getattr(msg, "text", "") or getattr(msg, "content", "")
                if isinstance(text, str):
                    text = text[:200]
                msg_preview.append({"role": role, "text": text})

            return json_result({
                "session_key": session_key,
                "title": getattr(entry, "derived_title", None) or getattr(entry, "display_name", session_key),
                "channel": getattr(entry, "channel", "unknown"),
                "agent_id": getattr(entry, "agent_id", "main"),
                "message_count": len(messages),
                "recent_messages": msg_preview,
            })

        elif action == "reset":
            session_key = read_string_param(args, "session_key")
            if not session_key:
                return error_result("'session_key' is required for 'reset' action")

            ok = mgr.reset_session(session_key)
            if not ok:
                return error_result(f"Session not found: {session_key}")

            return json_result({
                "status": "reset",
                "session_key": session_key,
                "message": f"Session '{session_key}' has been reset. Transcript cleared.",
            })

        elif action == "delete":
            session_key = read_string_param(args, "session_key")
            if not session_key:
                return error_result("'session_key' is required for 'delete' action")

            ok = mgr.delete_session(session_key)
            if not ok:
                return error_result(f"Session not found: {session_key}")

            return json_result({
                "status": "deleted",
                "session_key": session_key,
                "message": f"Session '{session_key}' has been deleted.",
            })

        elif action == "compact":
            session_key = read_string_param(args, "session_key")
            if not session_key:
                return error_result("'session_key' is required for 'compact' action")

            entry = mgr.load_session(session_key)
            if not entry:
                return error_result(f"Session not found: {session_key}")

            # Trigger compaction by updating summary
            messages = mgr.load_messages(session_key)
            if len(messages) < 5:
                return text_result(f"Session '{session_key}' is too short to compact ({len(messages)} messages).")

            mgr.update_session_summary(session_key, f"Compacted session with {len(messages)} messages")
            return json_result({
                "status": "compacted",
                "session_key": session_key,
                "message_count": len(messages),
                "message": f"Session '{session_key}' compacted.",
            })

        elif action == "switch":
            session_key = read_string_param(args, "session_key")
            if not session_key:
                return error_result("'session_key' is required for 'switch' action")

            entry = mgr.load_session(session_key)
            if not entry:
                return error_result(f"Session not found: {session_key}")

            return json_result({
                "status": "switched",
                "session_key": session_key,
                "title": getattr(entry, "derived_title", None) or session_key,
                "message": f"Switched to session '{session_key}'.",
            })

        else:
            return error_result(f"Unknown session action: {action}")

    except Exception as exc:
        log.error("session_tool_error", extra={"action": action, "error": str(exc)})
        return error_result(f"Session operation failed: {exc}")


# =============================================================================
# TOOL FACTORY
# =============================================================================

def create_session_tool() -> ToolDefinition:
    """Create the 'session' tool definition."""
    return ToolDefinition(
        name="session",
        label="session",
        description=SESSION_DESCRIPTION,
        parameters=SESSION_SCHEMA,
        execute=session_execute,
    )
