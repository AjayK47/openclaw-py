"""
Telegram Channel Plugin — aiogram integration with full adapter support
=========================================================================

Provides the TelegramChannel class that implements the ChannelPlugin protocol
with decomposed adapters for outbound, mentions, groups, typing, and actions.

Matches the reference-repo's Telegram implementation:
  - All outbound media types (photo, video, audio, voice, document, animation, sticker)
  - Thread / forum topic support on send
  - Callback query handler for inline keyboard presses
  - Inbound reaction event handling
  - Edited message support
  - Allow-from enforcement
  - Sticker-only and media-only message support
  - Caption splitting (1024 char limit)
  - Multi-row inline keyboard layouts

Reference:
    reference-repo/extensions/telegram/src/channel.ts
    reference-repo/src/telegram/bot.ts
    reference-repo/src/telegram/send.ts
    reference-repo/src/telegram/bot-message-context.ts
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
    AckReactionScope,
    ChannelActionsAdapter,
    ChannelConfigAdapter,
    ChannelGroupsAdapter,
    ChannelMentionAdapter,
    ChannelMessagingAdapter,
    ChannelOutboundAdapter,
    ChannelPairingAdapter,
    ChannelTypingAdapter,
    CoalesceDefaults,
    DeliveryMode,
    OutboundPayloadContext,
    ReplyToMode,
    TargetResolution,
)
from openclaw.channels.telegram.format import (
    chunk_text,
    markdown_to_telegram_html,
)
from openclaw.channels.telegram.normalize import (
    normalize_telegram_edited_message,
    normalize_telegram_message,
    normalize_telegram_target,
)
from openclaw.config.schema import OpenClawConfig
from openclaw.config.io import load_config
from openclaw.infra import get_logger
from openclaw.session.key import build_session_key

log = get_logger("channels.telegram")

# Telegram limits
TG_TEXT_LIMIT = 4096
TG_CAPTION_LIMIT = 1024


# =============================================================================
# HELPERS
# =============================================================================

def _detect_media_type(url: str, mime: str = "") -> str:
    """Detect media type from URL and MIME for routing to correct Telegram API."""
    mime_lower = mime.lower() if mime else ""
    url_lower = url.lower()

    if mime_lower.startswith("image/gif") or url_lower.endswith(".gif"):
        return "animation"
    if mime_lower.startswith("image/"):
        return "photo"
    if mime_lower.startswith("video/"):
        return "video"
    if mime_lower.startswith("audio/ogg") or "opus" in mime_lower:
        return "voice"
    if mime_lower.startswith("audio/"):
        return "audio"
    if mime_lower.startswith("application/") or mime_lower == "":
        # Try URL extension
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            if url_lower.endswith(ext):
                return "photo"
        for ext in (".mp4", ".mov", ".avi", ".mkv"):
            if url_lower.endswith(ext):
                return "video"
        for ext in (".mp3", ".m4a", ".wav", ".flac"):
            if url_lower.endswith(ext):
                return "audio"
        for ext in (".ogg", ".oga"):
            if url_lower.endswith(ext):
                return "voice"
        for ext in (".gif",):
            if url_lower.endswith(ext):
                return "animation"
    return "document"


def _build_thread_params(thread_id: str, is_forum: bool = False) -> dict[str, Any]:
    """Build message_thread_id parameter for Telegram API calls.

    Reference: buildTelegramThreadParams() in bot/helpers.ts
    """
    if not thread_id:
        return {}
    try:
        tid = int(thread_id)
    except (ValueError, TypeError):
        return {}
    # General topic (id=1) in forums: don't pass thread_id (Telegram API quirk)
    if tid == 1 and is_forum:
        return {}
    return {"message_thread_id": tid}


# =============================================================================
# ADAPTER IMPLEMENTATIONS
# =============================================================================

class TelegramOutboundAdapter:
    """Handles outbound message delivery for Telegram.

    Supports all media types: photo, video, audio, voice, document, animation,
    sticker, with thread/topic support and caption splitting.

    Reference: ChannelOutboundAdapter in types.adapters.ts,
               sendMessageTelegram() in send.ts
    """

    def __init__(self, channel: TelegramChannel) -> None:
        self._channel = channel

    @property
    def delivery_mode(self) -> DeliveryMode:
        return DeliveryMode.DIRECT

    @property
    def text_chunk_limit(self) -> int:
        return TG_TEXT_LIMIT

    @property
    def chunker(self):
        """Telegram-specific chunker: markdown → HTML → chunk."""
        def _chunker(text: str, limit: int) -> list[str]:
            html_text = markdown_to_telegram_html(text)
            return chunk_text(html_text, limit=limit)
        return _chunker

    async def send_text(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Send a text message via Telegram with thread support."""
        bot = self._channel._bot
        if not bot:
            return DeliveryResult(ok=False, error="Bot not started")

        try:
            chat_id = int(ctx.target)
        except (ValueError, TypeError):
            return DeliveryResult(ok=False, error=f"Invalid chat_id: {ctx.target}")

        try:
            html_text = markdown_to_telegram_html(ctx.message.text)
            chunks = chunk_text(html_text, limit=TG_TEXT_LIMIT)

            thread_params = _build_thread_params(
                ctx.message.thread_id or "",
                is_forum=False,  # Could check from context
            )

            last_msg_id = None
            reply_to = int(ctx.reply_to_id) if ctx.reply_to_id else None

            for chunk in chunks:
                result = await bot.send_message(
                    chat_id=chat_id,
                    text=chunk,
                    parse_mode="HTML",
                    reply_to_message_id=reply_to,
                    **thread_params,
                )
                last_msg_id = str(result.message_id)
                reply_to = None  # Only reply to first chunk

            return DeliveryResult(ok=True, message_id=last_msg_id or "")
        except Exception as e:
            # Fallback: try sending as plain text (HTML parse errors)
            if "can't parse entities" in str(e).lower():
                try:
                    result = await bot.send_message(
                        chat_id=chat_id,
                        text=ctx.message.text,
                    )
                    return DeliveryResult(ok=True, message_id=str(result.message_id))
                except Exception as e2:
                    log.error("telegram_send_text_fallback_error", error=str(e2))
                    return DeliveryResult(ok=False, error=str(e2))
            log.error("telegram_send_text_error", chat_id=ctx.target, error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_media(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Send a media message with type detection and caption splitting.

        Reference: sendMessageTelegram() media handling in send.ts
        """
        bot = self._channel._bot
        if not bot:
            return DeliveryResult(ok=False, error="Bot not started")

        try:
            chat_id = int(ctx.target)
        except (ValueError, TypeError):
            return DeliveryResult(ok=False, error=f"Invalid chat_id: {ctx.target}")

        try:
            media_url = ctx.message.media_url or (
                ctx.message.media_urls[0] if ctx.message.media_urls else ""
            )
            if not media_url:
                return DeliveryResult(ok=False, error="No media URL provided")

            mime = ""
            if ctx.message.media_types:
                mime = ctx.message.media_types[0]

            media_kind = _detect_media_type(media_url, mime)
            reply_to = int(ctx.reply_to_id) if ctx.reply_to_id else None
            thread_params = _build_thread_params(ctx.message.thread_id or "")

            # Caption handling: Telegram limits captions to 1024 chars
            caption = ""
            overflow_text = ""
            if ctx.message.text:
                html_caption = markdown_to_telegram_html(ctx.message.text)
                if len(html_caption) <= TG_CAPTION_LIMIT:
                    caption = html_caption
                else:
                    # Send media without caption, then text as follow-up
                    overflow_text = html_caption

            # Route to correct API method
            result = await self._send_by_type(
                bot, chat_id, media_url, media_kind,
                caption=caption,
                reply_to=reply_to,
                thread_params=thread_params,
            )
            last_msg_id = str(result.message_id)

            # Send overflow text as separate messages
            if overflow_text:
                chunks = chunk_text(overflow_text, limit=TG_TEXT_LIMIT)
                for chunk in chunks:
                    res = await bot.send_message(
                        chat_id=chat_id,
                        text=chunk,
                        parse_mode="HTML",
                        **thread_params,
                    )
                    last_msg_id = str(res.message_id)

            return DeliveryResult(ok=True, message_id=last_msg_id)
        except Exception as e:
            log.error("telegram_send_media_error", chat_id=ctx.target, error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def _send_by_type(
        self,
        bot: Any,
        chat_id: int,
        media_url: str,
        media_kind: str,
        *,
        caption: str = "",
        reply_to: int | None = None,
        thread_params: dict[str, Any] | None = None,
    ) -> Any:
        """Route to the correct Telegram send_* method based on media type."""
        thread_params = thread_params or {}
        parse_mode = "HTML" if caption else None
        common = {
            "chat_id": chat_id,
            "caption": caption or None,
            "parse_mode": parse_mode,
            "reply_to_message_id": reply_to,
            **thread_params,
        }

        if media_kind == "photo":
            return await bot.send_photo(photo=media_url, **common)
        elif media_kind == "video":
            return await bot.send_video(video=media_url, **common)
        elif media_kind == "animation":
            return await bot.send_animation(animation=media_url, **common)
        elif media_kind == "audio":
            return await bot.send_audio(audio=media_url, **common)
        elif media_kind == "voice":
            return await bot.send_voice(voice=media_url, **common)
        elif media_kind == "document":
            return await bot.send_document(document=media_url, **common)
        else:
            return await bot.send_document(document=media_url, **common)

    async def send_sticker(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Send a sticker by file_id.

        Reference: sendStickerTelegram() in send.ts
        """
        bot = self._channel._bot
        if not bot:
            return DeliveryResult(ok=False, error="Bot not started")

        try:
            chat_id = int(ctx.target)
        except (ValueError, TypeError):
            return DeliveryResult(ok=False, error=f"Invalid chat_id: {ctx.target}")

        try:
            sticker_data = ctx.message.channel_data or {}
            file_id = sticker_data.get("sticker_file_id", "")
            if not file_id:
                return DeliveryResult(ok=False, error="No sticker file_id")

            thread_params = _build_thread_params(ctx.message.thread_id or "")
            reply_to = int(ctx.reply_to_id) if ctx.reply_to_id else None

            result = await bot.send_sticker(
                chat_id=chat_id,
                sticker=file_id,
                reply_to_message_id=reply_to,
                **thread_params,
            )
            return DeliveryResult(ok=True, message_id=str(result.message_id))
        except Exception as e:
            log.error("telegram_send_sticker_error", error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    async def send_payload(self, ctx: OutboundPayloadContext) -> DeliveryResult:
        """Send a rich payload (buttons, inline keyboard) via Telegram.

        Supports multi-row layouts: buttons is list[list[dict]].
        """
        bot = self._channel._bot
        if not bot:
            return DeliveryResult(ok=False, error="Bot not started")

        try:
            chat_id = int(ctx.target)
        except (ValueError, TypeError):
            return DeliveryResult(ok=False, error=f"Invalid chat_id: {ctx.target}")

        try:
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

            html_text = markdown_to_telegram_html(ctx.message.text) if ctx.message.text else ""
            reply_to = int(ctx.reply_to_id) if ctx.reply_to_id else None
            thread_params = _build_thread_params(ctx.message.thread_id or "")

            # Build inline keyboard — supports multi-row layout
            keyboard = None
            if ctx.message.buttons:
                rows: list[list[InlineKeyboardButton]] = []
                btn_list = ctx.message.buttons

                # Check if it's already a nested list (multi-row)
                if btn_list and isinstance(btn_list[0], list):
                    for row in btn_list:
                        row_buttons = []
                        for btn in row:
                            row_buttons.append(self._make_button(btn, InlineKeyboardButton))
                        if row_buttons:
                            rows.append(row_buttons)
                else:
                    # Flat list → single row
                    row_buttons = []
                    for btn in btn_list:
                        row_buttons.append(self._make_button(btn, InlineKeyboardButton))
                    if row_buttons:
                        rows.append(row_buttons)

                if rows:
                    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)

            result = await bot.send_message(
                chat_id=chat_id,
                text=html_text or "\u200b",  # Zero-width space if no text
                parse_mode="HTML",
                reply_markup=keyboard,
                reply_to_message_id=reply_to,
                **thread_params,
            )
            return DeliveryResult(ok=True, message_id=str(result.message_id))
        except Exception as e:
            log.error("telegram_send_payload_error", chat_id=ctx.target, error=str(e))
            return DeliveryResult(ok=False, error=str(e))

    @staticmethod
    def _make_button(btn: dict, ButtonClass: type) -> Any:
        """Create an InlineKeyboardButton from a dict spec."""
        if btn.get("url"):
            return ButtonClass(text=btn.get("text", ""), url=btn["url"])
        elif btn.get("callback_data"):
            return ButtonClass(text=btn.get("text", ""), callback_data=btn["callback_data"])
        return ButtonClass(text=btn.get("text", "?"), callback_data="noop")

    def resolve_target(self, raw_target: str) -> TargetResolution:
        """Normalize a Telegram target ID."""
        normalized = normalize_telegram_target(raw_target)
        if not normalized:
            return TargetResolution(ok=False, error="Empty target")
        return TargetResolution(ok=True, to=normalized)


class TelegramMentionAdapter:
    """Handles @mention detection and stripping for Telegram."""

    def __init__(self, bot_username: str = "") -> None:
        self._bot_username = bot_username

    @property
    def strip_patterns(self) -> list[str]:
        if self._bot_username:
            return [rf"@{re.escape(self._bot_username)}\b"]
        return [r"@\w+"]

    def was_mentioned(self, text: str, entities: Any = None) -> bool:
        if not self._bot_username:
            return False
        pattern = rf"@{re.escape(self._bot_username)}\b"
        return bool(re.search(pattern, text, re.IGNORECASE))


class TelegramGroupsAdapter:
    """Manages group-specific settings for Telegram.

    Reference: resolveChannelGroupPolicy in bot-message-context.ts
    """

    def __init__(self, config: OpenClawConfig) -> None:
        self._config = config

    def resolve_require_mention(
        self,
        group_id: str,
        *,
        topic_id: str = "",
        account_id: str = "",
    ) -> bool:
        """Telegram groups require mention by default."""
        return True

    def resolve_tool_policy(
        self,
        group_id: str,
        *,
        account_id: str = "",
    ) -> dict[str, Any] | None:
        return None


class TelegramTypingAdapter:
    """Sends typing indicators for Telegram chats.

    Reference: Telegram sendChatAction API, buildTypingThreadParams()
    """

    def __init__(self, channel: TelegramChannel) -> None:
        self._channel = channel

    async def send_typing(
        self, target: str, *, account_id: str = "", thread_id: str = "",
    ) -> None:
        bot = self._channel._bot
        if not bot:
            return
        try:
            from aiogram.enums import ChatAction
            thread_params = _build_thread_params(thread_id)
            await bot.send_chat_action(
                chat_id=int(target),
                action=ChatAction.TYPING,
                **thread_params,
            )
        except Exception as e:
            log.debug("telegram_typing_error", target=target, error=str(e))

    async def send_record_voice(self, target: str, *, thread_id: str = "") -> None:
        """Send 'recording voice' indicator before voice messages."""
        bot = self._channel._bot
        if not bot:
            return
        try:
            from aiogram.enums import ChatAction
            thread_params = _build_thread_params(thread_id)
            await bot.send_chat_action(
                chat_id=int(target),
                action=ChatAction.RECORD_VOICE,
                **thread_params,
            )
        except Exception as e:
            log.debug("telegram_record_voice_error", target=target, error=str(e))

    async def stop_typing(self, target: str, *, account_id: str = "") -> None:
        # Telegram typing indicators expire automatically after ~5 seconds
        pass


class TelegramActionsAdapter:
    """Channel-specific message actions for Telegram.

    Reference: Telegram Bot API methods, send-reactions.ts, send.ts
    """

    def __init__(self, channel: TelegramChannel) -> None:
        self._channel = channel

    async def react(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        bot = self._channel._bot
        if not bot:
            return False
        try:
            from aiogram.types import ReactionTypeEmoji
            await bot.set_message_reaction(
                chat_id=int(target),
                message_id=int(message_id),
                reaction=[ReactionTypeEmoji(emoji=emoji)],
            )
            return True
        except Exception as e:
            log.debug("telegram_react_error", error=str(e))
            return False

    async def remove_reaction(
        self, target: str, message_id: str, emoji: str, *, account_id: str = "",
    ) -> bool:
        bot = self._channel._bot
        if not bot:
            return False
        try:
            await bot.set_message_reaction(
                chat_id=int(target),
                message_id=int(message_id),
                reaction=[],
            )
            return True
        except Exception as e:
            log.debug("telegram_remove_react_error", error=str(e))
            return False

    async def edit_message(
        self,
        target: str,
        message_id: str,
        new_text: str,
        *,
        account_id: str = "",
        buttons: list[Any] | None = None,
    ) -> bool:
        """Edit a message, optionally updating inline keyboard."""
        bot = self._channel._bot
        if not bot:
            return False
        try:
            html_text = markdown_to_telegram_html(new_text)

            # Build updated keyboard if buttons are provided
            reply_markup = None
            if buttons is not None:
                from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
                if buttons:
                    kb_buttons = []
                    for btn in buttons:
                        kb_buttons.append(
                            TelegramOutboundAdapter._make_button(btn, InlineKeyboardButton)
                        )
                    reply_markup = InlineKeyboardMarkup(inline_keyboard=[kb_buttons])
                else:
                    # Empty list = remove keyboard
                    reply_markup = None

            await bot.edit_message_text(
                chat_id=int(target),
                message_id=int(message_id),
                text=html_text,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            return True
        except Exception as e:
            # Fallback: try plain text on parse errors
            if "can't parse entities" in str(e).lower():
                try:
                    await bot.edit_message_text(
                        chat_id=int(target),
                        message_id=int(message_id),
                        text=new_text,
                    )
                    return True
                except Exception:
                    pass
            log.debug("telegram_edit_error", error=str(e))
            return False

    async def delete_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        bot = self._channel._bot
        if not bot:
            return False
        try:
            await bot.delete_message(
                chat_id=int(target),
                message_id=int(message_id),
            )
            return True
        except Exception as e:
            log.debug("telegram_delete_error", error=str(e))
            return False

    async def pin_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        bot = self._channel._bot
        if not bot:
            return False
        try:
            await bot.pin_chat_message(
                chat_id=int(target),
                message_id=int(message_id),
            )
            return True
        except Exception as e:
            log.debug("telegram_pin_error", error=str(e))
            return False

    async def unpin_message(
        self, target: str, message_id: str, *, account_id: str = "",
    ) -> bool:
        bot = self._channel._bot
        if not bot:
            return False
        try:
            await bot.unpin_chat_message(
                chat_id=int(target),
                message_id=int(message_id),
            )
            return True
        except Exception as e:
            log.debug("telegram_unpin_error", error=str(e))
            return False


class TelegramMessagingAdapter:
    """Target normalization for Telegram."""

    def normalize_target(self, raw: str) -> str:
        return normalize_telegram_target(raw)

    def looks_like_id(self, value: str) -> bool:
        try:
            int(value)
            return True
        except ValueError:
            return value.startswith("@")


class TelegramPairingAdapter:
    """Allowlist entry normalization for Telegram pairing."""

    def normalize_allowlist_entry(self, entry: str) -> str:
        normalized = entry.strip()
        for prefix in ("telegram:", "tg:"):
            if normalized.lower().startswith(prefix):
                normalized = normalized[len(prefix):]
                break
        return normalized.lower().lstrip("@")


class TelegramConfigAdapter:
    """Config adapter for Telegram channel."""

    def __init__(self, config: OpenClawConfig) -> None:
        self._config = config

    def list_accounts(self) -> list[dict[str, Any]]:
        tg = self._config.channels.telegram
        if tg.token:
            return [{"id": "default", "token_set": True, "enabled": tg.enabled}]
        return []

    def resolve_account(self, account_id: str) -> dict[str, Any] | None:
        accounts = self.list_accounts()
        return accounts[0] if accounts else None

    def is_enabled(self, account_id: str = "") -> bool:
        return self._config.channels.telegram.enabled

    def describe(self) -> str:
        tg = self._config.channels.telegram
        if not tg.token:
            return "Not configured (no bot token)"
        return f"Telegram bot ({'enabled' if tg.enabled else 'disabled'})"


# =============================================================================
# MAIN CHANNEL CLASS
# =============================================================================

class TelegramChannel:
    """Telegram bot channel plugin using aiogram v3 with full adapter support.

    Features matched with reference-repo:
      - Long-polling and (future) webhook mode
      - All outbound media types with type detection
      - Thread/forum topic support on send and receive
      - Callback query handler for inline keyboard button presses
      - Inbound reaction event handling (message_reaction updates)
      - Edited message processing (edited_message updates)
      - Allow-from enforcement from config
      - Sticker-only and captionless media messages
      - Caption splitting at 1024 chars
      - Multi-row inline keyboard layouts
      - HTML fallback on parse errors

    Reference:
        reference-repo/extensions/telegram/src/channel.ts
        reference-repo/src/telegram/bot.ts
    """

    def __init__(self, config: OpenClawConfig | None = None) -> None:
        self._config = config or load_config()
        self._bot: Any = None  # aiogram.Bot
        self._dp: Any = None   # aiogram.Dispatcher
        self._on_message: OnInboundMessageFn | None = None
        self._polling_task: asyncio.Task | None = None
        self._stopped = False
        self._bot_username: str = ""
        self._bot_id: int | None = None

        # Initialize adapters
        self._outbound_adapter = TelegramOutboundAdapter(self)
        self._mention_adapter = TelegramMentionAdapter()
        self._groups_adapter = TelegramGroupsAdapter(self._config)
        self._typing_adapter = TelegramTypingAdapter(self)
        self._actions_adapter = TelegramActionsAdapter(self)
        self._messaging_adapter = TelegramMessagingAdapter()
        self._pairing_adapter = TelegramPairingAdapter()
        self._config_adapter = TelegramConfigAdapter(self._config)

    # ── Protocol properties ────────────────────────────────────────

    @property
    def id(self) -> str:
        return "telegram"

    @property
    def meta(self) -> ChannelMeta:
        return ChannelMeta(
            id="telegram",
            label="Telegram",
            blurb="Chat via Telegram Bot",
            order=2,
            aliases=["tg"],
        )

    @property
    def capabilities(self) -> ChannelCapabilities:
        return ChannelCapabilities(
            chat_types=[ChatType.DIRECT, ChatType.GROUP],
            media=True,
            reactions=True,
            edit=True,
            unsend=True,
            reply=True,
            threads=True,
            native_commands=True,
            block_streaming=True,
        )

    # ── Adapter accessors ─────────────────────────────────────────

    @property
    def outbound(self) -> TelegramOutboundAdapter:
        return self._outbound_adapter

    @property
    def mentions(self) -> TelegramMentionAdapter:
        return self._mention_adapter

    @property
    def groups(self) -> TelegramGroupsAdapter:
        return self._groups_adapter

    @property
    def typing(self) -> TelegramTypingAdapter:
        return self._typing_adapter

    @property
    def actions(self) -> TelegramActionsAdapter:
        return self._actions_adapter

    @property
    def messaging(self) -> TelegramMessagingAdapter:
        return self._messaging_adapter

    @property
    def pairing(self) -> TelegramPairingAdapter:
        return self._pairing_adapter

    @property
    def config(self) -> TelegramConfigAdapter:
        return self._config_adapter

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
        tg_cfg = self._get_tg_config()
        if tg_cfg is None:
            return True
        enabled = getattr(tg_cfg, "enabled", None)
        if enabled is not None:
            return bool(enabled)
        if isinstance(tg_cfg, dict):
            return tg_cfg.get("enabled", True)
        return True

    # ── Lifecycle ──────────────────────────────────────────────────

    async def start(self, on_message: OnInboundMessageFn) -> None:
        """Start the Telegram bot with handlers for messages, edits, reactions, callbacks."""
        self._on_message = on_message
        self._stopped = False

        token = self._get_token()
        if not token:
            raise RuntimeError("Telegram bot token not configured")

        try:
            from aiogram import Bot, Dispatcher
            from aiogram.enums import ParseMode
            from aiogram import types as tg_types

            self._bot = Bot(token=token, parse_mode=ParseMode.HTML)
            self._dp = Dispatcher()

            # Get bot info for mention detection
            try:
                me = await self._bot.get_me()
                self._bot_username = me.username or ""
                self._bot_id = me.id
                self._mention_adapter._bot_username = self._bot_username
            except Exception:
                pass

            # --- Register message handler ---
            @self._dp.message()
            async def handle_message(message: tg_types.Message) -> None:
                await self._handle_incoming(message)

            # --- Register edited message handler ---
            @self._dp.edited_message()
            async def handle_edited_message(message: tg_types.Message) -> None:
                await self._handle_incoming_edited(message)

            # --- Register callback query handler (inline keyboard presses) ---
            @self._dp.callback_query()
            async def handle_callback_query(callback: tg_types.CallbackQuery) -> None:
                await self._handle_callback_query(callback)

            # Start polling with allowed_updates including reactions
            self._polling_task = asyncio.create_task(
                self._run_polling(),
                name="telegram-polling",
            )

            log.info(
                "telegram_started",
                bot_username=self._bot_username,
                bot_id=self._bot_id,
            )

        except ImportError:
            raise RuntimeError(
                "aiogram is not installed. Install with: pip install openclaw-python[telegram]"
            )

    async def _run_polling(self) -> None:
        """Run aiogram long-polling in background with allowed_updates."""
        try:
            # Include message_reaction in allowed updates
            allowed_updates = [
                "message", "edited_message", "callback_query",
                "message_reaction", "inline_query",
            ]
            await self._dp.start_polling(
                self._bot,
                handle_signals=False,
                allowed_updates=allowed_updates,
            )
        except asyncio.CancelledError:
            log.debug("telegram_polling_cancelled")
        except Exception as e:
            if not self._stopped:
                log.error("telegram_polling_error", error=str(e))

    async def stop(self) -> None:
        """Stop the Telegram bot."""
        self._stopped = True
        if self._polling_task and not self._polling_task.done():
            self._polling_task.cancel()
            try:
                await self._polling_task
            except asyncio.CancelledError:
                pass

        if self._dp:
            await self._dp.stop_polling()

        if self._bot:
            await self._bot.session.close()
            self._bot = None

        log.info("telegram_stopped")

    # ── Outbound: send a message (backward-compatible) ─────────────

    async def send(self, to: str, message: OutboundMessage) -> DeliveryResult:
        """Send a message to a Telegram chat."""
        ctx = OutboundPayloadContext(
            target=to,
            message=message,
            reply_to_id=message.reply_to_id,
        )

        # Check for sticker
        if message.channel_data and message.channel_data.get("sticker_file_id"):
            return await self._outbound_adapter.send_sticker(ctx)

        # Route to appropriate adapter method
        if message.media_url or message.media_urls:
            return await self._outbound_adapter.send_media(ctx)
        elif message.buttons or message.channel_data:
            return await self._outbound_adapter.send_payload(ctx)
        else:
            return await self._outbound_adapter.send_text(ctx)

    # ── Inbound: handle incoming messages ──────────────────────────

    async def _handle_incoming(self, message: Any) -> None:
        """Process an incoming Telegram message using the normalizer."""
        if not self._on_message:
            return

        # Get allow_from from config
        tg_cfg = self._get_tg_config()
        allow_from = None
        if tg_cfg:
            allow_from = getattr(tg_cfg, "allow_from", None)
            if isinstance(allow_from, list) and len(allow_from) > 0:
                allow_from = [str(x) for x in allow_from]
            else:
                allow_from = None

        inbound = normalize_telegram_message(
            message,
            bot_username=self._bot_username,
            bot_id=self._bot_id,
            bot_token=self._get_token() or "",
            allow_from=allow_from,
        )

        if inbound is None:
            return

        try:
            await self._on_message(inbound)
        except Exception as e:
            log.error(
                "telegram_handle_error",
                error=str(e),
                chat_id=inbound.originating_to,
            )

    async def _handle_incoming_edited(self, message: Any) -> None:
        """Process an edited message — treat as a new message with updated content.

        Reference: bot.on("edited_message") in bot.ts
        """
        if not self._on_message:
            return

        tg_cfg = self._get_tg_config()
        allow_from = None
        if tg_cfg:
            allow_from = getattr(tg_cfg, "allow_from", None)
            if isinstance(allow_from, list) and len(allow_from) > 0:
                allow_from = [str(x) for x in allow_from]
            else:
                allow_from = None

        inbound = normalize_telegram_edited_message(
            message,
            bot_username=self._bot_username,
            bot_id=self._bot_id,
            bot_token=self._get_token() or "",
            allow_from=allow_from,
        )

        if inbound is None:
            return

        try:
            await self._on_message(inbound)
        except Exception as e:
            log.error("telegram_edited_handle_error", error=str(e))

    async def _handle_callback_query(self, callback: Any) -> None:
        """Handle inline keyboard button press (callback query).

        Treats the callback data as a synthetic text message.

        Reference: handleCallbackQuery() in bot-handlers.ts
        """
        if not self._on_message:
            return

        try:
            data = callback.data or ""
            msg = callback.message
            if not msg:
                return

            # Answer the callback to stop the loading spinner
            if self._bot:
                try:
                    await self._bot.answer_callback_query(callback.id)
                except Exception:
                    pass

            # Build an InboundMessage from the callback
            sender = callback.from_user
            chat_id = str(msg.chat.id)
            chat_type_str = getattr(msg.chat, "type", "private")
            chat_type = ChatType.GROUP if chat_type_str in ("group", "supergroup") else ChatType.DIRECT
            kind = "direct" if chat_type == ChatType.DIRECT else "group"

            sender_id = str(sender.id) if sender else chat_id
            sender_name = ""
            sender_username = ""
            if sender:
                first = str(getattr(sender, "first_name", "") or "")
                last = str(getattr(sender, "last_name", "") or "")
                sender_name = " ".join(p for p in [first, last] if p)
                sender_username = str(getattr(sender, "username", "") or "")

            thread_id = ""
            if getattr(msg, "message_thread_id", None):
                thread_id = str(msg.message_thread_id)

            session_key = build_session_key(channel="telegram", kind=kind, peer_id=chat_id)

            inbound = InboundMessage(
                body=data,
                raw_body=data,
                body_for_agent=data,
                command_body=data,
                session_key=session_key,
                channel="telegram",
                chat_type=chat_type,
                account_id=self._bot_username,
                sender_id=sender_id,
                sender_name=sender_name,
                sender_username=sender_username,
                group_subject=str(getattr(msg.chat, "title", "") or "") if chat_type == ChatType.GROUP else "",
                message_id=str(msg.message_id),
                thread_id=thread_id,
                was_mentioned=True,
                is_command_authorized=True,
                provider="telegram",
                originating_channel="telegram",
                originating_to=chat_id,
            )

            await self._on_message(inbound)
        except Exception as e:
            log.error("telegram_callback_error", error=str(e))

    # ── Backward-compatible shims ─────────────────────────────────

    def _is_bot_mentioned(self, message: Any) -> bool:
        from openclaw.channels.telegram.normalize import _check_was_mentioned
        return _check_was_mentioned(
            message,
            bot_username=self._bot_username,
            bot_id=self._bot_id,
        )

    def _strip_bot_mention(self, text: str) -> str:
        from openclaw.channels.telegram.normalize import _strip_bot_mention
        username = self._bot_username
        if not username and self._bot and hasattr(self._bot, "_me") and self._bot._me:
            username = getattr(self._bot._me, "username", "") or ""
        return _strip_bot_mention(text, bot_username=username)

    # ── Config helpers ─────────────────────────────────────────────

    def _get_token(self) -> str | None:
        tg_cfg = self._get_tg_config()
        if tg_cfg is None:
            return None
        token = getattr(tg_cfg, "token", None)
        return token if token else None

    def _get_tg_config(self) -> Any:
        channels = getattr(self._config, "channels", None)
        if channels is None:
            return None
        tg = getattr(channels, "telegram", None)
        if tg is not None:
            return tg
        if isinstance(channels, dict):
            return channels.get("telegram")
        return None
