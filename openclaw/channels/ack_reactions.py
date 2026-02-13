"""
Ack Reactions: Delivery receipt / acknowledgement reactions
============================================================

When a message is received, the bot can react with an emoji (e.g. brain)
to acknowledge receipt. After the reply is delivered, the reaction is
removed.

Configurable scopes:
    - "all": React to every message
    - "direct": React only in DMs
    - "group-all": React to all group messages
    - "group-mentions": React only when mentioned in mentionable groups
    - "off": Never react

Reference:
    reference-repo/src/channels/ack-reactions.ts
"""

from __future__ import annotations

from typing import Any

from openclaw.channels.adapters import AckReactionScope
from openclaw.channels.base import ChatType
from openclaw.infra import get_logger

log = get_logger("channels.ack")

# Default emoji for ack reactions
DEFAULT_ACK_EMOJI = "\U0001f9e0"  # Brain emoji


def should_ack_reaction(
    *,
    scope: AckReactionScope = AckReactionScope.GROUP_MENTIONS,
    chat_type: ChatType = ChatType.DIRECT,
    was_mentioned: bool = False,
    require_mention: bool = False,
) -> bool:
    """Determine whether to send an ack reaction for this message.

    Reference: shouldAckReaction() in ack-reactions.ts

    Args:
        scope: The configured ack reaction scope.
        chat_type: Type of conversation (direct/group/channel).
        was_mentioned: Whether the bot was @mentioned.
        require_mention: Whether the group requires mention.

    Returns:
        True if an ack reaction should be sent.
    """
    if scope == AckReactionScope.OFF:
        return False

    if scope == AckReactionScope.ALL:
        return True

    if scope == AckReactionScope.DIRECT:
        return chat_type == ChatType.DIRECT

    if scope == AckReactionScope.GROUP_ALL:
        return chat_type in (ChatType.GROUP, ChatType.CHANNEL)

    if scope == AckReactionScope.GROUP_MENTIONS:
        # React in mentionable groups when actually mentioned
        if chat_type in (ChatType.GROUP, ChatType.CHANNEL):
            return was_mentioned and require_mention
        return False

    return False


async def send_ack_reaction(
    channel: Any,
    target: str,
    message_id: str,
    *,
    emoji: str = DEFAULT_ACK_EMOJI,
    account_id: str = "",
) -> bool:
    """Send an ack reaction to acknowledge message receipt.

    Args:
        channel: The channel plugin instance.
        target: Target chat ID.
        message_id: The message to react to.
        emoji: The emoji to react with.
        account_id: Channel account ID.

    Returns:
        True if the reaction was sent successfully.
    """
    actions = getattr(channel, "actions", None)
    if actions is None:
        return False

    try:
        return await actions.react(
            target, message_id, emoji, account_id=account_id,
        )
    except Exception as e:
        log.debug("ack_react_error", target=target, message_id=message_id, error=str(e))
        return False


async def remove_ack_reaction(
    channel: Any,
    target: str,
    message_id: str,
    *,
    emoji: str = DEFAULT_ACK_EMOJI,
    account_id: str = "",
) -> bool:
    """Remove the ack reaction after delivering the reply.

    Reference: removeAckReactionAfterReply() in ack-reactions.ts

    Args:
        channel: The channel plugin instance.
        target: Target chat ID.
        message_id: The message to remove reaction from.
        emoji: The emoji to remove.
        account_id: Channel account ID.

    Returns:
        True if the reaction was removed successfully.
    """
    actions = getattr(channel, "actions", None)
    if actions is None:
        return False

    try:
        return await actions.remove_reaction(
            target, message_id, emoji, account_id=account_id,
        )
    except Exception as e:
        log.debug("ack_remove_error", target=target, message_id=message_id, error=str(e))
        return False
