"""
Slack Channel Plugin — slack-bolt integration with full adapter support
========================================================================

Uses Slack Bolt for Python with Socket Mode for real-time events.
Supports dual-token: bot_token for writes, optional user_token for reads.

Reference:
    reference-repo/extensions/slack/src/channel.ts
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
from openclaw.channels.slack.format import (
    chunk_text_slack,
    markdown_to_slack_mrkdwn,
    SLACK_TEXT_LIMIT,
)
from openclaw.channels.slack.normalize import (
    normalize_slack_event,
    normalize_slack_target,
)
from openclaw.config.schema import OpenClawConfig
from openclaw.config.io import load_config
from openclaw.infra import get_logger

log = get_logger("channels.slack")


# =============================================================================
# ADAPTER IMPLEMENTATIONS
# =============================================================================

class SlackOutboundAdapter:
    """Outbound delivery for Slack."""

    def __init__(self, channel: SlackChannel) -> None:
        self._channel = channel

    @property
    def delivery_mode(self) -> DeliveryMode:
        return DeliveryMode.DIRECT

    @property
    def text_chunk_limit(self) -> int:
        return SLACK_TEXT_LIMIT

    @property
    def chunker(self):
        return chunk_text_slack

    async def send_text(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        app = self._channel._app
        if not app:
            return DeliveryResult(ok=False, error="App not started")

        try:
            mrkdwn_text = markdown_to_slack_mrkdwn(ctx.message.text)
            chunks = chunk_text_slack(mrkdwn_text)

            last_msg_ts = None
            thread_ts = ctx.thread_id or None

            for chunk in chunks:
                result = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: app.client.chat_postMessage(
                        channel=ctx.target,
                        text=chunk,
                        thread_ts=thread_ts,
                    ),
                )
                last_msg_ts = result.get("ts", "")

            return DeliveryResult(ok=True, message_id=last_msg_ts or "")
        except Exception as e:
            log.error("slack_send_text_error", target=ctx.target, error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_media(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        app = self._channel._app
        if not app:
            return DeliveryResult(ok=False, error="App not started")

        try:
            media_url = ctx.message.media_url or (
                ctx.message.media_urls[0] if ctx.message.media_urls else ""
            )
            if not media_url:
                return DeliveryResult(ok=False, error="No media URL")

            # Upload file to Slack
            import httpx
            async with httpx.AsyncClient() as http:
                resp = await http.get(media_url)
                resp.raise_for_status()

            result = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: app.client.files_upload_v2(
                    channel=ctx.target,
                    content=resp.content,
                    filename="attachment",
                    initial_comment=ctx.message.text or "",
                    thread_ts=ctx.thread_id or None,
                ),
            )
            return DeliveryResult(ok=True, message_id=result.get("ts", ""))
        except Exception as e:
            log.error("slack_send_media_error", target=ctx.target, error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_payload(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        return await self.send_text(ctx)

    def resolve_target(self, raw_target: str) -> TargetResolution:
        normalized = normalize_slack_target(raw_target)
        if not normalized:
            return TargetResolution(ok=False, error="Empty target")
        return TargetResolution(ok=True, to=normalized)


class SlackMentionAdapter:
    """Mention detection/stripping for Slack."""

    def __init__(self, bot_user_id: str = "") -> None:
        self._bot_user_id = bot_user_id

    @property
    def strip_patterns(self) -> list[str]:
        if self._bot_user_id:
            return [rf"<@{re.escape(self._bot_user_id)}>"]
        return [r"<@[A-Z0-9]+>"]

    def was_mentioned(self, text: str, entities: Any = None) -> bool:
        if self._bot_user_id:
            return f"<@{self._bot_user_id}>" in text
        return False


class SlackTypingAdapter:
    """Typing indicators for Slack (not natively supported)."""

    async def send_typing(self, target: str, *, account_id: str = "") -> None:
        pass  # Slack doesn't have native typing indicators

    async def stop_typing(self, target: str, *, account_id: str = "") -> None:
        pass


class SlackActionsAdapter:
    """Message actions for Slack."""

    def __init__(self, channel: SlackChannel) -> None:
        self._channel = channel

    async def react(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        app = self._channel._app
        if not app:
            return False
        try:
            # Slack emoji names don't use colons in the API
            emoji_name = emoji.strip(":")
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: app.client.reactions_add(
                    channel=target,
                    timestamp=message_id,
                    name=emoji_name,
                ),
            )
            return True
        except Exception as e:
            log.debug("slack_react_error", error=str(e))
            return False

    async def remove_reaction(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        app = self._channel._app
        if not app:
            return False
        try:
            emoji_name = emoji.strip(":")
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: app.client.reactions_remove(
                    channel=target,
                    timestamp=message_id,
                    name=emoji_name,
                ),
            )
            return True
        except Exception as e:
            log.debug("slack_remove_reaction_error", error=str(e))
            return False

    async def edit_message(
        self, target: str, message_id: str, new_text: str, *, account_id: str = "",
    ) -> bool:
        app = self._channel._app
        if not app:
            return False
        try:
            mrkdwn_text = markdown_to_slack_mrkdwn(new_text)
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: app.client.chat_update(
                    channel=target,
                    ts=message_id,
                    text=mrkdwn_text,
                ),
            )
            return True
        except Exception as e:
            log.debug("slack_edit_error", error=str(e))
            return False

    async def delete_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        app = self._channel._app
        if not app:
            return False
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: app.client.chat_delete(
                    channel=target,
                    ts=message_id,
                ),
            )
            return True
        except Exception as e:
            log.debug("slack_delete_error", error=str(e))
            return False

    async def pin_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        app = self._channel._app
        if not app:
            return False
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: app.client.pins_add(
                    channel=target,
                    timestamp=message_id,
                ),
            )
            return True
        except Exception as e:
            log.debug("slack_pin_error", error=str(e))
            return False

    async def unpin_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        app = self._channel._app
        if not app:
            return False
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: app.client.pins_remove(
                    channel=target,
                    timestamp=message_id,
                ),
            )
            return True
        except Exception as e:
            log.debug("slack_unpin_error", error=str(e))
            return False


class SlackMessagingAdapter:
    """Target normalization for Slack."""

    def normalize_target(self, raw: str) -> str:
        return normalize_slack_target(raw)

    def looks_like_id(self, value: str) -> bool:
        return bool(re.match(r"^[A-Z][A-Z0-9]{8,}$", value))


class SlackPairingAdapter:
    """Allowlist entry normalization for Slack."""

    def normalize_allowlist_entry(self, entry: str) -> str:
        normalized = entry.strip()
        for prefix in ("slack:", "sl:"):
            if normalized.lower().startswith(prefix):
                normalized = normalized[len(prefix):]
                break
        return normalized


# =============================================================================
# MAIN CHANNEL CLASS
# =============================================================================

class SlackChannel:
    """Slack channel plugin using slack-bolt with Socket Mode.

    Reference: reference-repo/extensions/slack/src/channel.ts
    """

    def __init__(self, config: OpenClawConfig | None = None) -> None:
        self._config = config or load_config()
        self._app: Any = None  # slack_bolt.App
        self._handler: Any = None  # SocketModeHandler
        self._on_message: OnInboundMessageFn | None = None
        self._task: asyncio.Task | None = None
        self._stopped = False
        self._bot_user_id: str = ""

        # Initialize adapters
        self._outbound_adapter = SlackOutboundAdapter(self)
        self._mention_adapter = SlackMentionAdapter()
        self._typing_adapter = SlackTypingAdapter()
        self._actions_adapter = SlackActionsAdapter(self)
        self._messaging_adapter = SlackMessagingAdapter()
        self._pairing_adapter = SlackPairingAdapter()

    # ── Protocol properties ────────────────────────────────────────

    @property
    def id(self) -> str:
        return "slack"

    @property
    def meta(self) -> ChannelMeta:
        return ChannelMeta(
            id="slack",
            label="Slack",
            blurb="Chat via Slack App",
            order=5,
            aliases=["sl"],
        )

    @property
    def capabilities(self) -> ChannelCapabilities:
        return ChannelCapabilities(
            chat_types=[ChatType.DIRECT, ChatType.CHANNEL, ChatType.GROUP],
            media=True,
            reactions=True,
            edit=True,
            unsend=True,
            reply=True,
            threads=True,
            native_commands=True,
        )

    # ── Adapter accessors ──────────────────────────────────────────

    @property
    def outbound(self) -> SlackOutboundAdapter:
        return self._outbound_adapter

    @property
    def mentions(self) -> SlackMentionAdapter:
        return self._mention_adapter

    @property
    def typing(self) -> SlackTypingAdapter:
        return self._typing_adapter

    @property
    def actions(self) -> SlackActionsAdapter:
        return self._actions_adapter

    @property
    def messaging(self) -> SlackMessagingAdapter:
        return self._messaging_adapter

    @property
    def pairing(self) -> SlackPairingAdapter:
        return self._pairing_adapter

    @property
    def groups(self):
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
        sl = self._config.channels.slack
        return bool(sl.bot_token and sl.app_token)

    def is_enabled(self) -> bool:
        return self._config.channels.slack.enabled

    # ── Lifecycle ──────────────────────────────────────────────────

    async def start(self, on_message: OnInboundMessageFn) -> None:
        self._on_message = on_message
        self._stopped = False

        sl_cfg = self._config.channels.slack
        if not sl_cfg.bot_token or not sl_cfg.app_token:
            raise RuntimeError("Slack bot_token and app_token required")

        try:
            from slack_bolt import App
            from slack_bolt.adapter.socket_mode import SocketModeHandler

            self._app = App(token=sl_cfg.bot_token)

            # Get bot user ID for mention detection
            try:
                auth_result = self._app.client.auth_test()
                self._bot_user_id = auth_result.get("user_id", "")
                self._mention_adapter._bot_user_id = self._bot_user_id
            except Exception:
                pass

            # Register message event handler
            @self._app.event("message")
            def handle_message_event(event, say):
                asyncio.ensure_future(self._handle_incoming(event))

            # Start Socket Mode in background
            self._handler = SocketModeHandler(self._app, sl_cfg.app_token)
            self._task = asyncio.create_task(
                asyncio.get_event_loop().run_in_executor(
                    None, self._handler.start,
                ),
                name="slack-socket-mode",
            )

            log.info("slack_started", bot_user_id=self._bot_user_id)

        except ImportError:
            raise RuntimeError(
                "slack-bolt is not installed. Install with: pip install openclaw-python[slack]"
            )

    async def stop(self) -> None:
        self._stopped = True
        if self._handler:
            try:
                self._handler.close()
            except Exception:
                pass
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("slack_stopped")

    # ── Outbound ───────────────────────────────────────────────────

    async def send(self, to: str, message: OutboundMessage) -> DeliveryResult:
        ctx = OutboundPayloadContext(
            target=to,
            message=message,
            reply_to_id=message.reply_to_id,
        )
        if message.media_url or message.media_urls:
            return await self._outbound_adapter.send_media(ctx)
        return await self._outbound_adapter.send_text(ctx)

    # ── Inbound ────────────────────────────────────────────────────

    async def _handle_incoming(self, event: dict[str, Any]) -> None:
        if not self._on_message:
            return

        inbound = normalize_slack_event(
            event,
            bot_user_id=self._bot_user_id,
        )

        if inbound is None:
            return

        try:
            await self._on_message(inbound)
        except Exception as e:
            log.error("slack_handle_error", error=str(e))
