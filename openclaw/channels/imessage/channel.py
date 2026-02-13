"""
iMessage Channel Plugin — imsg CLI + BlueBubbles
===================================================

Supports two backends:
  1. imsg CLI (JSON-RPC over stdio) — local macOS, direct Messages DB
  2. BlueBubbles REST API — remote macOS via companion app

Backend selection is automatic based on config:
  - If `cli_path` is set → use imsg CLI
  - If `server_url` + `password` are set → use BlueBubbles

Reference:
    reference-repo/extensions/imessage/src/channel.ts
    reference-repo/extensions/bluebubbles/src/channel.ts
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
from openclaw.channels.imessage.api import (
    BlueBubblesClient,
    ImsgRpcClient,
)
from openclaw.channels.imessage.normalize import (
    normalize_bluebubbles_webhook,
    normalize_imessage_target,
    normalize_imsg_message,
)
from openclaw.config.schema import OpenClawConfig
from openclaw.config.io import load_config
from openclaw.infra import get_logger

log = get_logger("channels.imessage")


# =============================================================================
# ADAPTER IMPLEMENTATIONS
# =============================================================================

class IMessageOutboundAdapter:
    """Outbound adapter supporting both backends."""

    def __init__(self, channel: IMessageChannel) -> None:
        self._channel = channel

    @property
    def delivery_mode(self) -> DeliveryMode:
        return DeliveryMode.DIRECT

    @property
    def text_chunk_limit(self) -> int:
        return 20000  # iMessage has generous limits

    async def send_text(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Send text via imsg or BlueBubbles."""
        if self._channel._bb_client:
            return await self._send_text_bluebubbles(ctx)
        if self._channel._imsg_client:
            return await self._send_text_imsg(ctx)
        return DeliveryResult(ok=False, error="No iMessage backend configured")

    async def _send_text_imsg(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        client = self._channel._imsg_client
        if not client:
            return DeliveryResult(ok=False, error="imsg not started")

        try:
            target = ctx.target
            kwargs: dict[str, Any] = {}

            # Parse target type
            if target.startswith("chat_id:"):
                kwargs["chat_id"] = int(target[8:])
            elif target.startswith("chat_guid:"):
                kwargs["chat_guid"] = target[10:]
            elif target.startswith("chat_identifier:"):
                kwargs["chat_identifier"] = target[16:]

            result = await client.send_message(
                target, ctx.message.text, **kwargs,
            )
            msg_id = result.get("messageId") or result.get("message_id") or result.get("id") or ""
            return DeliveryResult(ok=True, message_id=str(msg_id))
        except Exception as e:
            log.error("imsg_send_error", error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def _send_text_bluebubbles(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        client = self._channel._bb_client
        if not client:
            return DeliveryResult(ok=False, error="BlueBubbles not started")

        try:
            target = ctx.target
            chat_guid = ""

            # Resolve chat GUID
            if ";" in target:
                chat_guid = target  # Already a GUID
            else:
                chat_guid = await client.resolve_chat_guid(target) or ""
                if not chat_guid:
                    # Create new chat
                    result = await client.create_new_chat(target, ctx.message.text)
                    return DeliveryResult(ok=True, message_id="")

            reply_to = ctx.reply_to_id or ""
            result = await client.send_text(
                chat_guid, ctx.message.text,
                reply_to_guid=reply_to,
            )
            data = result.get("data", {})
            msg_guid = data.get("guid") or ""
            return DeliveryResult(ok=True, message_id=msg_guid)
        except Exception as e:
            log.error("bb_send_error", error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_media(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Send media via imsg (file path) or BlueBubbles (upload)."""
        if self._channel._bb_client:
            return await self._send_media_bluebubbles(ctx)
        if self._channel._imsg_client:
            return await self._send_media_imsg(ctx)
        return DeliveryResult(ok=False, error="No iMessage backend configured")

    async def _send_media_imsg(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """imsg: download media to temp file and send via file param."""
        client = self._channel._imsg_client
        if not client:
            return DeliveryResult(ok=False, error="imsg not started")

        try:
            import tempfile
            import os
            import httpx as httpx_lib

            media_url = ctx.message.media_url or (
                ctx.message.media_urls[0] if ctx.message.media_urls else ""
            )
            if not media_url:
                return DeliveryResult(ok=False, error="No media URL")

            # Download media
            async with httpx_lib.AsyncClient(timeout=30.0) as dl:
                resp = await dl.get(media_url)
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "")
                suffix = ""
                if "jpeg" in content_type or "jpg" in content_type:
                    suffix = ".jpg"
                elif "png" in content_type:
                    suffix = ".png"
                fd, temp_path = tempfile.mkstemp(suffix=suffix)
                os.write(fd, resp.content)
                os.close(fd)

            target = ctx.target
            kwargs: dict[str, Any] = {}
            if target.startswith("chat_id:"):
                kwargs["chat_id"] = int(target[8:])

            result = await client.send_message(
                target, ctx.message.text or "",
                file_path=temp_path, **kwargs,
            )

            try:
                os.unlink(temp_path)
            except Exception:
                pass

            msg_id = result.get("messageId") or ""
            return DeliveryResult(ok=True, message_id=str(msg_id))
        except Exception as e:
            log.error("imsg_send_media_error", error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def _send_media_bluebubbles(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """BlueBubbles: download + upload attachment."""
        client = self._channel._bb_client
        if not client:
            return DeliveryResult(ok=False, error="BlueBubbles not started")

        try:
            import httpx as httpx_lib

            media_url = ctx.message.media_url or (
                ctx.message.media_urls[0] if ctx.message.media_urls else ""
            )
            if not media_url:
                return DeliveryResult(ok=False, error="No media URL")

            target = ctx.target
            chat_guid = ""
            if ";" in target:
                chat_guid = target
            else:
                chat_guid = await client.resolve_chat_guid(target) or ""
                if not chat_guid:
                    return DeliveryResult(ok=False, error="Cannot resolve chat")

            # Download media
            async with httpx_lib.AsyncClient(timeout=60.0) as dl:
                resp = await dl.get(media_url)
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "application/octet-stream")
                filename = media_url.split("/")[-1].split("?")[0] or "file"

            result = await client.send_attachment(
                chat_guid, resp.content, filename,
                content_type=content_type,
                caption=ctx.message.text or "",
            )
            data = result.get("data", {})
            return DeliveryResult(ok=True, message_id=data.get("guid", ""))
        except Exception as e:
            log.error("bb_send_media_error", error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_payload(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        return await self.send_text(ctx)

    def resolve_target(self, raw: str) -> TargetResolution:
        normalized = normalize_imessage_target(raw)
        if not normalized:
            return TargetResolution(ok=False, error="Empty target")
        return TargetResolution(ok=True, to=normalized)


class IMessageTypingAdapter:
    """Typing via BlueBubbles (imsg CLI doesn't support typing)."""

    def __init__(self, channel: IMessageChannel) -> None:
        self._channel = channel

    async def send_typing(self, target: str, *, account_id: str = "") -> None:
        if self._channel._bb_client:
            try:
                await self._channel._bb_client.send_typing(target)
            except Exception:
                pass

    async def stop_typing(self, target: str, *, account_id: str = "") -> None:
        if self._channel._bb_client:
            try:
                await self._channel._bb_client.send_typing(target, stop=True)
            except Exception:
                pass


class IMessageActionsAdapter:
    """Message actions — reactions, edit, unsend (BlueBubbles only)."""

    def __init__(self, channel: IMessageChannel) -> None:
        self._channel = channel

    async def react(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        if not self._channel._bb_client:
            return False
        try:
            await self._channel._bb_client.send_reaction(target, message_id, emoji)
            return True
        except Exception:
            return False

    async def remove_reaction(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        if not self._channel._bb_client:
            return False
        try:
            await self._channel._bb_client.send_reaction(
                target, message_id, emoji, remove=True,
            )
            return True
        except Exception:
            return False

    async def edit_message(
        self, target: str, message_id: str, new_text: str, *, account_id: str = "",
    ) -> bool:
        if not self._channel._bb_client:
            return False
        try:
            await self._channel._bb_client.edit_message(message_id, new_text)
            return True
        except Exception:
            return False

    async def delete_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        if not self._channel._bb_client:
            return False
        try:
            await self._channel._bb_client.unsend_message(message_id)
            return True
        except Exception:
            return False

    async def pin_message(self, target: str, message_id: str, **kw: Any) -> bool:
        return False

    async def unpin_message(self, target: str, message_id: str, **kw: Any) -> bool:
        return False


class IMessageMessagingAdapter:
    def normalize_target(self, raw: str) -> str:
        return normalize_imessage_target(raw)

    def looks_like_id(self, value: str) -> bool:
        return bool(
            re.match(r"^\+?\d+$", value)
            or "@" in value
            or value.startswith("chat_")
        )


class IMessagePairingAdapter:
    def normalize_allowlist_entry(self, entry: str) -> str:
        normalized = entry.strip()
        for prefix in ("imessage:", "imsg:", "bluebubbles:", "bb:"):
            if normalized.lower().startswith(prefix):
                normalized = normalized[len(prefix):]
                break
        return normalized.lower()


# =============================================================================
# MAIN CHANNEL CLASS
# =============================================================================

class IMessageChannel:
    """iMessage channel plugin with dual backend support.

    Backends:
      - imsg CLI: JSON-RPC over stdio, push notifications via watch.subscribe
      - BlueBubbles: REST API, inbound via HTTP webhooks

    Features (BlueBubbles):
      - Typing indicators
      - Tapback reactions (send/receive)
      - Message editing and unsend
      - Message effects (slam, confetti, etc.)
      - Group management (rename, add/remove members)
      - Attachment upload/download
      - Read receipts

    Features (imsg CLI):
      - Text + file sending
      - Inbound push via watch.subscribe
      - Reply threading
      - Group support

    Reference:
        reference-repo/extensions/imessage/src/channel.ts
        reference-repo/extensions/bluebubbles/src/channel.ts
    """

    def __init__(self, config: OpenClawConfig | None = None) -> None:
        self._config = config or load_config()
        self._imsg_client: ImsgRpcClient | None = None
        self._bb_client: BlueBubblesClient | None = None
        self._on_message: OnInboundMessageFn | None = None
        self._watch_task: asyncio.Task | None = None
        self._stopped = False
        self._subscription_id: int | None = None
        self._backend: str = ""  # "imsg" or "bluebubbles"

        # Adapters
        self._outbound = IMessageOutboundAdapter(self)
        self._typing = IMessageTypingAdapter(self)
        self._actions = IMessageActionsAdapter(self)
        self._messaging = IMessageMessagingAdapter()
        self._pairing = IMessagePairingAdapter()

    # ── Protocol properties ────────────────────────────────────────

    @property
    def id(self) -> str:
        return "imessage"

    @property
    def meta(self) -> ChannelMeta:
        return ChannelMeta(
            id="imessage",
            label="iMessage",
            blurb="Apple iMessage (macOS)",
            order=8,
            aliases=["imsg", "bluebubbles", "bb"],
        )

    @property
    def capabilities(self) -> ChannelCapabilities:
        if self._backend == "bluebubbles":
            return ChannelCapabilities(
                chat_types=[ChatType.DIRECT, ChatType.GROUP],
                media=True,
                reactions=True,
                edit=True,
                unsend=True,
                reply=True,
            )
        return ChannelCapabilities(
            chat_types=[ChatType.DIRECT, ChatType.GROUP],
            media=True,
            reply=True,
        )

    # ── Adapter accessors ─────────────────────────────────────────

    @property
    def outbound(self) -> IMessageOutboundAdapter:
        return self._outbound

    @property
    def mentions(self):
        return None

    @property
    def groups(self):
        return None

    @property
    def typing(self) -> IMessageTypingAdapter:
        return self._typing

    @property
    def actions(self) -> IMessageActionsAdapter:
        return self._actions

    @property
    def messaging(self) -> IMessageMessagingAdapter:
        return self._messaging

    @property
    def pairing(self) -> IMessagePairingAdapter:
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
        cfg = self._get_imessage_config()
        if not cfg:
            return False
        # BlueBubbles: server_url + password
        if getattr(cfg, "server_url", "") and getattr(cfg, "password", ""):
            return True
        # imsg CLI: cli_path or default
        if getattr(cfg, "cli_path", ""):
            return True
        return False

    def is_enabled(self) -> bool:
        cfg = self._get_imessage_config()
        if not cfg:
            return False
        return getattr(cfg, "enabled", False)

    # ── Lifecycle ──────────────────────────────────────────────────

    async def start(self, on_message: OnInboundMessageFn) -> None:
        """Start iMessage channel — auto-detect backend."""
        self._on_message = on_message
        self._stopped = False

        cfg = self._get_imessage_config()
        if not cfg:
            raise RuntimeError("iMessage not configured")

        server_url = getattr(cfg, "server_url", "")
        password = getattr(cfg, "password", "")
        cli_path = getattr(cfg, "cli_path", "")

        # Prefer BlueBubbles if configured
        if server_url and password:
            self._backend = "bluebubbles"
            self._bb_client = BlueBubblesClient(server_url, password)

            # Probe
            ok = await self._bb_client.ping()
            if ok:
                log.info("bluebubbles_connected", url=server_url)
            else:
                log.warning("bluebubbles_not_reachable", url=server_url)

            log.info("imessage_started", backend="bluebubbles")

        elif cli_path:
            self._backend = "imsg"
            self._imsg_client = ImsgRpcClient(cli_path, db_path=getattr(cfg, "db_path", ""))
            self._imsg_client._on_notification = self._handle_imsg_notification

            await self._imsg_client.start()

            # Start watch subscription
            ok = await self._imsg_client.probe()
            if ok:
                log.info("imsg_cli_connected")
            else:
                log.warning("imsg_cli_probe_failed")

            # Subscribe to new messages
            include_att = getattr(cfg, "include_attachments", True)
            self._subscription_id = await self._imsg_client.watch_subscribe(
                include_attachments=include_att,
            )

            log.info("imessage_started", backend="imsg", subscription=self._subscription_id)
        else:
            raise RuntimeError("No iMessage backend configured (set cli_path or server_url+password)")

    async def _handle_imsg_notification(self, notification: dict[str, Any]) -> None:
        """Handle a push notification from the imsg CLI."""
        if not self._on_message:
            return

        method = notification.get("method", "")
        if method != "message":
            return

        params = notification.get("params") or {}
        message_data = params.get("message") or params

        cfg = self._get_imessage_config()
        allow_from = getattr(cfg, "allow_from", None) if cfg else None
        if isinstance(allow_from, list) and len(allow_from) > 0:
            allow_from = [str(x) for x in allow_from]
        else:
            allow_from = None

        inbound = normalize_imsg_message(message_data, allow_from=allow_from)
        if inbound is None:
            return

        try:
            await self._on_message(inbound)
        except Exception as e:
            log.error("imsg_handle_error", error=str(e))

    async def handle_bluebubbles_webhook(self, data: dict[str, Any]) -> None:
        """Handle an inbound BlueBubbles webhook payload.

        Called from the HTTP handler when a webhook arrives.
        """
        if not self._on_message:
            return

        event_type = data.get("type") or ""
        if event_type not in ("new-message", "updated-message", "message-reaction", "reaction", ""):
            return

        cfg = self._get_imessage_config()
        allow_from = getattr(cfg, "allow_from", None) if cfg else None
        if isinstance(allow_from, list) and len(allow_from) > 0:
            allow_from = [str(x) for x in allow_from]
        else:
            allow_from = None

        inbound = normalize_bluebubbles_webhook(data, allow_from=allow_from)
        if inbound is None:
            return

        # Send read receipt
        if self._bb_client and inbound.originating_to:
            try:
                await self._bb_client.mark_chat_read(inbound.originating_to)
            except Exception:
                pass

        try:
            await self._on_message(inbound)
        except Exception as e:
            log.error("bb_handle_error", error=str(e))

    async def stop(self) -> None:
        """Stop the iMessage channel."""
        self._stopped = True

        if self._imsg_client:
            if self._subscription_id is not None:
                try:
                    await self._imsg_client.watch_unsubscribe(self._subscription_id)
                except Exception:
                    pass
            await self._imsg_client.stop()
            self._imsg_client = None

        if self._bb_client:
            await self._bb_client.close()
            self._bb_client = None

        if self._watch_task and not self._watch_task.done():
            self._watch_task.cancel()
            try:
                await self._watch_task
            except asyncio.CancelledError:
                pass

        log.info("imessage_stopped", backend=self._backend)

    # ── Outbound ───────────────────────────────────────────────────

    async def send(self, to: str, message: OutboundMessage) -> DeliveryResult:
        ctx = OutboundPayloadContext(target=to, message=message, reply_to_id=message.reply_to_id)
        if message.media_url or message.media_urls:
            return await self._outbound.send_media(ctx)
        return await self._outbound.send_text(ctx)

    # ── Config helpers ─────────────────────────────────────────────

    def _get_imessage_config(self) -> Any:
        channels = getattr(self._config, "channels", None)
        if channels is None:
            return None
        return getattr(channels, "imessage", None)
