"""WebChat internal channel for gateway-native chat.

Provides:
    - WebChatChannel: Virtual channel that routes through the gateway WebSocket.
    - No external service dependency — messages flow through the gateway.
"""

from openclaw.channels.webchat.channel import WebChatChannel

__all__ = ["WebChatChannel"]
