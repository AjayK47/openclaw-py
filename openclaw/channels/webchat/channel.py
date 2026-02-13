"""
WebChat Channel Plugin — Gateway-native internal chat
=======================================================

The WebChat channel is "virtual" — it doesn't connect to any external
messaging service. Messages come through the gateway WebSocket and
replies go back the same way.

This enables the Control UI web dashboard to have a chat interface
without requiring any external service setup.

Reference:
    reference-repo/src/web/webchat.ts
    reference-repo/src/channels/internal.ts
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Awaitable, Callable

from openclaw.channels.base import (
    ChannelCapabilities,
    ChannelMeta,
    ChatType,
    DeliveryResult,
    InboundMessage,
    OnInboundMessageFn,
    OutboundMessage,
    WEBCHAT_CHANNEL,
)
from openclaw.channels.adapters import (
    DeliveryMode,
    OutboundPayloadContext,
    TargetResolution,
)
from openclaw.session.key import build_session_key
from openclaw.infra import get_logger

log = get_logger("channels.webchat")

# Type for the gateway send callback
GatewaySendFn = Callable[[str, dict[str, Any]], Awaitable[None]]


# =============================================================================
# ADAPTER IMPLEMENTATIONS
# =============================================================================

class WebChatOutboundAdapter:
    """Outbound delivery for WebChat (via gateway WebSocket)."""

    def __init__(self, channel: WebChatChannel) -> None:
        self._channel = channel

    @property
    def delivery_mode(self) -> DeliveryMode:
        return DeliveryMode.GATEWAY

    @property
    def text_chunk_limit(self) -> int:
        return 0  # No limit — web UI handles rendering

    @property
    def chunker(self):
        return None  # No chunking needed

    async def send_text(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        return await self._channel._deliver_via_gateway(ctx)

    async def send_media(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        return await self._channel._deliver_via_gateway(ctx)

    async def send_payload(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        return await self._channel._deliver_via_gateway(ctx)

    def resolve_target(self, raw_target: str) -> TargetResolution:
        if not raw_target:
            return TargetResolution(ok=False, error="Empty target")
        return TargetResolution(ok=True, to=raw_target)


# =============================================================================
# MAIN CHANNEL CLASS
# =============================================================================

class WebChatChannel:
    """WebChat internal channel — messages flow through the gateway WebSocket.

    This channel doesn't connect to any external service. It provides:
    - A way for the Control UI to chat with the agent
    - Streaming support via WebSocket events
    - Session management with 'webchat' as the channel name

    Reference: reference-repo/src/web/webchat.ts
    """

    def __init__(self) -> None:
        self._on_message: OnInboundMessageFn | None = None
        self._gateway_send: GatewaySendFn | None = None
        self._started = False

        # Initialize adapters
        self._outbound_adapter = WebChatOutboundAdapter(self)

    # ── Protocol properties ────────────────────────────────────────

    @property
    def id(self) -> str:
        return WEBCHAT_CHANNEL

    @property
    def meta(self) -> ChannelMeta:
        return ChannelMeta(
            id=WEBCHAT_CHANNEL,
            label="WebChat",
            blurb="Chat via the Control UI",
            order=1,
            aliases=["web"],
        )

    @property
    def capabilities(self) -> ChannelCapabilities:
        return ChannelCapabilities(
            chat_types=[ChatType.DIRECT],
            media=True,  # Via upload
            reply=True,
        )

    # ── Adapter accessors ──────────────────────────────────────────

    @property
    def outbound(self) -> WebChatOutboundAdapter:
        return self._outbound_adapter

    @property
    def mentions(self):
        return None

    @property
    def groups(self):
        return None

    @property
    def typing(self):
        return None

    @property
    def actions(self):
        return None

    @property
    def messaging(self):
        return None

    @property
    def pairing(self):
        return None

    @property
    def config(self):
        return None

    @property
    def security(self):
        return None

    @property
    def threading(self):
        return None

    @property
    def heartbeat(self):
        return None

    @property
    def directory(self):
        return None

    @property
    def streaming(self):
        return None

    @property
    def gateway(self):
        return None

    # ── Configuration ──────────────────────────────────────────────

    def is_configured(self) -> bool:
        return True  # Always configured — it's internal

    def is_enabled(self) -> bool:
        return True  # Always enabled

    # ── Lifecycle ──────────────────────────────────────────────────

    async def start(self, on_message: OnInboundMessageFn) -> None:
        self._on_message = on_message
        self._started = True
        log.info("webchat_started")

    async def stop(self) -> None:
        self._started = False
        self._on_message = None
        log.info("webchat_stopped")

    def set_gateway_send(self, send_fn: GatewaySendFn) -> None:
        """Set the gateway send callback.

        Called by the gateway server during initialization to provide
        a way to send WebSocket messages back to connected clients.
        """
        self._gateway_send = send_fn

    # ── Outbound ───────────────────────────────────────────────────

    async def send(self, to: str, message: OutboundMessage) -> DeliveryResult:
        ctx = OutboundPayloadContext(
            target=to,
            message=message,
        )
        return await self._deliver_via_gateway(ctx)

    async def _deliver_via_gateway(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Deliver a message via the gateway WebSocket."""
        if not self._gateway_send:
            log.warn("webchat_no_gateway_send")
            return DeliveryResult(ok=False, error="Gateway send not configured")

        try:
            msg_id = str(uuid.uuid4())
            payload = {
                "type": "chat.reply",
                "data": {
                    "id": msg_id,
                    "text": ctx.message.text,
                    "media_url": ctx.message.media_url,
                    "media_urls": ctx.message.media_urls,
                    "is_error": ctx.message.is_error,
                    "buttons": ctx.message.buttons,
                    "channel_data": ctx.message.channel_data,
                },
            }

            await self._gateway_send(ctx.target, payload)
            return DeliveryResult(ok=True, message_id=msg_id)
        except Exception as e:
            log.error("webchat_deliver_error", target=ctx.target, error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    # ── Inbound: handle messages from the Control UI ───────────────

    async def handle_webchat_message(
        self,
        *,
        client_id: str,
        text: str,
        media_urls: list[str] | None = None,
        session_id: str = "",
    ) -> None:
        """Process an incoming WebChat message from the Control UI.

        Called by the gateway when a chat.send WS method is received.

        Args:
            client_id: The connected client's ID.
            text: Message text.
            media_urls: Optional media URLs.
            session_id: Optional specific session ID.
        """
        if not self._on_message:
            log.warn("webchat_no_message_handler")
            return

        session_key = build_session_key(
            channel=WEBCHAT_CHANNEL,
            kind="direct",
            peer_id=session_id or client_id,
        )

        inbound = InboundMessage(
            body=text,
            raw_body=text,
            body_for_agent=text,
            command_body=text,
            session_key=session_key,
            channel=WEBCHAT_CHANNEL,
            chat_type=ChatType.DIRECT,
            sender_id=client_id,
            sender_name="WebChat User",
            message_id=str(uuid.uuid4()),
            was_mentioned=True,  # Always "mentioned" in webchat
            is_command_authorized=True,  # WebChat users are always authorized
            media_urls=media_urls or [],
            provider=WEBCHAT_CHANNEL,
            originating_channel=WEBCHAT_CHANNEL,
            originating_to=client_id,
        )

        try:
            await self._on_message(inbound)
        except Exception as e:
            log.error("webchat_handle_error", error=str(e), client_id=client_id)
