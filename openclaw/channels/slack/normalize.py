"""
Slack Message Normalizer: Event payload → InboundMessage
==========================================================

Converts Slack event payloads into InboundMessage instances.

Reference:
    reference-repo/extensions/slack/src/monitor.ts
    reference-repo/src/channels/plugins/normalize/slack.ts
"""

from __future__ import annotations

import re
from typing import Any

from openclaw.channels.base import ChatType, InboundMessage
from openclaw.session.key import build_session_key


def normalize_slack_event(
    event: dict[str, Any],
    *,
    bot_user_id: str = "",
) -> InboundMessage | None:
    """Normalize a Slack message event into an InboundMessage.

    Args:
        event: Slack event payload (from message event).
        bot_user_id: The bot's Slack user ID.

    Returns:
        A fully-populated InboundMessage, or None if should be skipped.
    """
    # Skip bot messages
    if event.get("bot_id") or event.get("subtype") == "bot_message":
        return None

    raw_body = event.get("text", "")
    if not raw_body.strip():
        return None

    # --- Chat type resolution ---
    channel_type = event.get("channel_type", "")
    channel_id = event.get("channel", "")

    if channel_type == "im":
        chat_type = ChatType.DIRECT
    elif channel_type == "mpim":
        chat_type = ChatType.GROUP
    else:
        chat_type = ChatType.CHANNEL

    # --- Mention detection ---
    was_mentioned = False
    if bot_user_id:
        was_mentioned = f"<@{bot_user_id}>" in raw_body

    # --- Strip bot mention ---
    body = raw_body
    if bot_user_id:
        body = re.sub(rf"<@{re.escape(bot_user_id)}>", "", body).strip()
    command_body = body

    # --- Sender info ---
    sender_id = event.get("user", "")
    sender_name = event.get("user_profile", {}).get("display_name", "") or sender_id
    sender_username = event.get("user_profile", {}).get("name", "")

    # --- Thread ---
    thread_id = event.get("thread_ts", "")

    # --- Reply-to ---
    reply_to_id = ""
    if thread_id and event.get("ts") != thread_id:
        reply_to_id = thread_id  # Replying in a thread

    # --- Media extraction ---
    media_urls: list[str] = []
    media_types: list[str] = []
    for file_info in event.get("files", []):
        url = file_info.get("url_private", "") or file_info.get("url_private_download", "")
        if url:
            media_urls.append(url)
            media_types.append(file_info.get("mimetype", "application/octet-stream"))

    # --- Session key ---
    kind = "direct" if chat_type == ChatType.DIRECT else "group"
    session_key = build_session_key(
        channel="slack",
        kind=kind,
        peer_id=channel_id,
    )

    return InboundMessage(
        body=body,
        raw_body=raw_body,
        body_for_agent=body,
        command_body=command_body,
        session_key=session_key,
        channel="slack",
        chat_type=chat_type,
        sender_id=sender_id,
        sender_name=sender_name,
        sender_username=sender_username,
        group_channel=channel_id,
        message_id=event.get("ts", ""),
        thread_id=thread_id,
        reply_to_id=reply_to_id,
        was_mentioned=was_mentioned,
        media_urls=media_urls,
        media_types=media_types,
        provider="slack",
        originating_channel="slack",
        originating_to=channel_id,
    )


def normalize_slack_target(raw: str) -> str:
    """Normalize a Slack target identifier.

    Handles:
        - 'slack:C12345' → 'C12345'
        - 'sl:C12345' → 'C12345'
        - '<@U12345>' → 'U12345'
        - '<#C12345>' → 'C12345'
        - 'C12345' → 'C12345' (unchanged)
    """
    target = raw.strip()

    for prefix in ("slack:", "sl:"):
        if target.lower().startswith(prefix):
            target = target[len(prefix):]
            break

    mention_match = re.match(r"<[@#]([A-Z0-9]+)(?:\|[^>]*)?>", target)
    if mention_match:
        target = mention_match.group(1)

    return target
