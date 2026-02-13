"""
iMessage Message Normalizer
==============================

Normalizes messages from both backends:
  1. imsg CLI notifications → InboundMessage
  2. BlueBubbles webhook payloads → InboundMessage

Reference:
    reference-repo/src/imessage/monitor/monitor-provider.ts
    reference-repo/extensions/bluebubbles/src/monitor.ts
"""

from __future__ import annotations

import re
from typing import Any

from openclaw.channels.base import ChatType, InboundMessage
from openclaw.session.key import build_session_key


# ── imsg CLI message normalization ────────────────────────────────────────

def normalize_imsg_message(
    payload: dict[str, Any],
    *,
    allow_from: list[str] | None = None,
) -> InboundMessage | None:
    """Normalize an imsg JSON-RPC notification into an InboundMessage.

    Args:
        payload: The `params.message` dict from an imsg "message" notification.
        allow_from: Optional allowlist.

    Reference: processMessage() in monitor-provider.ts
    """
    # Skip own messages
    if payload.get("is_from_me"):
        return None

    text = payload.get("text") or ""
    sender = payload.get("sender") or ""

    if not sender:
        return None

    # --- Group detection ---
    is_group = payload.get("is_group", False)
    chat_type = ChatType.GROUP if is_group else ChatType.DIRECT
    group_name = payload.get("chat_name") or ""
    participants = payload.get("participants") or []

    # --- Chat ID ---
    chat_id = payload.get("chat_id")
    chat_guid = payload.get("chat_guid") or ""
    chat_identifier = payload.get("chat_identifier") or ""

    # --- Allow-from ---
    if allow_from and len(allow_from) > 0 and "*" not in allow_from:
        normalized_allow = {_normalize_handle(e) for e in allow_from}
        sender_normalized = _normalize_handle(sender)
        if sender_normalized not in normalized_allow:
            return None

    # --- Attachments ---
    media_urls: list[str] = []
    media_types: list[str] = []
    for att in payload.get("attachments") or []:
        if not isinstance(att, dict):
            continue
        path = att.get("original_path") or ""
        mime = att.get("mime_type") or "application/octet-stream"
        if path and not att.get("missing"):
            media_urls.append(f"file://{path}")
            media_types.append(mime)

    if not text and media_urls:
        kind = media_types[0].split("/")[0] if media_types else "attachment"
        text = f"<media:{kind}>"

    if not text and not media_urls:
        return None

    # --- Reply-to ---
    reply_to_id = ""
    reply_to_body = ""
    reply_to_sender = ""
    raw_reply_id = payload.get("reply_to_id")
    if raw_reply_id is not None:
        reply_to_id = str(raw_reply_id)
        reply_to_body = payload.get("reply_to_text") or ""
        reply_to_sender = payload.get("reply_to_sender") or ""

    # --- Message ID ---
    msg_id = payload.get("id")
    message_id = str(msg_id) if msg_id is not None else ""

    # --- Session key ---
    if is_group and chat_id is not None:
        peer_id = f"chat:{chat_id}"
    elif chat_guid:
        peer_id = chat_guid
    elif chat_identifier:
        peer_id = chat_identifier
    else:
        peer_id = sender
    kind = "group" if is_group else "direct"
    session_key = build_session_key(channel="imessage", kind=kind, peer_id=peer_id)

    return InboundMessage(
        body=text,
        raw_body=text,
        body_for_agent=text,
        command_body=text,
        session_key=session_key,
        channel="imessage",
        chat_type=chat_type,
        sender_id=sender,
        sender_name=sender,
        group_subject=group_name,
        message_id=message_id,
        reply_to_id=reply_to_id,
        reply_to_body=reply_to_body,
        media_urls=media_urls,
        media_types=media_types,
        provider="imessage",
        originating_channel="imessage",
        originating_to=peer_id,
    )


# ── BlueBubbles webhook normalization ─────────────────────────────────────

def normalize_bluebubbles_webhook(
    data: dict[str, Any],
    *,
    allow_from: list[str] | None = None,
) -> InboundMessage | None:
    """Normalize a BlueBubbles webhook payload into an InboundMessage.

    Handles event types: "new-message", "updated-message"

    Reference: processMessage() + normalizeWebhookMessage() in monitor.ts
    """
    # Extract the message object
    msg = data.get("data") or data
    if isinstance(msg, dict) and "data" in msg:
        msg = msg["data"]

    if not isinstance(msg, dict):
        return None

    # Skip own messages
    if msg.get("isFromMe") or msg.get("is_from_me"):
        return None

    # --- Extract text ---
    text = msg.get("text") or msg.get("body") or msg.get("subject") or ""

    # --- Sender ---
    handle = msg.get("handle") or {}
    if isinstance(handle, dict):
        sender = (
            handle.get("address")
            or handle.get("handle")
            or handle.get("id")
            or ""
        )
    else:
        sender = str(handle) if handle else ""

    if not sender:
        sender = msg.get("senderId") or msg.get("sender") or msg.get("from") or ""

    if not sender:
        return None

    sender_name = sender  # BlueBubbles uses handles, not display names by default

    # --- Chat GUID / group detection ---
    chat_guid = (
        msg.get("chatGuid")
        or msg.get("chat_guid")
        or ""
    )
    if not chat_guid:
        chats = msg.get("chats") or []
        if chats and isinstance(chats, list):
            chat_guid = chats[0].get("guid") or chats[0].get("chatGuid") or ""

    is_group = False
    group_name = ""
    if chat_guid:
        is_group = ";+;" in chat_guid
    if msg.get("isGroup") or msg.get("is_group"):
        is_group = True
    participants = msg.get("participants") or []
    if not is_group and isinstance(participants, list) and len(participants) > 2:
        is_group = True

    if is_group:
        # Try to get group name
        chat_obj = msg.get("chat") or {}
        if isinstance(chat_obj, dict):
            group_name = chat_obj.get("displayName") or chat_obj.get("chatIdentifier") or ""
        if not group_name:
            chats = msg.get("chats") or []
            if chats:
                group_name = chats[0].get("displayName") or ""

    chat_type = ChatType.GROUP if is_group else ChatType.DIRECT

    # --- Allow-from ---
    if allow_from and len(allow_from) > 0 and "*" not in allow_from:
        normalized_allow = {_normalize_handle(e) for e in allow_from}
        if _normalize_handle(sender) not in normalized_allow:
            return None

    # --- Attachments ---
    media_urls: list[str] = []
    media_types: list[str] = []
    for att in msg.get("attachments") or []:
        if not isinstance(att, dict):
            continue
        att_guid = att.get("guid") or ""
        mime = att.get("mimeType") or att.get("mime_type") or "application/octet-stream"
        if att_guid:
            media_urls.append(f"bb-attachment://{att_guid}")
            media_types.append(mime)

    if not text and media_urls:
        kind = media_types[0].split("/")[0] if media_types else "attachment"
        text = f"<media:{kind}>"

    # --- Tapback / reaction detection ---
    assoc_type = msg.get("associatedMessageType") or 0
    assoc_guid = msg.get("associatedMessageGuid") or ""
    is_tapback = msg.get("isTapback", False)

    if (assoc_type and assoc_type >= 2000) or is_tapback:
        from openclaw.channels.imessage.api import BlueBubblesClient
        reaction_info = BlueBubblesClient.REACTION_TYPE_MAP.get(assoc_type)
        if reaction_info:
            emoji, action = reaction_info
            if action == "removed":
                return None  # Skip reaction removals
            text = f"[Reacted with {emoji} to message {assoc_guid}]"
        else:
            return None  # Unknown tapback type

    if not text and not media_urls:
        return None

    # --- Reply-to ---
    reply_to_id = msg.get("threadOriginatorGuid") or ""
    reply_to_body = ""

    # --- Message ID ---
    message_guid = msg.get("guid") or ""
    message_id = message_guid or str(msg.get("ROWID") or msg.get("id") or "")

    # --- Timestamp ---
    raw_ts = msg.get("dateCreated") or msg.get("date") or msg.get("timestamp") or 0
    if isinstance(raw_ts, (int, float)):
        # BlueBubbles returns ms if > 1e12, else seconds
        if raw_ts > 1e12:
            pass  # already ms
        elif raw_ts > 0:
            raw_ts = int(raw_ts * 1000)

    # --- Session key ---
    peer_id = chat_guid or sender
    kind = "group" if is_group else "direct"
    session_key = build_session_key(channel="imessage", kind=kind, peer_id=peer_id)

    return InboundMessage(
        body=text,
        raw_body=text,
        body_for_agent=text,
        command_body=text,
        session_key=session_key,
        channel="imessage",
        chat_type=chat_type,
        sender_id=sender,
        sender_name=sender_name,
        group_subject=group_name,
        message_id=message_id,
        reply_to_id=reply_to_id,
        reply_to_body=reply_to_body,
        media_urls=media_urls,
        media_types=media_types,
        provider="bluebubbles",
        originating_channel="imessage",
        originating_to=peer_id,
    )


# ── Target normalization ─────────────────────────────────────────────────

def normalize_imessage_target(raw: str) -> str:
    """Normalize an iMessage target identifier.

    Handles:
        - 'imessage:+1234567890' → '+1234567890'
        - 'imsg:user@icloud.com' → 'user@icloud.com'
        - 'chat_id:123' → 'chat_id:123'
        - 'chat_guid:xxx' → 'chat_guid:xxx'
        - '+1234567890' → '+1234567890'
        - 'user@icloud.com' → 'user@icloud.com'
    """
    target = raw.strip()

    for prefix in ("imessage:", "imsg:"):
        if target.lower().startswith(prefix):
            target = target[len(prefix):]
            break

    return target


# ── Helpers ───────────────────────────────────────────────────────────────

def _normalize_handle(handle: str) -> str:
    """Normalize a handle for comparison (lowercase, strip prefixes)."""
    h = handle.strip().lower()
    for prefix in ("imessage:", "imsg:", "bluebubbles:", "bb:"):
        if h.startswith(prefix):
            h = h[len(prefix):]
            break
    return h
