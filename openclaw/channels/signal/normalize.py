"""
Signal Message Normalizer: signal-cli events → InboundMessage
===============================================================

Handles both SSE event payloads and REST envelope payloads.

Reference:
    reference-repo/src/signal/monitor/event-handler.ts
    reference-repo/src/signal/monitor/event-handler.types.ts
"""

from __future__ import annotations

import re
from typing import Any

from openclaw.channels.base import ChatType, InboundMessage
from openclaw.session.key import build_session_key


def normalize_signal_event(
    envelope: dict[str, Any],
    *,
    self_number: str = "",
    allow_from: list[str] | None = None,
    group_policy: str = "open",
) -> InboundMessage | None:
    """Normalize a signal-cli envelope into an InboundMessage.

    Args:
        envelope: A signal-cli JSON envelope (from SSE or REST).
        self_number: Our own phone number (skip own messages).
        allow_from: Optional allowlist of phone numbers / UUIDs.
        group_policy: Group access policy ("open", "allowlist", "disabled").

    Returns:
        InboundMessage or None if the event should be skipped.
    """
    # --- Skip sync messages (our own echoes) ---
    if envelope.get("syncMessage"):
        return None

    # --- Extract sender info ---
    source_number = envelope.get("sourceNumber") or envelope.get("source") or ""
    source_uuid = envelope.get("sourceUuid") or ""
    source_name = envelope.get("sourceName") or ""

    # Skip own messages
    if self_number and source_number == self_number:
        return None

    # Sender ID: prefer phone, fallback to UUID
    sender_id = source_number or source_uuid
    if not sender_id:
        return None

    # --- Extract data message (support edited messages too) ---
    data_msg = envelope.get("dataMessage")
    edit_msg = envelope.get("editMessage")
    if edit_msg and isinstance(edit_msg, dict):
        data_msg = edit_msg.get("dataMessage") or data_msg

    if not data_msg:
        # Check for reaction-only events
        reaction_msg = envelope.get("reactionMessage")
        if reaction_msg:
            return _normalize_reaction_event(envelope, reaction_msg, sender_id, source_name)
        return None

    # --- Extract body text ---
    body = data_msg.get("message") or ""

    # --- Group detection ---
    group_info = data_msg.get("groupInfo")
    chat_type = ChatType.DIRECT
    group_id = ""
    group_subject = ""

    if group_info and isinstance(group_info, dict):
        gid = group_info.get("groupId") or ""
        if gid:
            chat_type = ChatType.GROUP
            group_id = gid
            group_subject = group_info.get("groupName") or group_info.get("name") or ""

    # --- Group policy enforcement ---
    if chat_type == ChatType.GROUP and group_policy == "disabled":
        return None

    # --- Allow-from enforcement ---
    if allow_from is not None and len(allow_from) > 0 and "*" not in allow_from:
        normalized_allow = set()
        for entry in allow_from:
            clean = entry.strip()
            for prefix in ("signal:", "sig:"):
                if clean.lower().startswith(prefix):
                    clean = clean[len(prefix):]
                    break
            normalized_allow.add(clean.lower())

        sender_lower = sender_id.lower()
        uuid_lower = source_uuid.lower()
        if sender_lower not in normalized_allow and uuid_lower not in normalized_allow:
            return None

    # --- Media / attachments ---
    media_urls: list[str] = []
    media_types: list[str] = []
    for attachment in data_msg.get("attachments") or []:
        if not isinstance(attachment, dict):
            continue
        att_id = attachment.get("id")
        if att_id:
            media_urls.append(f"signal-attachment://{att_id}")
            media_types.append(attachment.get("contentType") or "application/octet-stream")

    # Media placeholder for body
    if not body and media_urls:
        if media_types:
            kind = media_types[0].split("/")[0]
            body = f"<media:{kind}>"
        else:
            body = "<media:attachment>"

    # --- Quote (reply-to) ---
    reply_to_id = ""
    reply_to_body = ""
    quote = data_msg.get("quote")
    if quote and isinstance(quote, dict):
        reply_to_body = quote.get("text") or ""
        # Signal quotes don't have a message_id, but have an author + timestamp
        quote_ts = quote.get("id")
        if quote_ts:
            reply_to_id = str(quote_ts)

    # --- Mention detection (for group gating) ---
    was_mentioned = False
    mentions = data_msg.get("mentions") or []
    if mentions and self_number:
        for m in mentions:
            if isinstance(m, dict):
                if m.get("number") == self_number or m.get("uuid") == source_uuid:
                    was_mentioned = True
                    break

    # --- Reaction embedded in data message ---
    reaction = data_msg.get("reaction")
    if reaction and isinstance(reaction, dict) and not body:
        # This is a reaction, not a regular message
        return _normalize_reaction_event(envelope, reaction, sender_id, source_name)

    if not body and not media_urls:
        return None

    # --- Message ID & timestamp ---
    timestamp = envelope.get("timestamp") or data_msg.get("timestamp") or 0
    message_id = str(timestamp) if timestamp else ""

    # --- Session key ---
    peer_id = group_id if chat_type == ChatType.GROUP else sender_id
    kind = "direct" if chat_type == ChatType.DIRECT else "group"
    session_key = build_session_key(channel="signal", kind=kind, peer_id=peer_id)

    return InboundMessage(
        body=body,
        raw_body=body,
        body_for_agent=body,
        command_body=body,
        session_key=session_key,
        channel="signal",
        chat_type=chat_type,
        sender_id=sender_id,
        sender_name=source_name,
        sender_e164=source_number,
        group_subject=group_subject,
        message_id=message_id,
        reply_to_id=reply_to_id,
        reply_to_body=reply_to_body,
        was_mentioned=was_mentioned,
        media_urls=media_urls,
        media_types=media_types,
        provider="signal",
        originating_channel="signal",
        originating_to=peer_id,
    )


def _normalize_reaction_event(
    envelope: dict[str, Any],
    reaction: dict[str, Any],
    sender_id: str,
    sender_name: str,
) -> InboundMessage | None:
    """Normalize a reaction event as a system message.

    Reactions are converted to a text message describing the reaction
    so the agent can be aware of them.
    """
    emoji = reaction.get("emoji") or ""
    is_remove = reaction.get("isRemove", False)
    target_ts = reaction.get("targetSentTimestamp") or reaction.get("targetTimestamp") or ""

    if not emoji or is_remove:
        return None  # Skip reaction removals

    body = f"[Reacted with {emoji} to message {target_ts}]"

    timestamp = envelope.get("timestamp") or 0
    session_key = build_session_key(channel="signal", kind="direct", peer_id=sender_id)

    return InboundMessage(
        body=body,
        raw_body=body,
        body_for_agent=body,
        command_body=body,
        session_key=session_key,
        channel="signal",
        chat_type=ChatType.DIRECT,
        sender_id=sender_id,
        sender_name=sender_name,
        message_id=str(timestamp) if timestamp else "",
        provider="signal",
        originating_channel="signal",
        originating_to=sender_id,
    )


def normalize_signal_target(raw: str) -> str:
    """Normalize a Signal target identifier.

    Handles:
        - '+1234567890' → '+1234567890'
        - 'signal:+1234567890' → '+1234567890'
        - 'sig:+1234567890' → '+1234567890'
        - 'group:BASE64ID' → 'group:BASE64ID'
        - 'username:user.01' → 'username:user.01'
    """
    target = raw.strip()

    for prefix in ("signal:", "sig:"):
        if target.lower().startswith(prefix):
            target = target[len(prefix):]
            break

    return target
