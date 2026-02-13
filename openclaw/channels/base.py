"""
Channel Base Types: Abstract interfaces for messaging platform adapters
=========================================================================

Every messaging channel (Telegram, Discord, Slack, etc.) implements these
interfaces. This is the plugin contract — the "what must a channel do?" API.

The ChannelPlugin protocol references optional adapter interfaces defined
in adapters.py. A channel only implements the adapters it needs.

Reference:
    reference-repo/src/channels/plugins/types.plugin.ts  → ChannelPlugin
    reference-repo/src/channels/plugins/types.core.ts    → ChannelCapabilities
    reference-repo/src/channels/plugins/types.adapters.ts → all adapters
    reference-repo/src/auto-reply/templating.ts          → MsgContext
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable


# =============================================================================
# CORE TYPES
# =============================================================================

class ChatType(str, Enum):
    """Type of conversation."""
    DIRECT = "direct"
    GROUP = "group"
    CHANNEL = "channel"


@dataclass
class ChannelMeta:
    """Channel metadata for UI display and identification.

    Reference: ChannelMeta in types.core.ts
    """
    id: str
    label: str                     # e.g., "Telegram"
    blurb: str = ""                # one-liner description
    order: int = 99                # sorting order
    aliases: list[str] = field(default_factory=list)


@dataclass
class ChannelCapabilities:
    """What features this channel supports.

    Reference: ChannelCapabilities in types.core.ts
    """
    chat_types: list[ChatType] = field(default_factory=lambda: [ChatType.DIRECT])
    media: bool = False
    reactions: bool = False
    edit: bool = False
    unsend: bool = False
    reply: bool = False
    threads: bool = False
    polls: bool = False
    native_commands: bool = False
    block_streaming: bool = False


# =============================================================================
# MESSAGE CONTEXT — the inbound message representation
# =============================================================================

@dataclass
class InboundMessage:
    """A normalized inbound message from any channel.

    This is the Python equivalent of MsgContext from the reference.
    Every channel normalizes its raw message into this format before
    passing it to the auto-reply engine.

    Reference: MsgContext type (reference-repo/src/auto-reply/templating.ts)
    """
    # Content
    body: str                          # Processed message text (mentions stripped)
    raw_body: str = ""                 # Original unmodified text
    body_for_agent: str = ""           # Processed body optimized for LLM consumption
    command_body: str = ""             # Text for command parsing (mentions stripped)

    # Routing
    session_key: str = ""              # agent:<id>:<channel>:<kind>:<peer>
    channel: str = ""                  # Originating channel ID (e.g., "telegram")
    chat_type: ChatType = ChatType.DIRECT
    account_id: str = ""               # Channel account ID

    # Sender info
    sender_id: str = ""                # Unique sender identifier
    sender_name: str = ""              # Display name
    sender_username: str = ""          # @username if available
    sender_e164: str = ""              # Phone number (E.164) for WhatsApp/Signal

    # Group metadata
    group_subject: str = ""            # Group name/subject
    group_channel: str = ""            # Group channel/topic name
    group_space: str = ""              # Group space/workspace

    # Message metadata
    message_id: str = ""               # Channel-specific message ID
    thread_id: str = ""                # Thread/topic ID
    reply_to_id: str = ""              # Message being replied to
    reply_to_body: str = ""            # Text of the replied-to message
    was_mentioned: bool = False        # Was the bot @mentioned?
    is_command_authorized: bool = False  # Is sender authorized for commands?

    # Forwarded message metadata
    forwarded_from: str = ""           # Original sender ID of forwarded msg
    forwarded_from_name: str = ""      # Original sender name of forwarded msg

    # Media
    media_urls: list[str] = field(default_factory=list)
    media_types: list[str] = field(default_factory=list)   # MIME types
    media_paths: list[str] = field(default_factory=list)   # Local file paths
    attachments: list[dict[str, Any]] = field(default_factory=list)
    sticker: dict[str, Any] | None = None

    # Provider info
    provider: str = ""                 # "telegram", "discord", "slack", etc.
    originating_channel: str = ""      # Channel that originated the message
    originating_to: str = ""           # Where to send the reply

    # History (for group context — recent messages in the conversation)
    inbound_history: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class OutboundMessage:
    """A message to send to a channel.

    Reference: ReplyPayload in the reference
    """
    text: str = ""
    media_url: str = ""
    media_urls: list[str] = field(default_factory=list)
    media_types: list[str] = field(default_factory=list)
    reply_to_id: str = ""
    thread_id: str = ""
    channel_data: dict[str, Any] = field(default_factory=dict)
    is_error: bool = False
    buttons: list[dict[str, str]] = field(default_factory=list)


@dataclass
class DeliveryResult:
    """Result of delivering a message to a channel."""
    ok: bool = True
    message_id: str = ""
    error: str = ""


# =============================================================================
# CHANNEL PLUGIN INTERFACE
# =============================================================================

# Callback types
SendMessageFn = Callable[..., Awaitable[DeliveryResult]]
OnInboundMessageFn = Callable[[InboundMessage], Awaitable[None]]


@runtime_checkable
class ChannelPlugin(Protocol):
    """The interface every channel plugin must implement.

    Uses decomposed adapter pattern matching the TypeScript reference.
    Required members: id, meta, capabilities, start, stop, send,
                      is_configured, is_enabled.
    Optional adapters are accessed via properties that return None
    if not supported.

    Reference: ChannelPlugin in types.plugin.ts
    """

    @property
    def id(self) -> str:
        """Unique channel identifier (e.g., 'telegram', 'discord')."""
        ...

    @property
    def meta(self) -> ChannelMeta:
        """Channel metadata."""
        ...

    @property
    def capabilities(self) -> ChannelCapabilities:
        """What this channel supports."""
        ...

    async def start(self, on_message: OnInboundMessageFn) -> None:
        """Start the channel (connect, begin polling/listening).

        Args:
            on_message: Callback to invoke when an inbound message arrives.
                       The auto-reply engine provides this.
        """
        ...

    async def stop(self) -> None:
        """Stop the channel (disconnect, cleanup)."""
        ...

    async def send(self, to: str, message: OutboundMessage) -> DeliveryResult:
        """Send a message to a target on this channel.

        Args:
            to: Target identifier (chat ID, user ID, etc.)
            message: The outbound message to deliver
        """
        ...

    def is_configured(self) -> bool:
        """Check if this channel has valid configuration (tokens, etc.)."""
        ...

    def is_enabled(self) -> bool:
        """Check if this channel is enabled in config."""
        ...


# =============================================================================
# INTERNAL CHANNEL — for WebChat / gateway-native chat
# =============================================================================

INTERNAL_CHANNEL = "__internal__"
WEBCHAT_CHANNEL = "webchat"


# =============================================================================
# CHANNEL STATUS
# =============================================================================

class ChannelState(str, Enum):
    """Runtime state of a channel."""
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    ERROR = "error"
    DISABLED = "disabled"


@dataclass
class ChannelStatus:
    """Runtime status snapshot of a channel.

    Reference: ChannelAccountSnapshot in types.core.ts
    """
    channel_id: str
    state: ChannelState = ChannelState.STOPPED
    enabled: bool = False
    configured: bool = False
    connected: bool = False
    error: str = ""
    last_message_at: float = 0.0
    account_id: str = ""
