"""
Signal Channel Plugin — signal-cli JSON-RPC integration
=========================================================

Uses signal-cli's native JSON-RPC API for outbound and SSE for inbound,
matching the reference-repo's protocol exactly.

Inbound:  SSE stream (GET /api/v1/events) with auto-reconnect
Outbound: JSON-RPC (POST /api/v1/rpc) with text-style formatting
Fallback: HTTP polling (GET /v1/receive) when SSE unavailable

Reference:
    reference-repo/extensions/signal/src/channel.ts
    reference-repo/src/signal/client.ts
    reference-repo/src/signal/monitor/event-handler.ts
    reference-repo/src/signal/send.ts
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
from openclaw.channels.signal.api import (
    SignalCliClient,
    SignalSseEvent,
    markdown_to_signal_text,
    run_signal_sse_loop,
)
from openclaw.channels.signal.normalize import (
    normalize_signal_event,
    normalize_signal_target,
)
from openclaw.channels.telegram.format import chunk_text  # Reuse text chunker
from openclaw.config.schema import OpenClawConfig
from openclaw.config.io import load_config
from openclaw.infra import get_logger

log = get_logger("channels.signal")

SIGNAL_TEXT_LIMIT = 4000
SIGNAL_POLL_INTERVAL = 2  # seconds (polling fallback)


# =============================================================================
# ADAPTER IMPLEMENTATIONS
# =============================================================================

class SignalOutboundAdapter:
    """Outbound adapter with text-style formatting and real media support.

    Reference: sendMessageSignal() in send.ts
    """

    def __init__(self, channel: SignalChannel) -> None:
        self._channel = channel

    @property
    def delivery_mode(self) -> DeliveryMode:
        return DeliveryMode.DIRECT

    @property
    def text_chunk_limit(self) -> int:
        return SIGNAL_TEXT_LIMIT

    async def send_text(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        api = self._channel._api
        if not api:
            return DeliveryResult(ok=False, error="Signal not started")

        try:
            target = ctx.target

            # Convert markdown to plain text + Signal text styles
            plain_text, text_styles = markdown_to_signal_text(ctx.message.text)

            # Chunk if needed
            chunks = chunk_text(plain_text, limit=SIGNAL_TEXT_LIMIT)

            last_timestamp = ""
            for chunk in chunks:
                # Re-compute styles for chunked text (simplified: only apply to first chunk)
                styles = text_styles if chunk == chunks[0] else None

                if target.startswith("group:"):
                    result = await api.send_group_message(
                        target[6:],
                        chunk,
                        text_styles=styles,
                    )
                else:
                    result = await api.send_message(
                        target,
                        chunk,
                        text_styles=styles,
                    )
                ts = result.get("timestamp")
                if ts:
                    last_timestamp = str(ts)

            return DeliveryResult(ok=True, message_id=last_timestamp)
        except Exception as e:
            log.error("signal_send_text_error", target=ctx.target, error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_media(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Send media by downloading URL and attaching as file.

        Reference: resolveAttachment() + sendMessageSignal() in send.ts
        """
        api = self._channel._api
        if not api:
            return DeliveryResult(ok=False, error="Signal not started")

        try:
            target = ctx.target
            media_url = ctx.message.media_url or (
                ctx.message.media_urls[0] if ctx.message.media_urls else ""
            )

            text = ctx.message.text or ""
            plain_text, text_styles = markdown_to_signal_text(text) if text else (text, [])

            # Download media and save to temp file for signal-cli
            attachment_path = ""
            if media_url and not media_url.startswith("signal-attachment://"):
                try:
                    import httpx
                    import tempfile
                    import os

                    async with httpx.AsyncClient(timeout=30.0) as client:
                        resp = await client.get(media_url)
                        resp.raise_for_status()

                        # Save to temp file
                        suffix = ""
                        content_type = resp.headers.get("content-type", "")
                        if "jpeg" in content_type or "jpg" in content_type:
                            suffix = ".jpg"
                        elif "png" in content_type:
                            suffix = ".png"
                        elif "gif" in content_type:
                            suffix = ".gif"
                        elif "mp4" in content_type:
                            suffix = ".mp4"

                        fd, attachment_path = tempfile.mkstemp(suffix=suffix)
                        os.write(fd, resp.content)
                        os.close(fd)
                except Exception as dl_err:
                    log.warning("signal_media_download_error", error=str(dl_err))
                    # Fallback: include URL in text
                    if media_url:
                        plain_text = f"{plain_text}\n[Media: {media_url}]" if plain_text else f"[Media: {media_url}]"

            attachments = [attachment_path] if attachment_path else None

            if target.startswith("group:"):
                result = await api.send_group_message(
                    target[6:], plain_text,
                    attachments=attachments,
                    text_styles=text_styles or None,
                )
            else:
                result = await api.send_message(
                    target, plain_text,
                    attachments=attachments,
                    text_styles=text_styles or None,
                )

            # Clean up temp file
            if attachment_path:
                try:
                    import os
                    os.unlink(attachment_path)
                except Exception:
                    pass

            ts = result.get("timestamp", "")
            return DeliveryResult(ok=True, message_id=str(ts) if ts else "")
        except Exception as e:
            log.error("signal_send_media_error", target=ctx.target, error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_payload(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Signal doesn't have buttons/payloads — fallback to text."""
        return await self.send_text(ctx)

    def resolve_target(self, raw: str) -> TargetResolution:
        normalized = normalize_signal_target(raw)
        if not normalized:
            return TargetResolution(ok=False, error="Empty target")
        return TargetResolution(ok=True, to=normalized)


class SignalTypingAdapter:
    """Typing indicators via JSON-RPC sendTyping.

    Reference: sendTypingSignal() in send.ts
    """

    def __init__(self, channel: SignalChannel) -> None:
        self._channel = channel

    async def send_typing(self, target: str, *, account_id: str = "") -> None:
        api = self._channel._api
        if not api:
            return
        try:
            if target.startswith("group:"):
                await api.send_typing(
                    "", group_id=target[6:],
                )
            else:
                await api.send_typing(target)
        except Exception as e:
            log.debug("signal_typing_error", error=str(e))

    async def stop_typing(self, target: str, *, account_id: str = "") -> None:
        api = self._channel._api
        if not api:
            return
        try:
            if target.startswith("group:"):
                await api.send_typing("", group_id=target[6:], stop=True)
            else:
                await api.send_typing(target, stop=True)
        except Exception as e:
            log.debug("signal_stop_typing_error", error=str(e))


class SignalActionsAdapter:
    """React / read receipts via JSON-RPC.

    Reference: sendReactionSignal() in send-reactions.ts
    """

    def __init__(self, channel: SignalChannel) -> None:
        self._channel = channel

    async def react(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        api = self._channel._api
        if not api:
            return False
        try:
            ts = int(message_id) if message_id.isdigit() else 0
            if not ts:
                return False

            group_id = ""
            recipient = target
            if target.startswith("group:"):
                group_id = target[6:]
                recipient = ""

            await api.send_reaction(
                recipient, emoji, ts,
                group_id=group_id,
            )
            return True
        except Exception as e:
            log.debug("signal_react_error", error=str(e))
            return False

    async def remove_reaction(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        api = self._channel._api
        if not api:
            return False
        try:
            ts = int(message_id) if message_id.isdigit() else 0
            if not ts:
                return False

            group_id = ""
            recipient = target
            if target.startswith("group:"):
                group_id = target[6:]
                recipient = ""

            await api.remove_reaction(
                recipient, emoji, ts,
                group_id=group_id,
            )
            return True
        except Exception as e:
            log.debug("signal_remove_reaction_error", error=str(e))
            return False

    async def send_read_receipt(self, target: str, message_id: str) -> bool:
        """Send a read receipt for a message.

        Reference: sendReadReceiptSignal() in send.ts
        """
        api = self._channel._api
        if not api:
            return False
        try:
            ts = int(message_id) if message_id.isdigit() else 0
            if not ts:
                return False
            return await api.send_read_receipt(target, ts)
        except Exception as e:
            log.debug("signal_read_receipt_error", error=str(e))
            return False

    async def edit_message(
        self, target: str, message_id: str, new_text: str, *, account_id: str = "",
    ) -> bool:
        return False  # Signal doesn't support editing sent messages

    async def delete_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        return False  # Signal doesn't support deleting sent messages

    async def pin_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        return False

    async def unpin_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        return False


class SignalMessagingAdapter:
    """Target normalization for Signal."""

    def normalize_target(self, raw: str) -> str:
        return normalize_signal_target(raw)

    def looks_like_id(self, value: str) -> bool:
        return bool(re.match(r"^\+\d+$", value)) or value.startswith("group:")


class SignalPairingAdapter:
    """Allowlist entry normalization for Signal."""

    def normalize_allowlist_entry(self, entry: str) -> str:
        normalized = entry.strip()
        for prefix in ("signal:", "sig:"):
            if normalized.lower().startswith(prefix):
                normalized = normalized[len(prefix):]
                break
        return normalized


# =============================================================================
# MAIN CHANNEL CLASS
# =============================================================================

class SignalChannel:
    """Signal channel plugin using signal-cli native JSON-RPC + SSE.

    Features:
        - JSON-RPC 2.0 for all outbound operations (send, typing, reactions, receipts)
        - SSE real-time streaming for inbound messages (with reconnect)
        - Fallback to HTTP polling when SSE unavailable
        - Markdown → Signal text-style conversion (bold, italic, mono, etc.)
        - Real media download/attach for outbound
        - Typing indicators and read receipts
        - Group and DM support with policy enforcement
        - Allow-from enforcement

    Reference:
        reference-repo/extensions/signal/src/channel.ts
        reference-repo/src/signal/monitor/event-handler.ts
    """

    def __init__(self, config: OpenClawConfig | None = None) -> None:
        self._config = config or load_config()
        self._api: SignalCliClient | None = None
        self._on_message: OnInboundMessageFn | None = None
        self._sse_task: asyncio.Task | None = None
        self._poll_task: asyncio.Task | None = None
        self._abort_event: asyncio.Event = asyncio.Event()
        self._stopped = False
        self._use_sse = True  # Prefer SSE, fallback to polling

        # Adapters
        self._outbound = SignalOutboundAdapter(self)
        self._typing = SignalTypingAdapter(self)
        self._actions = SignalActionsAdapter(self)
        self._messaging = SignalMessagingAdapter()
        self._pairing = SignalPairingAdapter()

    # ── Protocol properties ────────────────────────────────────────

    @property
    def id(self) -> str:
        return "signal"

    @property
    def meta(self) -> ChannelMeta:
        return ChannelMeta(
            id="signal",
            label="Signal",
            blurb="Secure messaging via Signal",
            order=6,
            aliases=["sig"],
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
    def outbound(self) -> SignalOutboundAdapter:
        return self._outbound

    @property
    def mentions(self):
        return None  # Signal has no @mention concept

    @property
    def groups(self):
        return None

    @property
    def typing(self) -> SignalTypingAdapter:
        return self._typing

    @property
    def actions(self) -> SignalActionsAdapter:
        return self._actions

    @property
    def messaging(self) -> SignalMessagingAdapter:
        return self._messaging

    @property
    def pairing(self) -> SignalPairingAdapter:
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
        cfg = self._config.channels.signal
        return bool(cfg.phone_number)

    def is_enabled(self) -> bool:
        return self._config.channels.signal.enabled

    # ── Lifecycle ──────────────────────────────────────────────────

    async def start(self, on_message: OnInboundMessageFn) -> None:
        """Start Signal channel with SSE streaming (fallback to polling)."""
        self._on_message = on_message
        self._stopped = False
        self._abort_event.clear()

        cfg = self._config.channels.signal
        api_url = cfg.api_url
        phone = cfg.phone_number

        if not phone:
            raise RuntimeError("Signal phone number not configured")

        self._api = SignalCliClient(api_url, phone)

        # Check health
        healthy = await self._api.check_health()
        if healthy:
            log.info("signal_daemon_ready", url=api_url, phone=phone)
        else:
            log.warning("signal_daemon_not_ready", url=api_url)

        # Try SSE first, fall back to polling
        self._sse_task = asyncio.create_task(
            self._run_sse(),
            name="signal-sse",
        )

        log.info("signal_started", mode="sse", url=api_url, phone=phone)

    async def _run_sse(self) -> None:
        """Run SSE event stream with auto-reconnect."""
        cfg = self._config.channels.signal
        try:
            await run_signal_sse_loop(
                cfg.api_url,
                account=cfg.phone_number,
                on_event=self._handle_sse_event,
                abort_event=self._abort_event,
            )
        except asyncio.CancelledError:
            return
        except Exception as e:
            if self._stopped:
                return
            log.warning("signal_sse_failed_switching_to_polling", error=str(e))
            self._use_sse = False
            # Fall back to polling
            self._poll_task = asyncio.create_task(
                self._poll_loop(),
                name="signal-poll",
            )

    async def _handle_sse_event(self, event: SignalSseEvent) -> None:
        """Handle an SSE event from signal-cli."""
        if event.event != "receive":
            return

        try:
            data = event.json()
            envelope = data.get("envelope")
            if not envelope:
                return
            await self._handle_envelope(envelope)
        except Exception as e:
            log.error("signal_sse_event_error", error=str(e))

    async def _poll_loop(self) -> None:
        """Polling fallback when SSE is unavailable."""
        while not self._stopped:
            try:
                if self._api:
                    envelopes = await self._api.receive_messages()
                    for envelope in envelopes:
                        await self._handle_envelope(envelope)
            except asyncio.CancelledError:
                break
            except Exception as e:
                if not self._stopped:
                    log.error("signal_poll_error", error=str(e))
            await asyncio.sleep(SIGNAL_POLL_INTERVAL)

    async def _handle_envelope(self, envelope: dict[str, Any]) -> None:
        """Process a signal-cli envelope (from SSE or polling)."""
        if not self._on_message:
            return

        cfg = self._config.channels.signal
        allow_from = getattr(cfg, "allow_from", None)
        if isinstance(allow_from, list) and len(allow_from) > 0:
            allow_from = [str(x) for x in allow_from]
        else:
            allow_from = None

        inbound = normalize_signal_event(
            envelope,
            self_number=cfg.phone_number,
            allow_from=allow_from,
        )

        if inbound is None:
            return

        # Send read receipt
        if inbound.sender_id and inbound.message_id:
            try:
                await self._actions.send_read_receipt(
                    inbound.sender_id, inbound.message_id,
                )
            except Exception:
                pass

        try:
            await self._on_message(inbound)
        except Exception as e:
            log.error("signal_handle_error", error=str(e))

    async def stop(self) -> None:
        """Stop the Signal channel."""
        self._stopped = True
        self._abort_event.set()

        for task in [self._sse_task, self._poll_task]:
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        if self._api:
            await self._api.close()
            self._api = None

        log.info("signal_stopped")

    # ── Outbound: send (backward-compatible) ───────────────────────

    async def send(self, to: str, message: OutboundMessage) -> DeliveryResult:
        ctx = OutboundPayloadContext(target=to, message=message)
        if message.media_url or message.media_urls:
            return await self._outbound.send_media(ctx)
        return await self._outbound.send_text(ctx)
