"""
WhatsApp Message Normalizer: Bridge events → InboundMessage
=============================================================

Converts SSE events from the WhatsApp Baileys bridge into
fully-populated InboundMessage instances.

Reference:
    reference-repo/src/web/inbound/extract.ts
    reference-repo/src/web/inbound/monitor.ts
"""

from __future__ import annotations

import re
from typing import Any

from openclaw.channels.base import ChatType, InboundMessage
from openclaw.session.key import build_session_key


def normalize_whatsapp_event(
    data: dict[str, Any],
    *,
    allow_from: list[str] | None = None,
) -> InboundMessage | None:
    """Normalize a bridge SSE message event into an InboundMessage.

    Args:
        data: Parsed JSON from the bridge SSE "message" event.
        allow_from: Optional allowlist of phone numbers.

    Returns:
        InboundMessage or None if the event should be skipped.
    """
    # Debug log the raw incoming data
    from openclaw.infra import get_logger
    _log = get_logger("channels.whatsapp.normalize")
    _log.info(
        "whatsapp_normalize_raw_data",
        chatId=data.get("chatId"),
        from_field=data.get("from"),
        senderJid=data.get("senderJid"),
        senderE164=data.get("senderE164"),
        senderName=data.get("senderName"),
    )

    body = data.get("body") or ""
    chat_type_str = data.get("chatType", "direct")
    chat_id = data.get("chatId") or data.get("from") or ""

    if not chat_id:
        return None

    # --- Sender info ---
    sender_jid = data.get("senderJid") or ""
    sender_e164 = data.get("senderE164") or data.get("from") or ""
    sender_name = data.get("senderName") or ""
    sender_id = sender_e164 or sender_jid

    if not sender_id:
        return None

    # --- Chat type ---
    chat_type = ChatType.GROUP if chat_type_str == "group" else ChatType.DIRECT

    # --- Allow-from enforcement ---
    if allow_from and len(allow_from) > 0 and "*" not in allow_from:
        normalized_allow = set()
        for entry in allow_from:
            clean = entry.strip()
            for prefix in ("whatsapp:", "wa:"):
                if clean.lower().startswith(prefix):
                    clean = clean[len(prefix):]
                    break
            normalized_allow.add(clean.lstrip("+").replace("-", "").replace(" ", ""))

        sender_clean = sender_e164.lstrip("+").replace("-", "").replace(" ", "")
        if sender_clean not in normalized_allow:
            return None

    # --- Group metadata ---
    group_subject = data.get("groupSubject") or ""

    # --- Reply-to (quote) ---
    reply_to_id = ""
    reply_to_body = ""
    reply_to = data.get("replyTo")
    if reply_to and isinstance(reply_to, dict):
        reply_to_id = reply_to.get("id") or ""
        reply_to_body = reply_to.get("body") or ""

    # --- Media ---
    media_urls: list[str] = []
    media_types: list[str] = []
    media = data.get("media")
    if media and isinstance(media, dict):
        media_type = media.get("type") or "application/octet-stream"
        # Base64 media is stored temporarily — use a data URI
        media_data = media.get("data")
        if media_data:
            media_urls.append(f"data:{media_type};base64,{media_data[:100]}...")
            media_types.append(media_type)

    # --- Mention detection ---
    was_mentioned = False
    self_jid = data.get("selfJid") or ""
    self_e164 = data.get("selfE164") or ""
    mentioned_jids = data.get("mentionedJids") or []
    if self_jid and self_jid in mentioned_jids:
        was_mentioned = True

    # Skip empty messages without media
    if not body and not media_urls:
        return None

    # --- Message ID ---
    message_id = data.get("id") or ""

    # --- Timestamp ---
    timestamp = data.get("timestamp") or 0

    # --- Session key ---
    # For session key, use E164 phone or sender JID for uniqueness
    peer_id = chat_id
    if chat_type == ChatType.DIRECT:
        peer_id = sender_e164 or sender_jid
    kind = "direct" if chat_type == ChatType.DIRECT else "group"
    session_key = build_session_key(channel="whatsapp", kind=kind, peer_id=peer_id)

    # --- Reply target ---
    # IMPORTANT: Use the full chatId JID for replying, not the E164 number.
    # WhatsApp LID chats use @lid suffix and must be addressed by LID, not phone number.
    # The chatId is always the correct JID to reply to.
    reply_to_target = chat_id

    return InboundMessage(
        body=body,
        raw_body=body,
        body_for_agent=body,
        command_body=body,
        session_key=session_key,
        channel="whatsapp",
        chat_type=chat_type,
        sender_id=sender_id,
        sender_name=sender_name,
        sender_e164=sender_e164,
        group_subject=group_subject,
        message_id=message_id,
        reply_to_id=reply_to_id,
        reply_to_body=reply_to_body,
        was_mentioned=was_mentioned,
        media_urls=media_urls,
        media_types=media_types,
        provider="whatsapp",
        originating_channel="whatsapp",
        originating_to=reply_to_target,
    )


def normalize_whatsapp_target(raw: str) -> str:
    """Normalize a WhatsApp target identifier.

    Handles:
        - '+1234567890' → '+1234567890'
        - 'whatsapp:+1234567890' → '+1234567890'
        - 'wa:+1234567890' → '+1234567890'
        - '1234567890@s.whatsapp.net' → '+1234567890'
        - '123456789-12345@g.us' → '123456789-12345@g.us' (groups kept as JID)
    """
    target = raw.strip()

    for prefix in ("whatsapp:", "wa:"):
        if target.lower().startswith(prefix):
            target = target[len(prefix):]
            break

    # Group JIDs stay as-is
    if target.endswith("@g.us"):
        return target

    # Extract number from JID
    if "@s.whatsapp.net" in target:
        num = target.split("@")[0]
        return num.lstrip("+")

    # Strip leading + for consistency
    return target.lstrip("+")


# ── Legacy Cloud API webhook normalization (backward compatibility) ───────

def normalize_whatsapp_webhook(
    body: dict[str, Any],
    *,
    allow_from: list[str] | None = None,
) -> InboundMessage | None:
    """Normalize a Meta Cloud API webhook payload into an InboundMessage.

    This is the legacy format used by the WhatsApp Business API.
    Kept for backward compatibility.
    """
    try:
        entry = body.get("entry", [])
        if not entry:
            return None

        changes = entry[0].get("changes", [])
        if not changes:
            return None

        value = changes[0].get("value", {})
        messages = value.get("messages", [])
        if not messages:
            return None

        msg = messages[0]
        contacts = value.get("contacts", [])
        sender_name = ""
        if contacts:
            profile = contacts[0].get("profile", {})
            sender_name = profile.get("name", "")

        sender_id = msg.get("from", "")
        message_id = msg.get("id", "")
        msg_type = msg.get("type", "text")

        # Extract body and media
        text = ""
        media_urls: list[str] = []
        media_types: list[str] = []

        if msg_type == "text":
            text = msg.get("text", {}).get("body", "")
        elif msg_type in ("image", "video", "audio", "document", "sticker"):
            media_obj = msg.get(msg_type, {})
            media_id = media_obj.get("id", "")
            mime = media_obj.get("mime_type", "application/octet-stream")
            text = media_obj.get("caption", "")
            if media_id:
                media_urls.append(f"wa-media://{media_id}")
                media_types.append(mime)

        if not text and not media_urls:
            return None

        session_key = build_session_key(channel="whatsapp", kind="direct", peer_id=sender_id)

        return InboundMessage(
            body=text,
            raw_body=text,
            body_for_agent=text,
            command_body=text,
            session_key=session_key,
            channel="whatsapp",
            chat_type=ChatType.DIRECT,
            sender_id=sender_id,
            sender_name=sender_name,
            message_id=message_id,
            media_urls=media_urls,
            media_types=media_types,
            provider="whatsapp",
            originating_channel="whatsapp",
            originating_to=sender_id,
        )
    except (KeyError, IndexError, TypeError):
        return None
