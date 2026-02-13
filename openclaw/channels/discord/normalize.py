"""
Discord Message Normalizer: Native message → InboundMessage
=============================================================

Converts discord.py Message objects into fully-populated InboundMessage
instances.

Reference:
    reference-repo/extensions/discord/src/monitor.ts
    reference-repo/src/channels/plugins/normalize/discord.ts
"""

from __future__ import annotations

import re
from typing import Any

from openclaw.channels.base import ChatType, InboundMessage
from openclaw.session.key import build_session_key


def normalize_discord_message(
    message: Any,
    *,
    bot_id: int | None = None,
) -> InboundMessage | None:
    """Normalize a discord.py Message into an InboundMessage.

    Args:
        message: A discord.py Message object.
        bot_id: The bot's user ID.

    Returns:
        A fully-populated InboundMessage, or None if should be skipped.
    """
    # Skip bot messages
    if message.author.bot:
        return None

    raw_body = message.content or ""
    if not raw_body.strip():
        return None

    # --- Chat type resolution ---
    chat_type = ChatType.DIRECT
    group_subject = ""

    if message.guild is not None:
        # It's a guild (server) message
        if hasattr(message.channel, "type"):
            channel_type = str(message.channel.type)
            if channel_type in ("text", "news", "voice", "stage_voice", "forum"):
                chat_type = ChatType.CHANNEL
            elif channel_type in ("public_thread", "private_thread", "news_thread"):
                chat_type = ChatType.GROUP  # threads act like group conversations
            else:
                chat_type = ChatType.CHANNEL
        else:
            chat_type = ChatType.CHANNEL
        group_subject = message.guild.name or ""

    # --- Mention detection ---
    was_mentioned = False
    if bot_id is not None:
        was_mentioned = any(u.id == bot_id for u in message.mentions)

    # --- Strip bot mention ---
    body = raw_body
    if bot_id is not None:
        body = re.sub(rf"<@!?{bot_id}>", "", body).strip()

    command_body = body

    # --- Sender info ---
    sender_id = str(message.author.id)
    sender_name = message.author.display_name or message.author.name
    sender_username = str(message.author) if hasattr(message.author, "discriminator") else message.author.name

    # --- Thread / reply-to ---
    thread_id = ""
    if hasattr(message.channel, "id") and chat_type == ChatType.GROUP:
        thread_id = str(message.channel.id)

    reply_to_id = ""
    reply_to_body = ""
    if message.reference and message.reference.message_id:
        reply_to_id = str(message.reference.message_id)
        if message.reference.resolved and hasattr(message.reference.resolved, "content"):
            reply_to_body = message.reference.resolved.content or ""

    # --- Media extraction ---
    media_urls: list[str] = []
    media_types: list[str] = []
    for attachment in message.attachments:
        media_urls.append(attachment.url)
        media_types.append(attachment.content_type or "application/octet-stream")

    # --- Session key ---
    channel_id_str = str(message.channel.id)
    kind = "direct" if chat_type == ChatType.DIRECT else "group"
    session_key = build_session_key(
        channel="discord",
        kind=kind,
        peer_id=channel_id_str,
    )

    return InboundMessage(
        body=body,
        raw_body=raw_body,
        body_for_agent=body,
        command_body=command_body,
        session_key=session_key,
        channel="discord",
        chat_type=chat_type,
        sender_id=sender_id,
        sender_name=sender_name,
        sender_username=sender_username,
        group_subject=group_subject,
        group_channel=getattr(message.channel, "name", ""),
        message_id=str(message.id),
        thread_id=thread_id,
        reply_to_id=reply_to_id,
        reply_to_body=reply_to_body,
        was_mentioned=was_mentioned,
        media_urls=media_urls,
        media_types=media_types,
        provider="discord",
        originating_channel="discord",
        originating_to=channel_id_str,
    )


def normalize_discord_target(raw: str) -> str:
    """Normalize a Discord target identifier.

    Handles:
        - 'discord:12345' → '12345'
        - 'dc:12345' → '12345'
        - '<@12345>' → '12345' (user mention)
        - '<#12345>' → '12345' (channel mention)
        - '12345' → '12345' (unchanged)

    Reference: reference-repo/src/channels/plugins/normalize/discord.ts
    """
    target = raw.strip()

    for prefix in ("discord:", "dc:"):
        if target.lower().startswith(prefix):
            target = target[len(prefix):]
            break

    # Strip mention syntax
    mention_match = re.match(r"<[@#]!?(\d+)>", target)
    if mention_match:
        target = mention_match.group(1)

    return target
