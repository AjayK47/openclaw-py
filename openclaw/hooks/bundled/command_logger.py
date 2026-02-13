"""Command logger hook — Log all commands for audit.

Reference: src/hooks/bundled/command-logger/ in the reference repo.

Logs every command executed by users for audit trail purposes.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from openclaw.hooks.types import InternalHookEvent

log = logging.getLogger(__name__)

# In-memory audit log (configurable to file/DB in production)
_command_log: list[dict[str, Any]] = []
MAX_LOG_SIZE = 10000


async def command_logger_handler(event: InternalHookEvent) -> None:
    """Log every command event for audit."""
    entry = {
        "type": event.type,
        "action": event.action,
        "session_key": event.session_key,
        "timestamp": event.timestamp,
        "messages": event.messages[:3],  # Keep first 3 messages only
    }

    _command_log.append(entry)

    # Trim if too large
    if len(_command_log) > MAX_LOG_SIZE:
        _command_log[:] = _command_log[-MAX_LOG_SIZE // 2:]

    log.info("command_logged", extra={
        "action": event.action,
        "session_key": event.session_key,
    })


def get_command_log() -> list[dict[str, Any]]:
    """Get the in-memory command audit log."""
    return list(_command_log)


def clear_command_log() -> None:
    """Clear the command log."""
    _command_log.clear()


def register_command_logger_hook() -> None:
    """Register the command logger for all command events."""
    from openclaw.hooks.registry import register_internal_hook
    register_internal_hook("command", command_logger_handler)
    log.info("command_logger_hook_registered")
