"""
Telegram Message Normalizer: Native message → InboundMessage
==============================================================

Converts aiogram Message objects into fully-populated InboundMessage
instances. Every field that can be extracted from Telegram is populated.

Reference:
    reference-repo/src/telegram/bot-message-context.ts
    reference-repo/src/telegram/bot/helpers.ts
    reference-repo/src/channels/plugins/normalize/telegram.ts
"""

from __future__ import annotations

import re
from typing import Any

from openclaw.channels.base import ChatType, InboundMessage
from openclaw.session.key import build_session_key


# ── Inbound normalization ─────────────────────────────────────────────────

def normalize_telegram_message(
    message: Any,
    *,
    bot_username: str = "",
    bot_id: int | None = None,
    bot_token: str = "",
    allow_from: list[str] | None = None,
) -> InboundMessage | None:
    """Normalize an aiogram Message into an InboundMessage.

    Args:
        message: An aiogram types.Message object.
        bot_username: The bot's @username (without @).
        bot_id: The bot's user ID.
        bot_token: Bot token (for building file download URLs).
        allow_from: Optional allowlist of user IDs or usernames.

    Returns:
        A fully-populated InboundMessage, or None if the message should be skipped.
    """
    # --- Extract text content ---
    raw_body = message.text or message.caption or ""

    # Handle sticker-only messages (no text but has sticker)
    def _is_real_obj(attr_name: str) -> bool:
        """Check if attribute is a real Telegram object (not a MagicMock auto-attr)."""
        obj = getattr(message, attr_name, None)
        if obj is None:
            return False
        # For photos, check it's a real list
        if attr_name == "photo":
            return isinstance(obj, (list, tuple)) and len(obj) > 0
        # For others, check for file_id attribute with a real string value
        fid = getattr(obj, "file_id", None)
        return isinstance(fid, str) and len(fid) > 0

    has_sticker = _is_real_obj("sticker")
    has_media = (
        _is_real_obj("photo")
        or _is_real_obj("document")
        or _is_real_obj("audio")
        or _is_real_obj("voice")
        or _is_real_obj("video")
        or _is_real_obj("video_note")
        or _is_real_obj("animation")
    )

    # Skip empty messages — unless they have a sticker or media attachment
    if not raw_body.strip() and not has_sticker and not has_media:
        return None

    # --- Chat type resolution ---
    chat_type = ChatType.DIRECT
    group_subject = ""
    is_forum = False

    chat_type_str = getattr(message.chat, "type", "private")
    if chat_type_str in ("group", "supergroup"):
        chat_type = ChatType.GROUP
        group_subject = str(getattr(message.chat, "title", "") or "")
        is_forum = bool(getattr(message.chat, "is_forum", False))
    elif chat_type_str == "channel":
        return None  # Don't respond to channel posts

    # --- Mention detection ---
    was_mentioned = _check_was_mentioned(
        message, bot_username=bot_username, bot_id=bot_id,
    )

    # Detect if this is a bot command (for authorization purposes)
    is_command = _is_bot_command(message)
    is_command_authorized = is_command and was_mentioned

    # In groups, skip if not mentioned (basic gating — real gating in mention_gating.py)
    if chat_type == ChatType.GROUP and not was_mentioned:
        return None

    # --- Allow-from enforcement ---
    sender = getattr(message, "from_user", None)
    sender_id_raw = str(sender.id) if sender and hasattr(sender, "id") else str(message.chat.id)

    if allow_from is not None and len(allow_from) > 0 and "*" not in allow_from:
        sender_username_raw = str(getattr(sender, "username", "") or "").lower() if sender else ""
        allowed = False
        for entry in allow_from:
            normalized_entry = entry.strip().lower().lstrip("@")
            for prefix in ("telegram:", "tg:"):
                if normalized_entry.startswith(prefix):
                    normalized_entry = normalized_entry[len(prefix):]
                    break
            if normalized_entry == sender_id_raw or normalized_entry == sender_username_raw:
                allowed = True
                break
        if not allowed:
            return None

    # --- Strip bot mention from body ---
    body = _strip_bot_mention(raw_body, bot_username=bot_username)
    command_body = body  # For command parsing, same as body

    # For sticker-only messages, create a placeholder body
    if not body.strip() and has_sticker:
        sticker_obj = message.sticker
        emoji = str(getattr(sticker_obj, "emoji", "") or "")
        body = f"<media:sticker>{f' {emoji}' if emoji else ''}"
        command_body = body

    # For media-only messages (e.g., photo without caption)
    if not body.strip() and has_media:
        body = _infer_media_placeholder(message)
        command_body = body

    # --- Sender info ---
    sender_id = sender_id_raw
    sender_username = ""
    sender_name = ""

    if sender:
        sender_username = str(getattr(sender, "username", "") or "")
        first = str(getattr(sender, "first_name", "") or "")
        last = str(getattr(sender, "last_name", "") or "")
        parts = [first, last]
        sender_name = " ".join(p for p in parts if p) or sender_username

    # --- Thread / topic / reply-to ---
    thread_id = ""
    raw_thread_id = getattr(message, "message_thread_id", None)
    if raw_thread_id:
        thread_id = str(raw_thread_id)

    reply_to_id = ""
    reply_to_body = ""
    reply_to_msg = getattr(message, "reply_to_message", None)
    if reply_to_msg:
        try:
            reply_to_id = str(reply_to_msg.message_id)
            reply_to_body = str(
                getattr(reply_to_msg, "text", "")
                or getattr(reply_to_msg, "caption", "")
                or ""
            )
        except (TypeError, AttributeError):
            pass

    # --- Forwarded message ---
    forwarded_from = ""
    forwarded_from_name = ""

    # Try forward_origin first (newer aiogram v3 API)
    fwd_origin = getattr(message, "forward_origin", None)
    if fwd_origin:
        fwd_type = getattr(fwd_origin, "type", "")
        if fwd_type == "user":
            fwd_user = getattr(fwd_origin, "sender_user", None)
            if fwd_user:
                forwarded_from = str(getattr(fwd_user, "id", ""))
                first = str(getattr(fwd_user, "first_name", "") or "")
                last = str(getattr(fwd_user, "last_name", "") or "")
                forwarded_from_name = " ".join(p for p in [first, last] if p)
        elif fwd_type == "hidden_user":
            forwarded_from_name = str(getattr(fwd_origin, "sender_user_name", "") or "")
        elif fwd_type == "chat":
            fwd_chat = getattr(fwd_origin, "sender_chat", None)
            if fwd_chat:
                forwarded_from = str(getattr(fwd_chat, "id", ""))
                forwarded_from_name = str(getattr(fwd_chat, "title", "") or "")
        elif fwd_type == "channel":
            fwd_chat = getattr(fwd_origin, "chat", None)
            if fwd_chat:
                forwarded_from = str(getattr(fwd_chat, "id", ""))
                forwarded_from_name = str(getattr(fwd_chat, "title", "") or "")

    # Fallback to deprecated forward_from / forward_from_chat
    if not forwarded_from:
        try:
            fwd = getattr(message, "forward_from", None)
            if fwd and hasattr(fwd, "id"):
                forwarded_from = str(fwd.id)
                first = str(getattr(fwd, "first_name", "") or "")
                last = str(getattr(fwd, "last_name", "") or "")
                forwarded_from_name = " ".join(p for p in [first, last] if p)
        except (TypeError, AttributeError):
            pass
        try:
            fwd_chat = getattr(message, "forward_from_chat", None)
            if not forwarded_from and fwd_chat and hasattr(fwd_chat, "id"):
                forwarded_from = str(fwd_chat.id)
                forwarded_from_name = str(getattr(fwd_chat, "title", "") or "")
        except (TypeError, AttributeError):
            pass

    # --- Media extraction ---
    media_urls, media_types = _extract_media(message, bot_token=bot_token)
    sticker = _extract_sticker(message)

    # --- Location extraction ---
    location_text = _extract_location(message)
    if location_text and not raw_body.strip():
        body = location_text
        command_body = body

    # --- Session key ---
    chat_id = str(message.chat.id)
    kind = "direct" if chat_type == ChatType.DIRECT else "group"

    # Forum topics get a topic-specific session key
    session_suffix = f":topic:{thread_id}" if is_forum and thread_id else ""
    session_key = build_session_key(
        channel="telegram",
        kind=kind,
        peer_id=f"{chat_id}{session_suffix}",
    )

    # --- Build the fully-populated InboundMessage ---
    return InboundMessage(
        # Content
        body=body,
        raw_body=raw_body,
        body_for_agent=body,
        command_body=command_body,
        # Routing
        session_key=session_key,
        channel="telegram",
        chat_type=chat_type,
        account_id=bot_username or "",
        # Sender
        sender_id=sender_id,
        sender_name=sender_name,
        sender_username=sender_username,
        # Group
        group_subject=group_subject,
        # Message metadata
        message_id=str(message.message_id),
        thread_id=thread_id,
        reply_to_id=reply_to_id,
        reply_to_body=reply_to_body,
        was_mentioned=was_mentioned,
        is_command_authorized=is_command_authorized,
        # Forwarded
        forwarded_from=forwarded_from,
        forwarded_from_name=forwarded_from_name,
        # Media
        media_urls=media_urls,
        media_types=media_types,
        sticker=sticker,
        # Provider
        provider="telegram",
        originating_channel="telegram",
        originating_to=chat_id,
    )


# ── Edited message normalization ─────────────────────────────────────────

def normalize_telegram_edited_message(
    message: Any,
    *,
    bot_username: str = "",
    bot_id: int | None = None,
    bot_token: str = "",
    allow_from: list[str] | None = None,
) -> InboundMessage | None:
    """Normalize an edited message — treat as a regular message with the latest content."""
    return normalize_telegram_message(
        message,
        bot_username=bot_username,
        bot_id=bot_id,
        bot_token=bot_token,
        allow_from=allow_from,
    )


# ── Target normalization ─────────────────────────────────────────────────

def normalize_telegram_target(raw: str) -> str:
    """Normalize a Telegram target identifier.

    Handles:
        - 'telegram:12345' → '12345'
        - 'tg:12345' → '12345'
        - 't.me/username' → '@username'
        - '@username' → '@username' (unchanged)
        - '12345' → '12345' (unchanged)
        - 'telegram:group:12345:topic:42' → '12345' (group with topic)

    Reference: reference-repo/src/channels/plugins/normalize/telegram.ts
    """
    target = raw.strip()

    # Strip channel prefix
    for prefix in ("telegram:", "tg:"):
        if target.lower().startswith(prefix):
            target = target[len(prefix):]
            break

    # Handle group:ID:topic:ID format
    group_match = re.match(r"group:(-?\d+)(?::topic:(\d+))?", target)
    if group_match:
        return group_match.group(1)

    # Convert t.me links to @handle
    t_me_match = re.match(r"(?:https?://)?t\.me/(\w+)", target)
    if t_me_match:
        target = f"@{t_me_match.group(1)}"

    return target


# =============================================================================
# INTERNAL HELPERS
# =============================================================================

def _check_was_mentioned(
    message: Any,
    *,
    bot_username: str = "",
    bot_id: int | None = None,
) -> bool:
    """Check if the bot was mentioned in a Telegram message.

    Detects:
    1. @bot_username mention in entities
    2. Bot command entities (e.g., /start, /help)
    3. Reply to a bot message (implicit mention)
    """
    text = message.text or message.caption or ""

    # Check for bot mention via entities
    entities = getattr(message, "entities", None) or getattr(message, "caption_entities", None)
    if entities:
        for entity in entities:
            entity_type = getattr(entity, "type", "")
            if entity_type == "mention" and bot_username:
                try:
                    mention = text[entity.offset:entity.offset + entity.length]
                    if mention.lower() == f"@{bot_username}".lower():
                        return True
                except (IndexError, TypeError):
                    pass
            elif entity_type == "bot_command":
                return True

    # Check if it's a reply to a bot message (implicit mention)
    reply_msg = getattr(message, "reply_to_message", None)
    if reply_msg and bot_id is not None:
        reply_from = getattr(reply_msg, "from_user", None)
        if reply_from:
            try:
                if int(getattr(reply_from, "id", 0)) == bot_id:
                    return True
            except (ValueError, TypeError):
                pass

    return False


def _is_bot_command(message: Any) -> bool:
    """Check if the message contains a /command."""
    entities = getattr(message, "entities", None) or []
    for entity in entities:
        if getattr(entity, "type", "") == "bot_command":
            return True
    return False


def _strip_bot_mention(text: str, *, bot_username: str = "") -> str:
    """Remove @bot_mention from message text."""
    if not bot_username:
        return text.strip()
    result = re.sub(rf"@{re.escape(bot_username)}\b", "", text, flags=re.IGNORECASE)
    return result.strip()


def _extract_media(
    message: Any, *, bot_token: str = "",
) -> tuple[list[str], list[str]]:
    """Extract media URLs and MIME types from a Telegram message.

    Uses file_id as a reference — actual download requires calling getFile API.
    URLs are stored as 'tg-file://{file_id}' for lazy resolution,
    or as direct Telegram API URLs when bot_token is available.
    """
    urls: list[str] = []
    types: list[str] = []

    def _add(file_id: str, mime: str) -> None:
        if not file_id or not isinstance(file_id, str):
            return
        if bot_token:
            # Store as tg-file URI — requires getFile() call to resolve
            urls.append(f"tg-file://{file_id}")
        types.append(mime)

    # Photo: get the largest resolution (last in array)
    photos = getattr(message, "photo", None)
    if photos and isinstance(photos, (list, tuple)) and len(photos) > 0:
        photo = photos[-1]
        _add(str(getattr(photo, "file_id", "")), "image/jpeg")

    def _has_file_id(obj: Any) -> bool:
        """Check if an object has a real (non-Mock) file_id string attribute."""
        fid = getattr(obj, "file_id", None)
        return isinstance(fid, str) and len(fid) > 0

    # Animation (GIF)
    anim = getattr(message, "animation", None)
    if anim and _has_file_id(anim):
        _add(
            str(anim.file_id),
            str(getattr(anim, "mime_type", "video/mp4") or "video/mp4"),
        )

    # Document
    doc = getattr(message, "document", None)
    if doc and _has_file_id(doc) and not (anim and _has_file_id(anim)):
        _add(
            str(doc.file_id),
            str(getattr(doc, "mime_type", "application/octet-stream") or "application/octet-stream"),
        )

    # Audio
    audio = getattr(message, "audio", None)
    if audio and _has_file_id(audio):
        _add(
            str(audio.file_id),
            str(getattr(audio, "mime_type", "audio/mpeg") or "audio/mpeg"),
        )

    # Voice
    voice = getattr(message, "voice", None)
    if voice and _has_file_id(voice):
        _add(
            str(voice.file_id),
            str(getattr(voice, "mime_type", "audio/ogg") or "audio/ogg"),
        )

    # Video
    video = getattr(message, "video", None)
    if video and _has_file_id(video):
        _add(
            str(video.file_id),
            str(getattr(video, "mime_type", "video/mp4") or "video/mp4"),
        )

    # Video note (round video)
    vidnote = getattr(message, "video_note", None)
    if vidnote and _has_file_id(vidnote):
        _add(str(vidnote.file_id), "video/mp4")

    return urls, types


def _extract_sticker(message: Any) -> dict[str, Any] | None:
    """Extract sticker metadata from a message."""
    sticker = getattr(message, "sticker", None)
    if not sticker:
        return None
    # Check for real file_id (not a MagicMock)
    file_id = getattr(sticker, "file_id", None)
    if not isinstance(file_id, str) or not file_id:
        return None
    return {
        "file_id": file_id,
        "emoji": str(getattr(sticker, "emoji", "") or ""),
        "set_name": str(getattr(sticker, "set_name", "") or ""),
        "is_animated": bool(getattr(sticker, "is_animated", False)),
        "is_video": bool(getattr(sticker, "is_video", False)),
    }


def _extract_location(message: Any) -> str:
    """Extract location info from a message as descriptive text.

    Reference: extractTelegramLocation() in bot/helpers.ts
    """
    venue = getattr(message, "venue", None)
    if venue:
        loc = getattr(venue, "location", None)
        if loc:
            lat = getattr(loc, "latitude", None)
            lng = getattr(loc, "longitude", None)
            # Only process if we have real numeric coords
            if isinstance(lat, (int, float)) and isinstance(lng, (int, float)):
                title = str(getattr(venue, "title", "") or "")
                address = str(getattr(venue, "address", "") or "")
                parts = [f"📍 {title}"] if title else ["📍 Location"]
                if address:
                    parts.append(address)
                parts.append(f"({lat}, {lng})")
                return " — ".join(parts)

    location = getattr(message, "location", None)
    if location:
        lat = getattr(location, "latitude", None)
        lng = getattr(location, "longitude", None)
        if isinstance(lat, (int, float)) and isinstance(lng, (int, float)):
            live_period = getattr(location, "live_period", None)
            if live_period and isinstance(live_period, (int, float)):
                return f"📍 Live location: ({lat}, {lng})"
            return f"📍 Location: ({lat}, {lng})"

    return ""


def _infer_media_placeholder(message: Any) -> str:
    """Generate a media placeholder body for caption-less media messages."""
    if getattr(message, "photo", None):
        return "<media:image>"
    if getattr(message, "animation", None):
        return "<media:gif>"
    if getattr(message, "video", None):
        return "<media:video>"
    if getattr(message, "video_note", None):
        return "<media:video_note>"
    if getattr(message, "audio", None):
        return "<media:audio>"
    if getattr(message, "voice", None):
        return "<media:voice>"
    if getattr(message, "document", None):
        filename = ""
        doc = message.document
        if doc:
            filename = str(getattr(doc, "file_name", "") or "")
        return f"<media:document>{f' {filename}' if filename else ''}"
    return "<media:attachment>"
