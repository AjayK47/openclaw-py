"""
Mention Gating: Controls when the bot responds in group chats
===============================================================

In group chats, the bot typically should only respond when @mentioned.
This module implements the gating logic from the reference.

Logic:
    - If require_mention is True AND the channel can detect mentions
      AND the bot was NOT mentioned → skip the message
    - DMs have implicit mention (always respond)
    - Authorized commands bypass mention requirement

Reference:
    reference-repo/src/channels/mention-gating.ts
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from openclaw.channels.base import ChatType, InboundMessage


@dataclass
class MentionGateParams:
    """Parameters for mention gating decision.

    Reference: MentionGateParams in mention-gating.ts
    """
    require_mention: bool           # Is mention required for this group?
    can_detect_mention: bool        # Can the channel detect @mentions?
    was_mentioned: bool             # Was the bot @mentioned in this message?
    implicit_mention: bool = False  # DMs are implicit mentions
    should_bypass_mention: bool = False  # Authorized commands bypass mention


@dataclass
class MentionGateResult:
    """Result of mention gating check.

    Reference: MentionGateResult in mention-gating.ts
    """
    effective_was_mentioned: bool   # After applying implicit + bypass rules
    should_skip: bool               # Should this message be skipped?


def resolve_mention_gating(params: MentionGateParams) -> MentionGateResult:
    """Core mention gating logic.

    Returns whether the message should be skipped based on mention rules.

    Reference: resolveMentionGating() in mention-gating.ts
    """
    implicit = params.implicit_mention
    bypass = params.should_bypass_mention
    effective_was_mentioned = params.was_mentioned or implicit or bypass
    should_skip = (
        params.require_mention
        and params.can_detect_mention
        and not effective_was_mentioned
    )
    return MentionGateResult(
        effective_was_mentioned=effective_was_mentioned,
        should_skip=should_skip,
    )


def resolve_mention_gating_with_bypass(
    params: MentionGateParams,
    *,
    is_authorized_command: bool = False,
) -> MentionGateResult:
    """Mention gating with command bypass.

    In groups, if the user sends an authorized control command without
    mentioning the bot, should_bypass_mention is set to True.

    Reference: resolveMentionGatingWithBypass() in mention-gating.ts
    """
    if is_authorized_command and not params.was_mentioned:
        params.should_bypass_mention = True
    return resolve_mention_gating(params)


def should_gate_message(
    msg: InboundMessage,
    *,
    require_mention: bool = True,
    can_detect_mention: bool = True,
) -> bool:
    """Convenience function: should this inbound message be gated (skipped)?

    Args:
        msg: The inbound message to check.
        require_mention: Whether mention is required for this group.
        can_detect_mention: Whether the channel can detect mentions.

    Returns:
        True if the message should be SKIPPED, False if it should be processed.
    """
    # DMs are never gated
    if msg.chat_type == ChatType.DIRECT:
        return False

    result = resolve_mention_gating(MentionGateParams(
        require_mention=require_mention,
        can_detect_mention=can_detect_mention,
        was_mentioned=msg.was_mentioned,
        implicit_mention=(msg.chat_type == ChatType.DIRECT),
        should_bypass_mention=msg.is_command_authorized,
    ))
    return result.should_skip


def strip_mention_patterns(text: str, patterns: list[str]) -> str:
    """Remove mention patterns from message text.

    Args:
        text: The message text to clean.
        patterns: List of regex patterns to remove.

    Returns:
        Text with mention patterns removed and whitespace normalized.

    Reference: ChannelMentionAdapter.stripPatterns usage
    """
    result = text
    for pattern in patterns:
        result = re.sub(pattern, "", result, flags=re.IGNORECASE)
    # Normalize whitespace
    return " ".join(result.split()).strip()
