"""
Channel Adapter Protocols: Decomposed sub-adapter interfaces
=============================================================

The reference TypeScript repo decomposes the ChannelPlugin into ~20
optional adapter interfaces. Each adapter handles a specific concern:
outbound delivery, security, group mention policies, threading, etc.

A channel only implements the adapters it needs. For example, Telegram
implements outbound + mentions + groups + typing + actions, while
WebChat only implements outbound.

Reference:
    reference-repo/src/channels/plugins/types.adapters.ts
    reference-repo/src/channels/plugins/types.plugin.ts
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable

from openclaw.channels.base import (
    ChatType,
    DeliveryResult,
    OutboundMessage,
)


# =============================================================================
# SHARED TYPES USED BY ADAPTERS
# =============================================================================

class DeliveryMode(str, Enum):
    """How outbound messages are delivered for this channel."""
    DIRECT = "direct"       # Adapter calls API directly (Telegram, Discord, Slack)
    GATEWAY = "gateway"     # Messages route through gateway (WhatsApp Web bridge)
    HYBRID = "hybrid"       # Can do both depending on context


class DmPolicy(str, Enum):
    """DM access policy for a channel."""
    OPEN = "open"           # Anyone can DM the bot
    PAIRING = "pairing"     # Requires pairing approval
    ALLOWLIST = "allowlist"  # Only allowlisted users


class ReplyToMode(str, Enum):
    """How the bot should reply in threads/conversations."""
    FIRST = "first"     # Reply to the first message only
    ALL = "all"         # Reply to every message
    OFF = "off"         # Don't use reply-to


class AckReactionScope(str, Enum):
    """When to send ack reactions (delivery receipts)."""
    ALL = "all"
    DIRECT = "direct"
    GROUP_ALL = "group-all"
    GROUP_MENTIONS = "group-mentions"
    OFF = "off"


@dataclass
class DmPolicyResult:
    """Result of resolving DM access policy for a channel account.

    Reference: ChannelSecurityDmPolicy in types.adapters.ts
    """
    policy: DmPolicy = DmPolicy.PAIRING
    allow_from: list[str] = field(default_factory=list)
    approve_hint: str = ""  # CLI hint for approving pairing


@dataclass
class OutboundPayloadContext:
    """Context passed to outbound adapters when delivering a message.

    Reference: ChannelOutboundPayloadContext in types.adapters.ts
    """
    target: str                         # Resolved target ID
    message: OutboundMessage            # The message to deliver
    session_key: str = ""
    account_id: str = ""
    reply_to_id: str = ""
    thread_id: str = ""


@dataclass
class OutboundDeliveryResult:
    """Result of an outbound delivery attempt.

    Reference: OutboundDeliveryResult in types.adapters.ts
    """
    ok: bool = True
    message_id: str = ""
    error: str = ""
    channel_id: str = ""


@dataclass
class TargetResolution:
    """Result of resolving an outbound target ID.

    Reference: ChannelOutboundAdapter.resolveTarget return type
    """
    ok: bool = True
    to: str = ""
    error: str = ""


@dataclass
class CoalesceDefaults:
    """Streaming coalesce defaults for block streaming.

    Reference: ChannelStreamingAdapter in types.adapters.ts
    """
    max_chars: int = 1500
    idle_ms: int = 1000


# Type alias for chunker functions
ChunkerFn = Callable[[str, int], list[str]]


# =============================================================================
# ADAPTER PROTOCOLS
# =============================================================================

@runtime_checkable
class ChannelConfigAdapter(Protocol):
    """Manages channel account configuration.

    Reference: ChannelConfigAdapter in types.adapters.ts
    """

    def list_accounts(self) -> list[dict[str, Any]]:
        """List all configured accounts for this channel."""
        ...

    def resolve_account(self, account_id: str) -> dict[str, Any] | None:
        """Resolve an account by its ID."""
        ...

    def is_enabled(self, account_id: str = "") -> bool:
        """Check if an account (or the channel) is enabled."""
        ...

    def describe(self) -> str:
        """Human-readable description of the channel config state."""
        ...


@runtime_checkable
class ChannelOutboundAdapter(Protocol):
    """Handles outbound message delivery for a channel.

    Reference: ChannelOutboundAdapter in types.adapters.ts
    """

    @property
    def delivery_mode(self) -> DeliveryMode:
        """How this channel delivers messages."""
        ...

    @property
    def text_chunk_limit(self) -> int:
        """Maximum text length per message."""
        ...

    @property
    def chunker(self) -> ChunkerFn | None:
        """Text chunking function, or None for no chunking."""
        ...

    async def send_text(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Send a text message."""
        ...

    async def send_media(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Send a media message (photo, document, audio, etc.)."""
        ...

    async def send_payload(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Send a rich payload (buttons, cards, polls, etc.)."""
        ...

    def resolve_target(self, raw_target: str) -> TargetResolution:
        """Normalize and validate a target ID for this channel."""
        ...


@runtime_checkable
class ChannelSecurityAdapter(Protocol):
    """Manages DM access control for a channel.

    Reference: ChannelSecurityAdapter in types.adapters.ts
    """

    def resolve_dm_policy(self, account_id: str = "") -> DmPolicyResult:
        """Resolve the DM policy for an account."""
        ...

    def get_security_warnings(self, account_id: str = "") -> list[str]:
        """Get any security warnings for the channel setup."""
        ...


@runtime_checkable
class ChannelGroupsAdapter(Protocol):
    """Manages group-specific settings for a channel.

    Reference: ChannelGroupAdapter in types.adapters.ts
    """

    def resolve_require_mention(
        self,
        group_id: str,
        *,
        topic_id: str = "",
        account_id: str = "",
    ) -> bool:
        """Whether @mention is required for a specific group/topic."""
        ...

    def resolve_tool_policy(
        self,
        group_id: str,
        *,
        account_id: str = "",
    ) -> dict[str, Any] | None:
        """Get tool policy overrides for a specific group."""
        ...


@runtime_checkable
class ChannelMentionAdapter(Protocol):
    """Handles @mention detection and stripping for a channel.

    Reference: ChannelMentionAdapter in types.adapters.ts
    """

    @property
    def strip_patterns(self) -> list[str]:
        """Regex patterns to strip from message body (e.g., bot mention).

        Each pattern is a regex string that will be removed from the body.
        """
        ...

    def was_mentioned(self, text: str, entities: Any = None) -> bool:
        """Check if the bot was mentioned in the message."""
        ...


@runtime_checkable
class ChannelThreadingAdapter(Protocol):
    """Manages thread/reply behavior for a channel.

    Reference: ChannelThreadingAdapter in types.adapters.ts
    """

    def resolve_reply_to_mode(
        self,
        *,
        chat_type: ChatType = ChatType.DIRECT,
        group_id: str = "",
        account_id: str = "",
    ) -> ReplyToMode:
        """Resolve how the bot should reply in this context."""
        ...

    def build_tool_context(
        self,
        *,
        thread_id: str = "",
        channel_id: str = "",
    ) -> dict[str, Any]:
        """Build context for tools that need thread awareness."""
        ...


@runtime_checkable
class ChannelMessagingAdapter(Protocol):
    """Handles target normalization and ID detection for a channel.

    Reference: ChannelMessagingAdapter in types.adapters.ts
    """

    def normalize_target(self, raw: str) -> str:
        """Normalize a target identifier to canonical form.

        E.g., strip 'telegram:' prefix, lowercase, normalize phone numbers.
        """
        ...

    def looks_like_id(self, value: str) -> bool:
        """Check if a value looks like a valid ID for this channel."""
        ...


@runtime_checkable
class ChannelActionsAdapter(Protocol):
    """Channel-specific message actions (react, edit, delete, pin).

    Reference: ChannelMessageActionAdapter in types.adapters.ts
    """

    async def react(
        self,
        target: str,
        message_id: str,
        emoji: str,
        *,
        account_id: str = "",
    ) -> bool:
        """Add a reaction to a message."""
        ...

    async def remove_reaction(
        self,
        target: str,
        message_id: str,
        emoji: str,
        *,
        account_id: str = "",
    ) -> bool:
        """Remove a reaction from a message."""
        ...

    async def edit_message(
        self,
        target: str,
        message_id: str,
        new_text: str,
        *,
        account_id: str = "",
    ) -> bool:
        """Edit a sent message."""
        ...

    async def delete_message(
        self,
        target: str,
        message_id: str,
        *,
        account_id: str = "",
    ) -> bool:
        """Delete a sent message."""
        ...

    async def pin_message(
        self,
        target: str,
        message_id: str,
        *,
        account_id: str = "",
    ) -> bool:
        """Pin a message in a chat."""
        ...

    async def unpin_message(
        self,
        target: str,
        message_id: str,
        *,
        account_id: str = "",
    ) -> bool:
        """Unpin a message in a chat."""
        ...


@runtime_checkable
class ChannelTypingAdapter(Protocol):
    """Manages typing indicators for a channel.

    Reference: TypingCallbacks in typing.ts
    """

    async def send_typing(
        self,
        target: str,
        *,
        account_id: str = "",
    ) -> None:
        """Send a typing indicator to a chat."""
        ...

    async def stop_typing(
        self,
        target: str,
        *,
        account_id: str = "",
    ) -> None:
        """Stop the typing indicator (if supported)."""
        ...


@runtime_checkable
class ChannelHeartbeatAdapter(Protocol):
    """Checks channel readiness and health.

    Reference: ChannelHeartbeatAdapter in types.adapters.ts
    """

    async def check_readiness(self, account_id: str = "") -> bool:
        """Check if the channel account is ready to send/receive."""
        ...

    def resolve_heartbeat_recipient(self, account_id: str = "") -> str | None:
        """Resolve a recipient for heartbeat/keepalive messages."""
        ...


@runtime_checkable
class ChannelDirectoryAdapter(Protocol):
    """Provides peer/group directory lookups for a channel.

    Reference: ChannelDirectoryAdapter in types.adapters.ts
    """

    async def list_peers(
        self,
        *,
        account_id: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List known peers (users/contacts) for this channel."""
        ...

    async def list_groups(
        self,
        *,
        account_id: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List known groups for this channel."""
        ...

    async def list_group_members(
        self,
        group_id: str,
        *,
        account_id: str = "",
    ) -> list[dict[str, Any]]:
        """List members of a group."""
        ...


@runtime_checkable
class ChannelStreamingAdapter(Protocol):
    """Configures streaming/coalesce behavior for a channel.

    Reference: ChannelStreamingAdapter in types.adapters.ts
    """

    @property
    def coalesce_defaults(self) -> CoalesceDefaults:
        """Default coalesce settings for block streaming."""
        ...


@runtime_checkable
class ChannelPairingAdapter(Protocol):
    """Handles allowlist entry normalization for pairing flow.

    Reference: ChannelPairingAdapter in types.adapters.ts
    """

    def normalize_allowlist_entry(self, entry: str) -> str:
        """Normalize an allowlist entry for this channel.

        E.g., strip 'telegram:' prefix, normalize phone number format.
        """
        ...


@runtime_checkable
class ChannelGatewayAdapter(Protocol):
    """Per-account lifecycle management through the gateway.

    Reference: ChannelGatewayAdapter in types.adapters.ts
    """

    async def start_monitor(
        self,
        account_id: str = "",
        on_message: Callable[..., Awaitable[None]] | None = None,
    ) -> None:
        """Start monitoring for an account (connect, begin polling/listening)."""
        ...

    async def stop_monitor(self, account_id: str = "") -> None:
        """Stop monitoring for an account."""
        ...
