"""
Discord Channel Plugin — discord.py integration with full adapter support
==========================================================================

Provides the DiscordChannel class that implements the ChannelPlugin protocol
with adapters for outbound, mentions, groups, typing, actions, and threading.

Reference:
    reference-repo/extensions/discord/src/channel.ts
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
from openclaw.channels.discord.format import chunk_text_discord, DISCORD_TEXT_LIMIT
from openclaw.channels.discord.normalize import (
    normalize_discord_message,
    normalize_discord_target,
)
from openclaw.config.schema import OpenClawConfig
from openclaw.config.io import load_config
from openclaw.infra import get_logger

log = get_logger("channels.discord")


# =============================================================================
# ADAPTER IMPLEMENTATIONS
# =============================================================================

class DiscordOutboundAdapter:
    """Outbound delivery for Discord."""

    def __init__(self, channel: DiscordChannel) -> None:
        self._channel = channel

    @property
    def delivery_mode(self) -> DeliveryMode:
        return DeliveryMode.DIRECT

    @property
    def text_chunk_limit(self) -> int:
        return DISCORD_TEXT_LIMIT

    @property
    def chunker(self):
        return chunk_text_discord

    async def send_text(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        client = self._channel._client
        if not client:
            return DeliveryResult(ok=False, error="Client not started")

        try:
            dc_channel = client.get_channel(int(ctx.target))
            if dc_channel is None:
                dc_channel = await client.fetch_channel(int(ctx.target))

            chunks = chunk_text_discord(ctx.message.text)
            last_msg_id = None
            reference = None

            if ctx.reply_to_id:
                try:
                    ref_msg = await dc_channel.fetch_message(int(ctx.reply_to_id))
                    reference = ref_msg
                except Exception:
                    pass

            for i, chunk in enumerate(chunks):
                msg = await dc_channel.send(
                    content=chunk,
                    reference=reference if i == 0 else None,
                )
                last_msg_id = str(msg.id)

            return DeliveryResult(ok=True, message_id=last_msg_id or "")
        except Exception as e:
            log.error("discord_send_text_error", target=ctx.target, error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_media(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        client = self._channel._client
        if not client:
            return DeliveryResult(ok=False, error="Client not started")

        try:
            import httpx
            from io import BytesIO

            dc_channel = client.get_channel(int(ctx.target))
            if dc_channel is None:
                dc_channel = await client.fetch_channel(int(ctx.target))

            media_url = ctx.message.media_url or (
                ctx.message.media_urls[0] if ctx.message.media_urls else ""
            )
            if not media_url:
                return DeliveryResult(ok=False, error="No media URL")

            # Download the file
            async with httpx.AsyncClient() as http:
                resp = await http.get(media_url)
                resp.raise_for_status()

            import discord
            file = discord.File(BytesIO(resp.content), filename="attachment")
            msg = await dc_channel.send(
                content=ctx.message.text or None,
                file=file,
            )
            return DeliveryResult(ok=True, message_id=str(msg.id))
        except Exception as e:
            log.error("discord_send_media_error", target=ctx.target, error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_payload(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        # Discord rich payloads (embeds, buttons) — delegate to send_text for now
        return await self.send_text(ctx)

    def resolve_target(self, raw_target: str) -> TargetResolution:
        normalized = normalize_discord_target(raw_target)
        if not normalized:
            return TargetResolution(ok=False, error="Empty target")
        return TargetResolution(ok=True, to=normalized)


class DiscordMentionAdapter:
    """Mention detection/stripping for Discord."""

    def __init__(self, bot_id: int | None = None) -> None:
        self._bot_id = bot_id

    @property
    def strip_patterns(self) -> list[str]:
        if self._bot_id:
            return [rf"<@!?{self._bot_id}>"]
        return [r"<@!?\d+>"]

    def was_mentioned(self, text: str, entities: Any = None) -> bool:
        if self._bot_id:
            return bool(re.search(rf"<@!?{self._bot_id}>", text))
        return False


class DiscordGroupsAdapter:
    """Group settings for Discord guilds/channels."""

    def __init__(self, config: OpenClawConfig) -> None:
        self._config = config

    def resolve_require_mention(
        self, group_id: str, *, topic_id: str = "", account_id: str = "",
    ) -> bool:
        return True  # Require mention in servers by default

    def resolve_tool_policy(
        self, group_id: str, *, account_id: str = "",
    ) -> dict[str, Any] | None:
        return None


class DiscordTypingAdapter:
    """Typing indicators for Discord."""

    def __init__(self, channel: DiscordChannel) -> None:
        self._channel = channel

    async def send_typing(self, target: str, *, account_id: str = "") -> None:
        client = self._channel._client
        if not client:
            return
        try:
            dc_channel = client.get_channel(int(target))
            if dc_channel and hasattr(dc_channel, "typing"):
                await dc_channel.typing()
        except Exception as e:
            log.debug("discord_typing_error", target=target, error=str(e))

    async def stop_typing(self, target: str, *, account_id: str = "") -> None:
        pass  # Discord typing expires automatically


class DiscordActionsAdapter:
    """Message actions for Discord (react, edit, delete, pin)."""

    def __init__(self, channel: DiscordChannel) -> None:
        self._channel = channel

    async def react(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        client = self._channel._client
        if not client:
            return False
        try:
            dc_channel = client.get_channel(int(target))
            if dc_channel:
                msg = await dc_channel.fetch_message(int(message_id))
                await msg.add_reaction(emoji)
                return True
        except Exception as e:
            log.debug("discord_react_error", error=str(e))
        return False

    async def remove_reaction(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        client = self._channel._client
        if not client:
            return False
        try:
            dc_channel = client.get_channel(int(target))
            if dc_channel:
                msg = await dc_channel.fetch_message(int(message_id))
                await msg.remove_reaction(emoji, client.user)
                return True
        except Exception as e:
            log.debug("discord_remove_reaction_error", error=str(e))
        return False

    async def edit_message(
        self, target: str, message_id: str, new_text: str, *, account_id: str = "",
    ) -> bool:
        client = self._channel._client
        if not client:
            return False
        try:
            dc_channel = client.get_channel(int(target))
            if dc_channel:
                msg = await dc_channel.fetch_message(int(message_id))
                await msg.edit(content=new_text)
                return True
        except Exception as e:
            log.debug("discord_edit_error", error=str(e))
        return False

    async def delete_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        client = self._channel._client
        if not client:
            return False
        try:
            dc_channel = client.get_channel(int(target))
            if dc_channel:
                msg = await dc_channel.fetch_message(int(message_id))
                await msg.delete()
                return True
        except Exception as e:
            log.debug("discord_delete_error", error=str(e))
        return False

    async def pin_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        client = self._channel._client
        if not client:
            return False
        try:
            dc_channel = client.get_channel(int(target))
            if dc_channel:
                msg = await dc_channel.fetch_message(int(message_id))
                await msg.pin()
                return True
        except Exception as e:
            log.debug("discord_pin_error", error=str(e))
        return False

    async def unpin_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        client = self._channel._client
        if not client:
            return False
        try:
            dc_channel = client.get_channel(int(target))
            if dc_channel:
                msg = await dc_channel.fetch_message(int(message_id))
                await msg.unpin()
                return True
        except Exception as e:
            log.debug("discord_unpin_error", error=str(e))
        return False


class DiscordMessagingAdapter:
    """Target normalization for Discord."""

    def normalize_target(self, raw: str) -> str:
        return normalize_discord_target(raw)

    def looks_like_id(self, value: str) -> bool:
        return bool(re.match(r"^\d{17,20}$", value))


class DiscordPairingAdapter:
    """Allowlist entry normalization for Discord."""

    def normalize_allowlist_entry(self, entry: str) -> str:
        normalized = entry.strip()
        for prefix in ("discord:", "dc:"):
            if normalized.lower().startswith(prefix):
                normalized = normalized[len(prefix):]
                break
        return normalized


# =============================================================================
# MAIN CHANNEL CLASS
# =============================================================================

class DiscordChannel:
    """Discord bot channel plugin using discord.py with full adapter support.

    Reference: reference-repo/extensions/discord/src/channel.ts
    """

    def __init__(self, config: OpenClawConfig | None = None) -> None:
        self._config = config or load_config()
        self._client: Any = None
        self._on_message: OnInboundMessageFn | None = None
        self._task: asyncio.Task | None = None
        self._stopped = False
        self._bot_id: int | None = None

        # Initialize adapters
        self._outbound_adapter = DiscordOutboundAdapter(self)
        self._mention_adapter = DiscordMentionAdapter()
        self._groups_adapter = DiscordGroupsAdapter(self._config)
        self._typing_adapter = DiscordTypingAdapter(self)
        self._actions_adapter = DiscordActionsAdapter(self)
        self._messaging_adapter = DiscordMessagingAdapter()
        self._pairing_adapter = DiscordPairingAdapter()

    # ── Protocol properties ────────────────────────────────────────

    @property
    def id(self) -> str:
        return "discord"

    @property
    def meta(self) -> ChannelMeta:
        return ChannelMeta(
            id="discord",
            label="Discord",
            blurb="Chat via Discord Bot",
            order=4,
            aliases=["dc"],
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
            polls=True,
            native_commands=True,
            block_streaming=True,
        )

    # ── Adapter accessors ──────────────────────────────────────────

    @property
    def outbound(self) -> DiscordOutboundAdapter:
        return self._outbound_adapter

    @property
    def mentions(self) -> DiscordMentionAdapter:
        return self._mention_adapter

    @property
    def groups(self) -> DiscordGroupsAdapter:
        return self._groups_adapter

    @property
    def typing(self) -> DiscordTypingAdapter:
        return self._typing_adapter

    @property
    def actions(self) -> DiscordActionsAdapter:
        return self._actions_adapter

    @property
    def messaging(self) -> DiscordMessagingAdapter:
        return self._messaging_adapter

    @property
    def pairing(self) -> DiscordPairingAdapter:
        return self._pairing_adapter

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
        return bool(self._get_token())

    def is_enabled(self) -> bool:
        dc_cfg = self._config.channels.discord
        return dc_cfg.enabled

    # ── Lifecycle ──────────────────────────────────────────────────

    async def start(self, on_message: OnInboundMessageFn) -> None:
        self._on_message = on_message
        self._stopped = False

        token = self._get_token()
        if not token:
            raise RuntimeError("Discord bot token not configured")

        try:
            import discord

            intents = discord.Intents.default()
            intents.message_content = True
            intents.messages = True
            intents.guilds = True
            intents.reactions = True

            self._client = discord.Client(intents=intents)

            @self._client.event
            async def on_ready():
                self._bot_id = self._client.user.id if self._client.user else None
                self._mention_adapter._bot_id = self._bot_id
                log.info(
                    "discord_started",
                    bot_name=str(self._client.user),
                    bot_id=self._bot_id,
                )

            @self._client.event
            async def on_message(message):
                await self._handle_incoming(message)

            self._task = asyncio.create_task(
                self._client.start(token),
                name="discord-client",
            )

        except ImportError:
            raise RuntimeError(
                "discord.py is not installed. Install with: pip install openclaw-python[discord]"
            )

    async def stop(self) -> None:
        self._stopped = True
        if self._client:
            await self._client.close()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("discord_stopped")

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

    async def _handle_incoming(self, message: Any) -> None:
        if not self._on_message:
            return

        # Don't respond to own messages
        if message.author == self._client.user:
            return

        inbound = normalize_discord_message(
            message,
            bot_id=self._bot_id,
        )

        if inbound is None:
            return

        try:
            await self._on_message(inbound)
        except Exception as e:
            log.error("discord_handle_error", error=str(e))

    # ── Config helpers ─────────────────────────────────────────────

    def _get_token(self) -> str | None:
        dc_cfg = self._config.channels.discord
        return dc_cfg.token if dc_cfg.token else None
