"""
WhatsApp Channel Plugin — Baileys Bridge integration
=======================================================

Uses the WhatsApp Baileys bridge sidecar for personal WhatsApp accounts,
matching the reference-repo's Baileys-based implementation.

Inbound:  SSE stream from bridge (GET /api/events)
Outbound: REST API to bridge (POST /api/send)

Also supports Meta Cloud API for business accounts (legacy).

Reference:
    reference-repo/src/web/inbound/monitor.ts
    reference-repo/src/web/outbound.ts
    sidecar/whatsapp-bridge/index.js
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from openclaw.channels.base import (
    ChannelCapabilities,
    ChannelMeta,
    ChatType,
    DeliveryResult,
    InboundMessage,
    OnInboundMessageFn,
    OutboundMessage,
)
from openclaw.channels.adapters import (
    DeliveryMode,
    OutboundPayloadContext,
    TargetResolution,
)
from openclaw.channels.whatsapp.api import (
    BridgeSseEvent,
    WhatsAppBridgeClient,
    run_bridge_sse_loop,
)
from openclaw.channels.whatsapp.normalize import (
    normalize_whatsapp_event,
    normalize_whatsapp_target,
)
from openclaw.config.schema import OpenClawConfig
from openclaw.config.io import load_config
from openclaw.infra import get_logger

log = get_logger("channels.whatsapp")


# =============================================================================
# ADAPTER IMPLEMENTATIONS
# =============================================================================

class WhatsAppOutboundAdapter:
    """Outbound adapter using Baileys bridge.

    Reference: sendMessageWhatsApp() in outbound.ts
    """

    def __init__(self, channel: WhatsAppChannel) -> None:
        self._channel = channel

    @property
    def delivery_mode(self) -> DeliveryMode:
        return DeliveryMode.DIRECT

    @property
    def text_chunk_limit(self) -> int:
        return 4096  # WhatsApp text limit

    async def send_text(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        api = self._channel._api
        if not api:
            return DeliveryResult(ok=False, error="WhatsApp bridge not started")

        try:
            jid = self._resolve_jid(ctx.target)
            log.info("whatsapp_sending_text", target=ctx.target, jid=jid, text_len=len(ctx.message.text or ""))
            result = await api.send_text(jid, ctx.message.text)
            msg_id = result.get("id", "")
            log.info("whatsapp_send_text_result", jid=jid, msg_id=msg_id, result=result)
            return DeliveryResult(ok=True, message_id=msg_id)
        except Exception as e:
            log.error("whatsapp_send_text_error", error=str(e), target=ctx.target)
            return DeliveryResult(ok=False, error=str(e))

    async def send_media(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        api = self._channel._api
        if not api:
            return DeliveryResult(ok=False, error="WhatsApp bridge not started")

        try:
            jid = self._resolve_jid(ctx.target)
            media_url = ctx.message.media_url or (
                ctx.message.media_urls[0] if ctx.message.media_urls else ""
            )
            if not media_url:
                return DeliveryResult(ok=False, error="No media URL")

            result = await api.send_media_from_url(
                jid, media_url, caption=ctx.message.text,
            )
            msg_id = result.get("id", "")
            return DeliveryResult(ok=True, message_id=msg_id)
        except Exception as e:
            log.error("whatsapp_send_media_error", error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_payload(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """WhatsApp doesn't have inline buttons for personal — fallback to text."""
        return await self.send_text(ctx)

    def resolve_target(self, raw: str) -> TargetResolution:
        normalized = normalize_whatsapp_target(raw)
        if not normalized:
            return TargetResolution(ok=False, error="Empty target")
        return TargetResolution(ok=True, to=normalized)

    def _resolve_jid(self, target: str) -> str:
        """Convert a target to a WhatsApp JID.
        
        Handles:
          - Full JIDs: 12345@s.whatsapp.net, 12345@lid, 12345@g.us → passthrough
          - Phone numbers: +917095389610 → 917095389610@s.whatsapp.net
        """
        if "@" in target:
            return target  # Already a JID (s.whatsapp.net, lid, or g.us)
        # Phone number → JID
        phone = target.lstrip("+").replace("-", "").replace(" ", "")
        return f"{phone}@s.whatsapp.net"


class WhatsAppTypingAdapter:
    """Typing via bridge composing presence."""

    def __init__(self, channel: WhatsAppChannel) -> None:
        self._channel = channel

    async def send_typing(self, target: str, *, account_id: str = "") -> None:
        api = self._channel._api
        if not api:
            return
        try:
            jid = self._channel._outbound._resolve_jid(target)
            await api.send_typing(jid)
        except Exception as e:
            log.debug("whatsapp_typing_error", error=str(e))

    async def stop_typing(self, target: str, *, account_id: str = "") -> None:
        api = self._channel._api
        if not api:
            return
        try:
            jid = self._channel._outbound._resolve_jid(target)
            await api.send_typing(jid, stop=True)
        except Exception as e:
            log.debug("whatsapp_stop_typing_error", error=str(e))


class WhatsAppActionsAdapter:
    """Reactions via bridge."""

    def __init__(self, channel: WhatsAppChannel) -> None:
        self._channel = channel

    async def react(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        api = self._channel._api
        if not api:
            return False
        try:
            jid = self._channel._outbound._resolve_jid(target)
            await api.send_reaction(jid, message_id, emoji)
            return True
        except Exception as e:
            log.debug("whatsapp_react_error", error=str(e))
            return False

    async def remove_reaction(
        self, target: str, message_id: str, emoji: str = "", *, account_id: str = "",
    ) -> bool:
        api = self._channel._api
        if not api:
            return False
        try:
            jid = self._channel._outbound._resolve_jid(target)
            await api.remove_reaction(jid, message_id)
            return True
        except Exception as e:
            log.debug("whatsapp_remove_react_error", error=str(e))
            return False

    async def send_read_receipt(self, target: str, message_id: str) -> bool:
        api = self._channel._api
        if not api:
            return False
        try:
            jid = self._channel._outbound._resolve_jid(target)
            return await api.send_read_receipt(jid, message_id)
        except Exception:
            return False

    async def edit_message(self, target: str, message_id: str, new_text: str, **kw: Any) -> bool:
        return False

    async def delete_message(self, target: str, message_id: str, **kw: Any) -> bool:
        return False

    async def pin_message(self, target: str, message_id: str, **kw: Any) -> bool:
        return False

    async def unpin_message(self, target: str, message_id: str, **kw: Any) -> bool:
        return False


class WhatsAppMessagingAdapter:
    def normalize_target(self, raw: str) -> str:
        return normalize_whatsapp_target(raw)

    def looks_like_id(self, value: str) -> bool:
        return bool(re.match(r"^\+?\d+$", value)) or "@" in value


class WhatsAppPairingAdapter:
    def normalize_allowlist_entry(self, entry: str) -> str:
        normalized = entry.strip()
        for prefix in ("whatsapp:", "wa:"):
            if normalized.lower().startswith(prefix):
                normalized = normalized[len(prefix):]
                break
        return normalized.lstrip("+").replace("-", "").replace(" ", "")


# =============================================================================
# MAIN CHANNEL CLASS
# =============================================================================

class WhatsAppChannel:
    """WhatsApp channel using Baileys bridge sidecar.

    Features:
        - Full WhatsApp Web support via Baileys
        - QR code login flow
        - SSE real-time inbound streaming
        - All media types (image, video, audio, voice, document)
        - Polls
        - Reactions (send/receive)
        - Typing indicators + read receipts
        - Group support with metadata
        - Allow-from enforcement

    Reference:
        reference-repo/extensions/whatsapp/src/channel.ts
        reference-repo/src/web/
    """

    def __init__(self, config: OpenClawConfig | None = None) -> None:
        self._config = config or load_config()
        self._api: WhatsAppBridgeClient | None = None
        self._on_message: OnInboundMessageFn | None = None
        self._sse_task: asyncio.Task | None = None
        self._abort_event: asyncio.Event = asyncio.Event()
        self._stopped = False
        self._effective_bridge_url: str = ""  # Set in start()

        # Adapters
        self._outbound = WhatsAppOutboundAdapter(self)
        self._typing = WhatsAppTypingAdapter(self)
        self._actions = WhatsAppActionsAdapter(self)
        self._messaging = WhatsAppMessagingAdapter()
        self._pairing = WhatsAppPairingAdapter()

    # ── Protocol properties ────────────────────────────────────────

    @property
    def id(self) -> str:
        return "whatsapp"

    @property
    def meta(self) -> ChannelMeta:
        return ChannelMeta(
            id="whatsapp",
            label="WhatsApp",
            blurb="Chat via WhatsApp Web (Baileys)",
            order=5,
            aliases=["wa"],
        )

    @property
    def capabilities(self) -> ChannelCapabilities:
        return ChannelCapabilities(
            chat_types=[ChatType.DIRECT, ChatType.GROUP],
            media=True,
            reactions=True,
            reply=True,
        )

    # ── Adapter accessors ─────────────────────────────────────────

    @property
    def outbound(self) -> WhatsAppOutboundAdapter:
        return self._outbound

    @property
    def mentions(self):
        return None

    @property
    def groups(self):
        return None

    @property
    def typing(self) -> WhatsAppTypingAdapter:
        return self._typing

    @property
    def actions(self) -> WhatsAppActionsAdapter:
        return self._actions

    @property
    def messaging(self) -> WhatsAppMessagingAdapter:
        return self._messaging

    @property
    def pairing(self) -> WhatsAppPairingAdapter:
        return self._pairing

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
        """WhatsApp is considered configured if enabled (bridge auto-starts)."""
        cfg = self._config.channels.whatsapp
        # If bridge_url is explicitly set, we're configured.
        # If not set but enabled, we auto-start the bridge on localhost:3001.
        return bool(cfg.bridge_url) or cfg.enabled

    def is_enabled(self) -> bool:
        return self._config.channels.whatsapp.enabled

    # ── Lifecycle ──────────────────────────────────────────────────

    async def start(self, on_message: OnInboundMessageFn) -> None:
        """Start WhatsApp channel by connecting to bridge sidecar.

        If the bridge is not reachable, auto-starts it (npm install + node).
        """
        self._on_message = on_message
        self._stopped = False
        self._abort_event.clear()

        cfg = self._config.channels.whatsapp
        bridge_url = cfg.bridge_url

        # Default bridge_url if empty but WhatsApp is enabled
        if not bridge_url:
            from openclaw.channels.whatsapp.bridge_manager import DEFAULT_BRIDGE_URL
            bridge_url = DEFAULT_BRIDGE_URL
            log.info("whatsapp_bridge_url_defaulted", url=bridge_url)

        # Store effective URL for SSE loop
        self._effective_bridge_url = bridge_url
        self._api = WhatsAppBridgeClient(bridge_url)

        # Check if bridge is reachable; auto-start if not
        connected = await self._api.is_connected()
        if not connected:
            await self._auto_start_bridge(bridge_url)
            # Re-check after auto-start
            connected = await self._api.is_connected()

        if connected:
            log.info("whatsapp_bridge_connected", url=bridge_url)
        else:
            qr = await self._api.get_qr()
            if qr:
                log.info("whatsapp_waiting_for_qr_scan", url=bridge_url)
            else:
                log.warning("whatsapp_bridge_not_ready", url=bridge_url)

        # Start SSE listener
        self._sse_task = asyncio.create_task(
            self._run_sse(),
            name="whatsapp-sse",
        )

        log.info("whatsapp_started", url=bridge_url)

    async def _auto_start_bridge(self, bridge_url: str) -> None:
        """Try to auto-start the WhatsApp bridge sidecar."""
        try:
            from openclaw.channels.whatsapp.bridge_manager import get_bridge_manager
            manager = get_bridge_manager(bridge_url=bridge_url)

            if manager.bridge_dir is None:
                log.warning("whatsapp_bridge_dir_not_found")
                return

            if manager.is_running():
                return

            log.info("whatsapp_bridge_auto_starting")
            deps_msg = await manager.ensure_deps()
            log.info("whatsapp_bridge_deps", result=deps_msg)

            start_msg = await manager.start()
            log.info("whatsapp_bridge_start", result=start_msg)

            ready = await manager.wait_for_ready(timeout_s=15)
            if ready:
                log.info("whatsapp_bridge_auto_started")
            else:
                log.warning("whatsapp_bridge_auto_start_timeout")
        except Exception as exc:
            log.warning("whatsapp_bridge_auto_start_failed", error=str(exc))

    async def _run_sse(self) -> None:
        """Run SSE event stream from bridge."""
        bridge_url = self._effective_bridge_url
        if not bridge_url:
            log.error("whatsapp_sse_no_url")
            return
        try:
            log.info("whatsapp_sse_starting", url=bridge_url)
            await run_bridge_sse_loop(
                bridge_url,
                on_event=self._handle_sse_event,
                abort_event=self._abort_event,
            )
        except asyncio.CancelledError:
            return
        except Exception as e:
            if not self._stopped:
                log.error("whatsapp_sse_error", error=str(e))

    async def _handle_sse_event(self, event: BridgeSseEvent) -> None:
        """Handle an SSE event from the bridge."""
        log.debug("whatsapp_sse_event", event_type=event.event)
        if event.event == "message":
            log.info("whatsapp_message_received")
            await self._handle_message_event(event)
        elif event.event == "connection":
            data = event.json()
            status = data.get("status", "unknown")
            log.info("whatsapp_connection_update", status=status)

    async def _handle_message_event(self, event: BridgeSseEvent) -> None:
        """Process an inbound message from the bridge."""
        if not self._on_message:
            return

        try:
            data = event.json()
            cfg = self._config.channels.whatsapp
            allow_from = getattr(cfg, "allow_from", None)
            if isinstance(allow_from, list) and len(allow_from) > 0:
                allow_from = [str(x) for x in allow_from]
            else:
                allow_from = None

            inbound = normalize_whatsapp_event(
                data,
                allow_from=allow_from,
            )

            if inbound is None:
                return

            await self._on_message(inbound)
        except Exception as e:
            log.error("whatsapp_handle_error", error=str(e))

    async def stop(self) -> None:
        """Stop the WhatsApp channel."""
        self._stopped = True
        self._abort_event.set()

        if self._sse_task and not self._sse_task.done():
            self._sse_task.cancel()
            try:
                await self._sse_task
            except asyncio.CancelledError:
                pass

        if self._api:
            await self._api.close()
            self._api = None

        log.info("whatsapp_stopped")

    # ── Outbound ───────────────────────────────────────────────────

    async def send(self, to: str, message: OutboundMessage) -> DeliveryResult:
        ctx = OutboundPayloadContext(target=to, message=message)
        if message.media_url or message.media_urls:
            return await self._outbound.send_media(ctx)
        return await self._outbound.send_text(ctx)
