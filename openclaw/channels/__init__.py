"""Channels package — Messaging platform integrations.

Provides:
    - base: Core types (ChannelPlugin, InboundMessage, OutboundMessage, etc.)
    - adapters: Decomposed adapter protocols (~15 sub-adapter interfaces)
    - registry: Channel plugin registration and lifecycle management
    - auto_reply: Inbound message → agent → outbound reply pipeline
    - outbound: Centralized outbound delivery pipeline
    - mention_gating: Group mention gating logic
    - typing: Typing indicator lifecycle
    - ack_reactions: Delivery receipt reactions
    - message_queue: Per-session message debouncer
    - telegram/: Telegram channel integration
    - discord/: Discord channel integration
    - slack/: Slack channel integration
    - whatsapp/: WhatsApp channel integration (Meta Cloud API)
    - signal/: Signal channel integration (signal-cli REST API)
    - webchat/: WebChat internal channel (gateway-native)
"""

from openclaw.channels.base import (
    ChannelCapabilities,
    ChannelMeta,
    ChannelPlugin,
    ChannelState,
    ChannelStatus,
    ChatType,
    DeliveryResult,
    InboundMessage,
    OutboundMessage,
    INTERNAL_CHANNEL,
    WEBCHAT_CHANNEL,
)
from openclaw.channels.registry import (
    ChannelRegistry,
    get_channel_registry,
    normalize_channel_id,
)

__all__ = [
    "ChannelCapabilities",
    "ChannelMeta",
    "ChannelPlugin",
    "ChannelRegistry",
    "ChannelState",
    "ChannelStatus",
    "ChatType",
    "DeliveryResult",
    "InboundMessage",
    "OutboundMessage",
    "INTERNAL_CHANNEL",
    "WEBCHAT_CHANNEL",
    "get_channel_registry",
    "normalize_channel_id",
]
