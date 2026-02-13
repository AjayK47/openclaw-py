"""Message tool — Send messages to channels and peers.

Reference: channel-tools.ts (122 lines)

This is a simplified stub for Phase 3. Full channel integration
is Phase 4. For now, the message tool provides the infrastructure
and schema but delegates to a pluggable backend.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Awaitable

from .base import (
    ToolDefinition,
    ToolResult,
    text_result,
    error_result,
    read_string_param,
    read_bool_param,
)

log = logging.getLogger(__name__)


# =============================================================================
# SCHEMA
# =============================================================================

MESSAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "channel": {
            "type": "string",
            "description": "Channel to send on (e.g., 'telegram', 'discord', 'webchat')",
        },
        "to": {
            "type": "string",
            "description": "Recipient (user ID, group ID, etc.)",
        },
        "text": {
            "type": "string",
            "description": "The message text to send",
        },
        "reply": {
            "type": "boolean",
            "description": "Whether to reply to the current thread/conversation",
        },
    },
    "required": ["text"],
}

MESSAGE_DESCRIPTION = (
    "Send a message through a communication channel. "
    "Provide the text to send, and optionally specify channel and recipient."
)


# =============================================================================
# MESSAGE HANDLER TYPE — Will be plugged in by channel integrations (Phase 4)
# =============================================================================

MessageSendFn = Callable[
    [str, str | None, str | None, bool],  # (text, channel, to, reply)
    Awaitable[dict[str, Any] | None]
]


# Default: no channel configured
async def _default_send(
    text: str,
    channel: str | None,
    to: str | None,
    reply: bool,
) -> dict[str, Any] | None:
    """Default message handler — returns None (no channels configured)."""
    return None


# =============================================================================
# EXECUTE
# =============================================================================

async def message_execute(
    tool_call_id: str,
    args: dict[str, Any],
    *,
    send_fn: MessageSendFn | None = None,
) -> ToolResult:
    """Execute the 'message' tool.

    For Phase 3, this validates the request and invokes the send_fn.
    If no send_fn is configured, it returns an error indicating
    that no channels are available.
    """
    try:
        text = read_string_param(args, "text", required=True, label="text")
    except ValueError as exc:
        return error_result(str(exc))
    if not text:
        return error_result("text is required")

    channel = read_string_param(args, "channel")
    to = read_string_param(args, "to")
    reply = read_bool_param(args, "reply", default=False) or False

    handler = send_fn or _default_send

    try:
        result = await handler(text, channel, to, reply)
    except Exception as exc:
        log.error("message_send_error", extra={"error": str(exc)})
        return error_result(f"Failed to send message: {exc}")

    if result is None:
        return error_result(
            "No messaging channels are configured. "
            "Set up a channel integration (e.g., Telegram, Discord) first."
        )

    return text_result(
        f"Message sent successfully via {result.get('channel', 'unknown')}.",
        **result,
    )


# =============================================================================
# TOOL FACTORY
# =============================================================================

def create_message_tool(
    send_fn: MessageSendFn | None = None,
) -> ToolDefinition:
    """Create the 'message' tool definition.

    Reference: message tool via channel-tools.ts
    """
    async def _execute(tool_call_id: str, args: dict[str, Any]) -> ToolResult:
        return await message_execute(tool_call_id, args, send_fn=send_fn)

    return ToolDefinition(
        name="message",
        label="message",
        description=MESSAGE_DESCRIPTION,
        parameters=MESSAGE_SCHEMA,
        execute=_execute,
    )
