"""
Outbound Delivery Pipeline: Channel-agnostic message delivery
===============================================================

Centralizes outbound message delivery across all channels. Instead of
each caller knowing how to send to Telegram vs. Discord vs. Slack,
they call this pipeline which:

1. Resolves the channel plugin from the registry
2. Normalizes the target via the channel's messaging adapter
3. Chunks text via the channel's outbound adapter chunker
4. Routes to send_text, send_media, or send_payload as appropriate
5. Collects and returns delivery results

Reference:
    reference-repo/src/infra/outbound/deliver.ts → deliverOutboundPayloads()
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from openclaw.channels.base import DeliveryResult, OutboundMessage
from openclaw.channels.adapters import OutboundPayloadContext
from openclaw.infra import get_logger

if TYPE_CHECKING:
    from openclaw.channels.registry import ChannelRegistry

log = get_logger("outbound")


class OutboundDeliveryPipeline:
    """Channel-agnostic outbound delivery.

    Usage:
        pipeline = OutboundDeliveryPipeline(channel_registry)
        results = await pipeline.deliver(
            channel_id="telegram",
            target="123456",
            payloads=[OutboundMessage(text="Hello!")],
        )

    Reference: deliverOutboundPayloads() in deliver.ts
    """

    def __init__(self, registry: ChannelRegistry) -> None:
        self._registry = registry

    async def deliver(
        self,
        channel_id: str,
        target: str,
        payloads: list[OutboundMessage],
        *,
        session_key: str = "",
        reply_to_id: str = "",
        thread_id: str = "",
    ) -> list[DeliveryResult]:
        """Deliver one or more outbound payloads to a channel.

        Args:
            channel_id: The channel to deliver to (e.g., "telegram").
            target: Target identifier (chat ID, user ID, etc.).
            payloads: List of outbound messages to send.
            session_key: Session key for logging/context.
            reply_to_id: Message ID to reply to (first message only).
            thread_id: Thread/topic ID for threaded channels.

        Returns:
            List of DeliveryResult, one per payload sent.
        """
        plugin = self._registry.get(channel_id)
        if plugin is None:
            log.error("outbound_channel_not_found", channel_id=channel_id)
            return [DeliveryResult(ok=False, error=f"Channel '{channel_id}' not found")]

        # Resolve target via messaging adapter if available
        resolved_target = target
        if hasattr(plugin, "messaging") and plugin.messaging is not None:
            resolved_target = plugin.messaging.normalize_target(target)

        results: list[DeliveryResult] = []

        for i, payload in enumerate(payloads):
            # Only reply-to the first message
            current_reply_to = reply_to_id if i == 0 else ""

            result = await self._deliver_single(
                plugin=plugin,
                channel_id=channel_id,
                target=resolved_target,
                payload=payload,
                reply_to_id=current_reply_to,
                thread_id=thread_id,
                session_key=session_key,
            )
            results.append(result)

        log.info(
            "outbound_delivered",
            channel_id=channel_id,
            target=target,
            payload_count=len(payloads),
            success_count=sum(1 for r in results if r.ok),
            session_key=session_key,
        )

        return results

    async def _deliver_single(
        self,
        *,
        plugin: object,
        channel_id: str,
        target: str,
        payload: OutboundMessage,
        reply_to_id: str = "",
        thread_id: str = "",
        session_key: str = "",
    ) -> DeliveryResult:
        """Deliver a single outbound payload.

        Routing logic:
        1. If payload has channel_data + plugin has outbound.send_payload → use payload sender
        2. If payload has media_url/media_urls → use outbound.send_media
        3. Otherwise → use outbound.send_text (with chunking)
        """
        # Build the outbound context
        ctx = OutboundPayloadContext(
            target=target,
            message=payload,
            session_key=session_key,
            reply_to_id=reply_to_id,
            thread_id=thread_id,
        )

        # Check if we have a proper outbound adapter
        outbound = getattr(plugin, "outbound", None)

        if outbound is not None:
            # Route based on payload content
            if (payload.channel_data or payload.buttons) and hasattr(outbound, "send_payload"):
                return await outbound.send_payload(ctx)
            elif (payload.media_url or payload.media_urls) and hasattr(outbound, "send_media"):
                return await outbound.send_media(ctx)
            elif hasattr(outbound, "send_text"):
                return await outbound.send_text(ctx)

        # Fallback: use the plugin's generic send() method
        try:
            return await plugin.send(target, payload)
        except Exception as e:
            log.error(
                "outbound_send_error",
                channel_id=channel_id,
                target=target,
                error=str(e),
            )
            return DeliveryResult(ok=False, error=str(e))

    async def deliver_simple(
        self,
        channel_id: str,
        target: str,
        text: str,
        *,
        is_error: bool = False,
        session_key: str = "",
    ) -> DeliveryResult:
        """Convenience method: deliver a simple text message.

        Args:
            channel_id: Channel to deliver to.
            target: Target identifier.
            text: Text to send.
            is_error: Whether this is an error message.
            session_key: Session key for context.

        Returns:
            Single DeliveryResult.
        """
        payload = OutboundMessage(text=text, is_error=is_error)
        results = await self.deliver(
            channel_id=channel_id,
            target=target,
            payloads=[payload],
            session_key=session_key,
        )
        return results[0] if results else DeliveryResult(ok=False, error="No results")
