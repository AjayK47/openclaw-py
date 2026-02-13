"""Channel action tools — React, pin, edit, delete messages per channel.

Reference: channel-tools.ts action tools in reference repo.

Exposes channel-specific actions to the agent: adding reactions,
pinning messages, editing sent messages, deleting messages, and
sending read receipts.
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

CHANNEL_ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "description": (
                "The action to perform: 'react' (add emoji reaction), 'unreact' (remove reaction), "
                "'pin' (pin message), 'unpin' (unpin message), 'edit' (edit sent message), "
                "'delete' (delete message), 'read' (send read receipt)"
            ),
            "enum": ["react", "unreact", "pin", "unpin", "edit", "delete", "read"],
        },
        "channel": {
            "type": "string",
            "description": "Channel to perform action on (e.g., 'telegram', 'discord', 'slack')",
        },
        "target": {
            "type": "string",
            "description": "Target chat/conversation ID",
        },
        "message_id": {
            "type": "string",
            "description": "Message ID to act on (required for react, pin, edit, delete)",
        },
        "emoji": {
            "type": "string",
            "description": "Emoji for reaction (required for 'react' action). Unicode emoji or channel-specific code.",
        },
        "text": {
            "type": "string",
            "description": "New text content (required for 'edit' action)",
        },
    },
    "required": ["action", "channel"],
}

CHANNEL_ACTION_DESCRIPTION = (
    "Perform actions on messages in a channel: add/remove emoji reactions, "
    "pin/unpin messages, edit previously sent messages, delete messages, or "
    "send read receipts. Specify the channel and message ID."
)


# =============================================================================
# CHANNEL ACTION DISPATCH
# =============================================================================

ChannelActionFn = Callable[
    [str, str, dict[str, Any]],  # (channel, action, params)
    Awaitable[dict[str, Any] | None]
]


async def _default_action_fn(
    channel: str, action: str, params: dict[str, Any],
) -> dict[str, Any] | None:
    """Default handler — returns None (no channel configured)."""
    return None


# =============================================================================
# EXECUTE
# =============================================================================

async def channel_action_execute(
    tool_call_id: str,
    args: dict[str, Any],
    *,
    action_fn: ChannelActionFn | None = None,
) -> ToolResult:
    """Execute the 'channel_action' tool."""
    try:
        action = read_string_param(args, "action", required=True, label="action")
    except ValueError as exc:
        return error_result(str(exc))
    if not action:
        return error_result("action is required")

    channel = read_string_param(args, "channel")
    if not channel:
        return error_result("channel is required")

    target = read_string_param(args, "target") or ""
    message_id = read_string_param(args, "message_id") or ""
    emoji = read_string_param(args, "emoji") or ""
    text = read_string_param(args, "text") or ""

    # Validation per action
    if action in ("react", "unreact") and not emoji:
        return error_result(f"'emoji' is required for '{action}' action")
    if action in ("react", "unreact", "pin", "unpin", "edit", "delete") and not message_id:
        return error_result(f"'message_id' is required for '{action}' action")
    if action == "edit" and not text:
        return error_result("'text' is required for 'edit' action")

    handler = action_fn or _default_action_fn
    params = {
        "target": target,
        "message_id": message_id,
        "emoji": emoji,
        "text": text,
    }

    try:
        result = await handler(channel, action, params)
    except Exception as exc:
        log.error("channel_action_error", extra={"channel": channel, "action": action, "error": str(exc)})
        return error_result(f"Channel action failed: {exc}")

    if result is None:
        return error_result(
            f"Channel '{channel}' does not support the '{action}' action, "
            f"or the channel is not configured."
        )

    return json_result({
        "status": "success",
        "channel": channel,
        "action": action,
        "message_id": message_id,
        **result,
    })


# =============================================================================
# TOOL FACTORY
# =============================================================================

def create_channel_action_tool(
    action_fn: ChannelActionFn | None = None,
) -> ToolDefinition:
    """Create the 'channel_action' tool definition."""
    async def _execute(tool_call_id: str, args: dict[str, Any]) -> ToolResult:
        return await channel_action_execute(tool_call_id, args, action_fn=action_fn)

    return ToolDefinition(
        name="channel_action",
        label="channel_action",
        description=CHANNEL_ACTION_DESCRIPTION,
        parameters=CHANNEL_ACTION_SCHEMA,
        execute=_execute,
    )
