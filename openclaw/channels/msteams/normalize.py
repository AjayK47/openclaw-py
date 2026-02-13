"""MS Teams message normalization.

Reference: reference-repo/extensions/msteams/src/monitor.ts

Converts Bot Framework Activity objects into InboundMessage.
"""

from __future__ import annotations

import logging
from typing import Any

from openclaw.channels.base import InboundMessage, ChatType

log = logging.getLogger(__name__)


def normalize_teams_activity(
    activity: dict[str, Any],
    *,
    bot_id: str = "",
    allow_from: list[str] | None = None,
) -> InboundMessage | None:
    """Normalize a Bot Framework Activity into an InboundMessage.

    Args:
        activity: Raw activity dict from Bot Framework
        bot_id: The bot's own user ID (for filtering self-messages)
        allow_from: Optional list of allowed sender IDs

    Returns:
        InboundMessage or None if the activity should be ignored.
    """
    activity_type = activity.get("type", "")
    if activity_type != "message":
        return None

    # Extract sender info
    from_info = activity.get("from", {})
    sender_id = from_info.get("id", "")
    sender_name = from_info.get("name", "")
    sender_aad = from_info.get("aadObjectId", "")

    # Skip self-messages
    if sender_id == bot_id:
        return None

    # Allowlist enforcement
    if allow_from:
        allowed_ids = set(allow_from)
        if sender_id not in allowed_ids and sender_aad not in allowed_ids:
            log.debug("teams_sender_not_allowed", extra={
                "sender_id": sender_id,
                "sender_aad": sender_aad,
            })
            return None

    # Extract text
    text = activity.get("text", "") or ""

    # Strip bot @mention from text
    entities = activity.get("entities", [])
    for entity in entities:
        if entity.get("type") == "mention":
            mentioned = entity.get("mentioned", {})
            if mentioned.get("id") == bot_id:
                # Remove the mention text from the message
                mention_text = entity.get("text", "")
                if mention_text:
                    text = text.replace(mention_text, "").strip()

    if not text.strip():
        return None

    # Determine chat type
    conversation = activity.get("conversation", {})
    conversation_type = conversation.get("conversationType", "personal")
    conversation_id = conversation.get("id", "")
    conversation_name = conversation.get("name", "")

    if conversation_type == "personal":
        chat_type = ChatType.DIRECT
    elif conversation_type == "channel":
        chat_type = ChatType.CHANNEL
    else:
        chat_type = ChatType.GROUP

    # Thread support
    thread_id = ""
    reply_to_id = ""
    if activity.get("replyToId"):
        reply_to_id = activity["replyToId"]
        thread_id = reply_to_id

    # Session key
    session_key = f"agent:default:msteams:{conversation_type}:{conversation_id}"

    # Check for mentions
    was_mentioned = any(
        entity.get("mentioned", {}).get("id") == bot_id
        for entity in entities
        if entity.get("type") == "mention"
    )

    # Media / attachments
    media_urls: list[str] = []
    media_types: list[str] = []
    attachments = activity.get("attachments", [])
    for att in attachments:
        content_url = att.get("contentUrl", "")
        content_type = att.get("contentType", "")
        if content_url:
            media_urls.append(content_url)
            media_types.append(content_type)

    return InboundMessage(
        body=text.strip(),
        raw_body=activity.get("text", "") or "",
        session_key=session_key,
        channel="msteams",
        chat_type=chat_type,
        sender_id=sender_id,
        sender_name=sender_name,
        message_id=activity.get("id", ""),
        thread_id=thread_id,
        reply_to_id=reply_to_id,
        was_mentioned=was_mentioned,
        group_subject=conversation_name,
        media_urls=media_urls,
        media_types=media_types,
        provider="msteams",
        originating_channel="msteams",
        originating_to=conversation_id,
    )


def normalize_teams_target(target: str) -> str:
    """Normalize a Teams target identifier.

    Handles conversation IDs, team channels, and user IDs.
    """
    if not target:
        return target

    target = target.strip()

    # Teams conversation IDs often start with "19:" for group chats/channels
    # User IDs often start with "29:" for bots or contain AAD object IDs
    return target
