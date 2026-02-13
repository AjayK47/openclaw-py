"""
Tests for the new channel system: adapters, normalizers, outbound pipeline,
mention gating, typing, ack reactions, message queue, and all channel implementations.
"""

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


# =============================================================================
# ADAPTER PROTOCOL TESTS
# =============================================================================

class TestAdapterTypes:
    """Test adapter type definitions and data classes."""

    def test_delivery_mode_enum(self):
        from openclaw.channels.adapters import DeliveryMode
        assert DeliveryMode.DIRECT == "direct"
        assert DeliveryMode.GATEWAY == "gateway"
        assert DeliveryMode.HYBRID == "hybrid"

    def test_dm_policy_enum(self):
        from openclaw.channels.adapters import DmPolicy
        assert DmPolicy.OPEN == "open"
        assert DmPolicy.PAIRING == "pairing"
        assert DmPolicy.ALLOWLIST == "allowlist"

    def test_reply_to_mode_enum(self):
        from openclaw.channels.adapters import ReplyToMode
        assert ReplyToMode.FIRST == "first"
        assert ReplyToMode.ALL == "all"
        assert ReplyToMode.OFF == "off"

    def test_ack_reaction_scope_enum(self):
        from openclaw.channels.adapters import AckReactionScope
        assert AckReactionScope.ALL == "all"
        assert AckReactionScope.OFF == "off"
        assert AckReactionScope.GROUP_MENTIONS == "group-mentions"

    def test_dm_policy_result(self):
        from openclaw.channels.adapters import DmPolicyResult, DmPolicy
        result = DmPolicyResult(policy=DmPolicy.ALLOWLIST, allow_from=["user1"])
        assert result.policy == DmPolicy.ALLOWLIST
        assert result.allow_from == ["user1"]

    def test_outbound_payload_context(self):
        from openclaw.channels.adapters import OutboundPayloadContext
        from openclaw.channels.base import OutboundMessage
        msg = OutboundMessage(text="hello")
        ctx = OutboundPayloadContext(target="123", message=msg, session_key="sk")
        assert ctx.target == "123"
        assert ctx.message.text == "hello"

    def test_target_resolution(self):
        from openclaw.channels.adapters import TargetResolution
        ok = TargetResolution(ok=True, to="12345")
        fail = TargetResolution(ok=False, error="bad")
        assert ok.ok is True
        assert fail.ok is False

    def test_coalesce_defaults(self):
        from openclaw.channels.adapters import CoalesceDefaults
        d = CoalesceDefaults()
        assert d.max_chars == 1500
        assert d.idle_ms == 1000


# =============================================================================
# INBOUND MESSAGE TESTS
# =============================================================================

class TestInboundMessageExpanded:
    """Test the expanded InboundMessage with all new fields."""

    def test_new_fields_have_defaults(self):
        from openclaw.channels.base import InboundMessage
        msg = InboundMessage(body="hi")
        assert msg.body_for_agent == ""
        assert msg.sender_e164 == ""
        assert msg.group_subject == ""
        assert msg.group_channel == ""
        assert msg.group_space == ""
        assert msg.reply_to_body == ""
        assert msg.forwarded_from == ""
        assert msg.forwarded_from_name == ""
        assert msg.media_types == []
        assert msg.media_paths == []
        assert msg.sticker is None
        assert msg.provider == ""
        assert msg.originating_channel == ""
        assert msg.inbound_history == []

    def test_full_construction(self):
        from openclaw.channels.base import InboundMessage, ChatType
        msg = InboundMessage(
            body="hello",
            raw_body="@bot hello",
            body_for_agent="hello",
            command_body="hello",
            session_key="agent:main:telegram:direct:123",
            channel="telegram",
            chat_type=ChatType.GROUP,
            sender_id="456",
            sender_name="John",
            sender_username="john_doe",
            sender_e164="+1234567890",
            group_subject="My Group",
            message_id="789",
            thread_id="101",
            reply_to_id="100",
            reply_to_body="previous msg",
            was_mentioned=True,
            forwarded_from="999",
            forwarded_from_name="Jane",
            media_urls=["https://example.com/photo.jpg"],
            media_types=["image/jpeg"],
            sticker={"emoji": "😀"},
            provider="telegram",
            originating_channel="telegram",
            originating_to="123",
        )
        assert msg.sender_e164 == "+1234567890"
        assert msg.group_subject == "My Group"
        assert msg.reply_to_body == "previous msg"
        assert msg.forwarded_from == "999"
        assert msg.sticker == {"emoji": "😀"}
        assert msg.media_types == ["image/jpeg"]


# =============================================================================
# MENTION GATING TESTS
# =============================================================================

class TestMentionGating:
    """Test mention gating logic."""

    def test_skip_when_not_mentioned_in_group(self):
        from openclaw.channels.mention_gating import resolve_mention_gating, MentionGateParams
        result = resolve_mention_gating(MentionGateParams(
            require_mention=True,
            can_detect_mention=True,
            was_mentioned=False,
        ))
        assert result.should_skip is True
        assert result.effective_was_mentioned is False

    def test_dont_skip_when_mentioned(self):
        from openclaw.channels.mention_gating import resolve_mention_gating, MentionGateParams
        result = resolve_mention_gating(MentionGateParams(
            require_mention=True,
            can_detect_mention=True,
            was_mentioned=True,
        ))
        assert result.should_skip is False
        assert result.effective_was_mentioned is True

    def test_implicit_mention_in_dms(self):
        from openclaw.channels.mention_gating import resolve_mention_gating, MentionGateParams
        result = resolve_mention_gating(MentionGateParams(
            require_mention=True,
            can_detect_mention=True,
            was_mentioned=False,
            implicit_mention=True,
        ))
        assert result.should_skip is False

    def test_bypass_mention_for_commands(self):
        from openclaw.channels.mention_gating import resolve_mention_gating, MentionGateParams
        result = resolve_mention_gating(MentionGateParams(
            require_mention=True,
            can_detect_mention=True,
            was_mentioned=False,
            should_bypass_mention=True,
        ))
        assert result.should_skip is False

    def test_no_gating_when_not_required(self):
        from openclaw.channels.mention_gating import resolve_mention_gating, MentionGateParams
        result = resolve_mention_gating(MentionGateParams(
            require_mention=False,
            can_detect_mention=True,
            was_mentioned=False,
        ))
        assert result.should_skip is False

    def test_no_gating_when_cant_detect(self):
        from openclaw.channels.mention_gating import resolve_mention_gating, MentionGateParams
        result = resolve_mention_gating(MentionGateParams(
            require_mention=True,
            can_detect_mention=False,
            was_mentioned=False,
        ))
        assert result.should_skip is False

    def test_should_gate_message_dm(self):
        from openclaw.channels.mention_gating import should_gate_message
        from openclaw.channels.base import InboundMessage, ChatType
        msg = InboundMessage(body="hi", chat_type=ChatType.DIRECT)
        assert should_gate_message(msg) is False

    def test_should_gate_message_group_not_mentioned(self):
        from openclaw.channels.mention_gating import should_gate_message
        from openclaw.channels.base import InboundMessage, ChatType
        msg = InboundMessage(body="hi", chat_type=ChatType.GROUP, was_mentioned=False)
        assert should_gate_message(msg) is True

    def test_should_gate_message_group_mentioned(self):
        from openclaw.channels.mention_gating import should_gate_message
        from openclaw.channels.base import InboundMessage, ChatType
        msg = InboundMessage(body="hi", chat_type=ChatType.GROUP, was_mentioned=True)
        assert should_gate_message(msg) is False

    def test_with_bypass(self):
        from openclaw.channels.mention_gating import resolve_mention_gating_with_bypass, MentionGateParams
        params = MentionGateParams(
            require_mention=True,
            can_detect_mention=True,
            was_mentioned=False,
        )
        result = resolve_mention_gating_with_bypass(params, is_authorized_command=True)
        assert result.should_skip is False

    def test_strip_mention_patterns(self):
        from openclaw.channels.mention_gating import strip_mention_patterns
        result = strip_mention_patterns("@bot hello world", [r"@bot\b"])
        assert result == "hello world"

    def test_strip_multiple_patterns(self):
        from openclaw.channels.mention_gating import strip_mention_patterns
        result = strip_mention_patterns("<@123> hello <@456>", [r"<@\d+>"])
        assert result == "hello"


# =============================================================================
# TYPING INDICATOR TESTS
# =============================================================================

class TestTypingController:
    """Test typing indicator lifecycle."""

    @pytest.mark.asyncio
    async def test_start_stop(self):
        from openclaw.channels.typing import TypingController
        channel = MagicMock()
        channel.typing = AsyncMock()
        channel.typing.send_typing = AsyncMock()
        channel.typing.stop_typing = AsyncMock()

        controller = TypingController(channel, "123", interval=0.1)
        await controller.start()
        await asyncio.sleep(0.15)
        await controller.stop()

        channel.typing.send_typing.assert_called()
        channel.typing.stop_typing.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_typing_adapter(self):
        from openclaw.channels.typing import TypingController
        channel = MagicMock(spec=[])  # No typing attribute
        controller = TypingController(channel, "123")
        await controller.start()
        await controller.stop()
        # Should not raise

    @pytest.mark.asyncio
    async def test_context_manager(self):
        from openclaw.channels.typing import TypingController
        channel = MagicMock()
        channel.typing = AsyncMock()
        channel.typing.send_typing = AsyncMock()
        channel.typing.stop_typing = AsyncMock()

        async with TypingController(channel, "123", interval=0.1):
            await asyncio.sleep(0.05)

        channel.typing.stop_typing.assert_called()


# =============================================================================
# ACK REACTIONS TESTS
# =============================================================================

class TestAckReactions:
    """Test ack reaction logic."""

    def test_should_ack_off(self):
        from openclaw.channels.ack_reactions import should_ack_reaction
        from openclaw.channels.adapters import AckReactionScope
        assert should_ack_reaction(scope=AckReactionScope.OFF) is False

    def test_should_ack_all(self):
        from openclaw.channels.ack_reactions import should_ack_reaction
        from openclaw.channels.adapters import AckReactionScope
        assert should_ack_reaction(scope=AckReactionScope.ALL) is True

    def test_should_ack_direct_only(self):
        from openclaw.channels.ack_reactions import should_ack_reaction
        from openclaw.channels.adapters import AckReactionScope
        from openclaw.channels.base import ChatType
        assert should_ack_reaction(scope=AckReactionScope.DIRECT, chat_type=ChatType.DIRECT) is True
        assert should_ack_reaction(scope=AckReactionScope.DIRECT, chat_type=ChatType.GROUP) is False

    def test_should_ack_group_mentions(self):
        from openclaw.channels.ack_reactions import should_ack_reaction
        from openclaw.channels.adapters import AckReactionScope
        from openclaw.channels.base import ChatType
        assert should_ack_reaction(
            scope=AckReactionScope.GROUP_MENTIONS,
            chat_type=ChatType.GROUP,
            was_mentioned=True,
            require_mention=True,
        ) is True
        assert should_ack_reaction(
            scope=AckReactionScope.GROUP_MENTIONS,
            chat_type=ChatType.GROUP,
            was_mentioned=False,
        ) is False

    @pytest.mark.asyncio
    async def test_send_ack_reaction(self):
        from openclaw.channels.ack_reactions import send_ack_reaction
        channel = MagicMock()
        channel.actions = AsyncMock()
        channel.actions.react = AsyncMock(return_value=True)

        result = await send_ack_reaction(channel, "123", "msg1")
        assert result is True
        channel.actions.react.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_ack_no_actions(self):
        from openclaw.channels.ack_reactions import send_ack_reaction
        channel = MagicMock(spec=[])
        result = await send_ack_reaction(channel, "123", "msg1")
        assert result is False


# =============================================================================
# MESSAGE QUEUE TESTS
# =============================================================================

class TestMessageQueue:
    """Test message debouncing queue."""

    @pytest.mark.asyncio
    async def test_single_message_dispatched(self):
        from openclaw.channels.message_queue import ChannelMessageQueue
        from openclaw.channels.base import InboundMessage

        handler = AsyncMock()
        queue = ChannelMessageQueue(debounce_ms=100)
        queue.set_handler(handler)

        msg = InboundMessage(body="hello", session_key="sk1")
        await queue.enqueue(msg)
        await asyncio.sleep(0.2)

        handler.assert_called_once()
        call_msg = handler.call_args[0][0]
        assert call_msg.body == "hello"

    @pytest.mark.asyncio
    async def test_messages_merged(self):
        from openclaw.channels.message_queue import ChannelMessageQueue
        from openclaw.channels.base import InboundMessage

        handler = AsyncMock()
        queue = ChannelMessageQueue(debounce_ms=200)
        queue.set_handler(handler)

        await queue.enqueue(InboundMessage(body="msg1", session_key="sk1"))
        await queue.enqueue(InboundMessage(body="msg2", session_key="sk1"))
        await asyncio.sleep(0.4)

        handler.assert_called_once()
        call_msg = handler.call_args[0][0]
        assert "msg1" in call_msg.body
        assert "msg2" in call_msg.body

    @pytest.mark.asyncio
    async def test_no_session_key_immediate(self):
        from openclaw.channels.message_queue import ChannelMessageQueue
        from openclaw.channels.base import InboundMessage

        handler = AsyncMock()
        queue = ChannelMessageQueue(debounce_ms=1000)
        queue.set_handler(handler)

        msg = InboundMessage(body="hello", session_key="")
        await queue.enqueue(msg)
        # Should dispatch immediately (no debounce without session key)
        handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_flush_all(self):
        from openclaw.channels.message_queue import ChannelMessageQueue
        from openclaw.channels.base import InboundMessage

        handler = AsyncMock()
        queue = ChannelMessageQueue(debounce_ms=5000)
        queue.set_handler(handler)

        await queue.enqueue(InboundMessage(body="pending", session_key="sk1"))
        assert queue.pending_count == 1

        await queue.flush_all()
        handler.assert_called_once()
        assert queue.pending_count == 0

    @pytest.mark.asyncio
    async def test_different_sessions_separate(self):
        from openclaw.channels.message_queue import ChannelMessageQueue
        from openclaw.channels.base import InboundMessage

        handler = AsyncMock()
        queue = ChannelMessageQueue(debounce_ms=100)
        queue.set_handler(handler)

        await queue.enqueue(InboundMessage(body="a", session_key="sk1"))
        await queue.enqueue(InboundMessage(body="b", session_key="sk2"))
        await asyncio.sleep(0.3)

        assert handler.call_count == 2


# =============================================================================
# OUTBOUND PIPELINE TESTS
# =============================================================================

class TestOutboundPipeline:
    """Test centralized outbound delivery pipeline."""

    @pytest.mark.asyncio
    async def test_deliver_text(self):
        from openclaw.channels.outbound import OutboundDeliveryPipeline
        from openclaw.channels.base import OutboundMessage, DeliveryResult
        from openclaw.channels.registry import ChannelRegistry

        registry = ChannelRegistry()
        plugin = MagicMock()
        plugin.id = "test"
        plugin.is_enabled.return_value = True
        plugin.is_configured.return_value = True
        plugin.meta = MagicMock()
        plugin.meta.label = "Test"
        plugin.outbound = MagicMock()
        plugin.outbound.send_text = AsyncMock(return_value=DeliveryResult(ok=True, message_id="1"))
        plugin.messaging = None
        registry.register(plugin)

        pipeline = OutboundDeliveryPipeline(registry)
        results = await pipeline.deliver(
            "test", "target1", [OutboundMessage(text="hello")],
        )
        assert len(results) == 1
        assert results[0].ok is True

    @pytest.mark.asyncio
    async def test_deliver_media(self):
        from openclaw.channels.outbound import OutboundDeliveryPipeline
        from openclaw.channels.base import OutboundMessage, DeliveryResult
        from openclaw.channels.registry import ChannelRegistry

        registry = ChannelRegistry()
        plugin = MagicMock()
        plugin.id = "test"
        plugin.is_enabled.return_value = True
        plugin.is_configured.return_value = True
        plugin.meta = MagicMock()
        plugin.meta.label = "Test"
        plugin.outbound = MagicMock()
        plugin.outbound.send_media = AsyncMock(return_value=DeliveryResult(ok=True))
        plugin.messaging = None
        registry.register(plugin)

        pipeline = OutboundDeliveryPipeline(registry)
        results = await pipeline.deliver(
            "test", "target1", [OutboundMessage(media_url="http://img.jpg")],
        )
        assert results[0].ok is True

    @pytest.mark.asyncio
    async def test_deliver_channel_not_found(self):
        from openclaw.channels.outbound import OutboundDeliveryPipeline
        from openclaw.channels.base import OutboundMessage
        from openclaw.channels.registry import ChannelRegistry

        registry = ChannelRegistry()
        pipeline = OutboundDeliveryPipeline(registry)
        results = await pipeline.deliver("nonexistent", "target", [OutboundMessage(text="hi")])
        assert len(results) == 1
        assert results[0].ok is False

    @pytest.mark.asyncio
    async def test_deliver_simple(self):
        from openclaw.channels.outbound import OutboundDeliveryPipeline
        from openclaw.channels.base import DeliveryResult
        from openclaw.channels.registry import ChannelRegistry

        registry = ChannelRegistry()
        plugin = MagicMock()
        plugin.id = "test"
        plugin.is_enabled.return_value = True
        plugin.is_configured.return_value = True
        plugin.meta = MagicMock()
        plugin.meta.label = "Test"
        plugin.outbound = MagicMock()
        plugin.outbound.send_text = AsyncMock(return_value=DeliveryResult(ok=True))
        plugin.messaging = None
        registry.register(plugin)

        pipeline = OutboundDeliveryPipeline(registry)
        result = await pipeline.deliver_simple("test", "target", "hello")
        assert result.ok is True


# =============================================================================
# TELEGRAM NORMALIZER TESTS
# =============================================================================

class TestTelegramNormalizer:
    """Test Telegram message normalization."""

    def test_normalize_target_plain(self):
        from openclaw.channels.telegram.normalize import normalize_telegram_target
        assert normalize_telegram_target("12345") == "12345"

    def test_normalize_target_prefix(self):
        from openclaw.channels.telegram.normalize import normalize_telegram_target
        assert normalize_telegram_target("telegram:12345") == "12345"
        assert normalize_telegram_target("tg:12345") == "12345"

    def test_normalize_target_tme_link(self):
        from openclaw.channels.telegram.normalize import normalize_telegram_target
        assert normalize_telegram_target("t.me/username") == "@username"
        assert normalize_telegram_target("https://t.me/mybot") == "@mybot"

    def test_normalize_target_at_handle(self):
        from openclaw.channels.telegram.normalize import normalize_telegram_target
        assert normalize_telegram_target("@mybot") == "@mybot"


# =============================================================================
# DISCORD NORMALIZER TESTS
# =============================================================================

class TestDiscordNormalizer:
    """Test Discord message normalization."""

    def test_normalize_target_plain(self):
        from openclaw.channels.discord.normalize import normalize_discord_target
        assert normalize_discord_target("123456789012345678") == "123456789012345678"

    def test_normalize_target_prefix(self):
        from openclaw.channels.discord.normalize import normalize_discord_target
        assert normalize_discord_target("discord:123") == "123"
        assert normalize_discord_target("dc:123") == "123"

    def test_normalize_target_mention(self):
        from openclaw.channels.discord.normalize import normalize_discord_target
        assert normalize_discord_target("<@123456>") == "123456"
        assert normalize_discord_target("<@!123456>") == "123456"
        assert normalize_discord_target("<#123456>") == "123456"


# =============================================================================
# SLACK NORMALIZER TESTS
# =============================================================================

class TestSlackNormalizer:
    """Test Slack message normalization."""

    def test_normalize_target_plain(self):
        from openclaw.channels.slack.normalize import normalize_slack_target
        assert normalize_slack_target("C12345ABC") == "C12345ABC"

    def test_normalize_target_prefix(self):
        from openclaw.channels.slack.normalize import normalize_slack_target
        assert normalize_slack_target("slack:C12345") == "C12345"
        assert normalize_slack_target("sl:C12345") == "C12345"

    def test_normalize_target_mention(self):
        from openclaw.channels.slack.normalize import normalize_slack_target
        assert normalize_slack_target("<@U12345>") == "U12345"
        assert normalize_slack_target("<#C12345>") == "C12345"
        assert normalize_slack_target("<#C12345|general>") == "C12345"

    def test_normalize_event_skips_bot(self):
        from openclaw.channels.slack.normalize import normalize_slack_event
        event = {"bot_id": "B123", "text": "hello", "channel": "C1"}
        assert normalize_slack_event(event) is None

    def test_normalize_event_dm(self):
        from openclaw.channels.slack.normalize import normalize_slack_event
        event = {
            "text": "hello",
            "user": "U123",
            "channel": "D456",
            "channel_type": "im",
            "ts": "1234.5678",
        }
        result = normalize_slack_event(event)
        assert result is not None
        assert result.body == "hello"
        assert result.channel == "slack"
        assert result.chat_type.value == "direct"


# =============================================================================
# SIGNAL NORMALIZER TESTS
# =============================================================================

class TestSignalNormalizer:
    """Test Signal message normalization."""

    def test_normalize_target(self):
        from openclaw.channels.signal.normalize import normalize_signal_target
        assert normalize_signal_target("+1234567890") == "+1234567890"
        assert normalize_signal_target("signal:+1234567890") == "+1234567890"
        assert normalize_signal_target("sig:+1234567890") == "+1234567890"

    def test_normalize_event_dm(self):
        from openclaw.channels.signal.normalize import normalize_signal_event
        envelope = {
            "source": "+1111111111",
            "sourceName": "Alice",
            "sourceUuid": "uuid-123",
            "dataMessage": {
                "message": "hello",
                "timestamp": 1234567890,
            },
        }
        result = normalize_signal_event(envelope, self_number="+9999999999")
        assert result is not None
        assert result.body == "hello"
        assert result.sender_id == "+1111111111"
        assert result.chat_type.value == "direct"

    def test_normalize_event_skip_own(self):
        from openclaw.channels.signal.normalize import normalize_signal_event
        envelope = {
            "source": "+9999999999",
            "dataMessage": {"message": "hello"},
        }
        result = normalize_signal_event(envelope, self_number="+9999999999")
        assert result is None

    def test_normalize_event_group(self):
        from openclaw.channels.signal.normalize import normalize_signal_event
        envelope = {
            "source": "+1111111111",
            "sourceName": "Alice",
            "dataMessage": {
                "message": "hi group",
                "groupInfo": {
                    "groupId": "abc123",
                    "name": "My Group",
                },
            },
        }
        result = normalize_signal_event(envelope)
        assert result is not None
        assert result.chat_type.value == "group"
        assert result.group_subject == "My Group"


# =============================================================================
# WHATSAPP NORMALIZER TESTS
# =============================================================================

class TestWhatsAppNormalizer:
    """Test WhatsApp message normalization."""

    def test_normalize_target(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_target
        assert normalize_whatsapp_target("+1234567890") == "1234567890"
        assert normalize_whatsapp_target("whatsapp:+1234567890") == "1234567890"
        assert normalize_whatsapp_target("wa:+1234567890") == "1234567890"
        assert normalize_whatsapp_target("1234567890") == "1234567890"

    def test_normalize_webhook_text(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_webhook
        body = {
            "entry": [{
                "changes": [{
                    "value": {
                        "messages": [{
                            "from": "1234567890",
                            "id": "wamid.123",
                            "type": "text",
                            "text": {"body": "Hello!"},
                        }],
                        "contacts": [{
                            "profile": {"name": "John"},
                        }],
                        "metadata": {},
                    },
                }],
            }],
        }
        result = normalize_whatsapp_webhook(body)
        assert result is not None
        assert result.body == "Hello!"
        assert result.sender_id == "1234567890"
        assert result.sender_name == "John"
        assert result.channel == "whatsapp"

    def test_normalize_webhook_no_messages(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_webhook
        body = {"entry": [{"changes": [{"value": {"statuses": []}}]}]}
        assert normalize_whatsapp_webhook(body) is None

    def test_normalize_webhook_image(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_webhook
        body = {
            "entry": [{
                "changes": [{
                    "value": {
                        "messages": [{
                            "from": "1234567890",
                            "id": "wamid.456",
                            "type": "image",
                            "image": {
                                "id": "media123",
                                "mime_type": "image/jpeg",
                                "caption": "Nice pic",
                            },
                        }],
                        "contacts": [],
                        "metadata": {},
                    },
                }],
            }],
        }
        result = normalize_whatsapp_webhook(body)
        assert result is not None
        assert result.body == "Nice pic"
        assert len(result.media_urls) == 1
        assert result.media_types == ["image/jpeg"]


# =============================================================================
# SLACK FORMAT TESTS
# =============================================================================

class TestSlackFormat:
    """Test Slack mrkdwn formatting."""

    def test_bold_conversion(self):
        from openclaw.channels.slack.format import markdown_to_slack_mrkdwn
        assert markdown_to_slack_mrkdwn("**bold**") == "*bold*"

    def test_italic_conversion(self):
        from openclaw.channels.slack.format import markdown_to_slack_mrkdwn
        assert markdown_to_slack_mrkdwn("*italic*") == "_italic_"

    def test_strikethrough_conversion(self):
        from openclaw.channels.slack.format import markdown_to_slack_mrkdwn
        assert markdown_to_slack_mrkdwn("~~strike~~") == "~strike~"

    def test_link_conversion(self):
        from openclaw.channels.slack.format import markdown_to_slack_mrkdwn
        assert markdown_to_slack_mrkdwn("[text](https://example.com)") == "<https://example.com|text>"

    def test_chunk_text_short(self):
        from openclaw.channels.slack.format import chunk_text_slack
        assert chunk_text_slack("hello") == ["hello"]

    def test_chunk_text_long(self):
        from openclaw.channels.slack.format import chunk_text_slack
        text = "a" * 5000
        chunks = chunk_text_slack(text, limit=4000)
        assert len(chunks) == 2
        assert all(len(c) <= 4000 for c in chunks)


# =============================================================================
# DISCORD FORMAT TESTS
# =============================================================================

class TestDiscordFormat:
    """Test Discord formatting."""

    def test_chunk_short(self):
        from openclaw.channels.discord.format import chunk_text_discord
        assert chunk_text_discord("hello") == ["hello"]

    def test_chunk_long(self):
        from openclaw.channels.discord.format import chunk_text_discord
        text = "word " * 500  # ~2500 chars
        chunks = chunk_text_discord(text, limit=2000)
        assert len(chunks) >= 2
        assert all(len(c) <= 2000 for c in chunks)


# =============================================================================
# CHANNEL PLUGIN INSTANCE TESTS
# =============================================================================

class TestChannelPluginInstances:
    """Test that each channel can be instantiated with default config."""

    def test_telegram_channel_properties(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        ch = TelegramChannel()
        assert ch.id == "telegram"
        assert ch.meta.label == "Telegram"
        assert ch.capabilities.media is True
        assert ch.capabilities.reactions is True
        assert ch.outbound is not None
        assert ch.mentions is not None
        assert ch.groups is not None
        assert ch.typing is not None
        assert ch.actions is not None

    def test_discord_channel_properties(self):
        from openclaw.channels.discord.channel import DiscordChannel
        ch = DiscordChannel()
        assert ch.id == "discord"
        assert ch.meta.label == "Discord"
        assert ch.capabilities.threads is True
        assert ch.outbound is not None
        assert ch.mentions is not None
        assert ch.actions is not None
        assert ch.is_configured() is False  # No token

    def test_slack_channel_properties(self):
        from openclaw.channels.slack.channel import SlackChannel
        ch = SlackChannel()
        assert ch.id == "slack"
        assert ch.meta.label == "Slack"
        assert ch.capabilities.threads is True
        assert ch.outbound is not None
        assert ch.mentions is not None
        assert ch.actions is not None
        assert ch.is_configured() is False

    def test_signal_channel_properties(self):
        from openclaw.channels.signal.channel import SignalChannel
        ch = SignalChannel()
        assert ch.id == "signal"
        assert ch.meta.label == "Signal"
        assert ch.capabilities.media is True
        assert ch.outbound is not None
        assert ch.is_configured() is False

    def test_whatsapp_channel_properties(self):
        from openclaw.channels.whatsapp.channel import WhatsAppChannel
        from openclaw.config.schema import OpenClawConfig
        cfg = OpenClawConfig()  # Fresh default config (no disk load)
        ch = WhatsAppChannel(config=cfg)
        assert ch.id == "whatsapp"
        assert ch.meta.label == "WhatsApp"
        assert ch.capabilities.reactions is True
        assert ch.outbound is not None
        assert ch.actions is not None
        assert ch.is_configured() is False

    def test_webchat_channel_properties(self):
        from openclaw.channels.webchat.channel import WebChatChannel
        ch = WebChatChannel()
        assert ch.id == "webchat"
        assert ch.meta.label == "WebChat"
        assert ch.is_configured() is True
        assert ch.is_enabled() is True
        assert ch.outbound is not None
        assert ch.mentions is None  # No mention in webchat


# =============================================================================
# WEBCHAT CHANNEL TESTS
# =============================================================================

class TestWebChatChannel:
    """Test WebChat internal channel."""

    @pytest.mark.asyncio
    async def test_start_stop(self):
        from openclaw.channels.webchat.channel import WebChatChannel
        ch = WebChatChannel()
        handler = AsyncMock()
        await ch.start(handler)
        assert ch._started is True
        await ch.stop()
        assert ch._started is False

    @pytest.mark.asyncio
    async def test_handle_webchat_message(self):
        from openclaw.channels.webchat.channel import WebChatChannel
        ch = WebChatChannel()
        handler = AsyncMock()
        await ch.start(handler)

        await ch.handle_webchat_message(
            client_id="client1",
            text="Hello from web",
        )

        handler.assert_called_once()
        msg = handler.call_args[0][0]
        assert msg.body == "Hello from web"
        assert msg.channel == "webchat"
        assert msg.is_command_authorized is True
        assert msg.was_mentioned is True

    @pytest.mark.asyncio
    async def test_send_via_gateway(self):
        from openclaw.channels.webchat.channel import WebChatChannel
        from openclaw.channels.base import OutboundMessage
        ch = WebChatChannel()
        gateway_send = AsyncMock()
        ch.set_gateway_send(gateway_send)

        result = await ch.send("client1", OutboundMessage(text="Hi"))
        assert result.ok is True
        gateway_send.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_no_gateway(self):
        from openclaw.channels.webchat.channel import WebChatChannel
        from openclaw.channels.base import OutboundMessage
        ch = WebChatChannel()
        result = await ch.send("client1", OutboundMessage(text="Hi"))
        assert result.ok is False


# =============================================================================
# CONFIG SCHEMA TESTS
# =============================================================================

class TestConfigSchemaUpdates:
    """Test updated config schema with new channel fields."""

    def test_discord_config_fields(self):
        from openclaw.config.schema import DiscordConfig
        cfg = DiscordConfig()
        assert cfg.guild_ids == []
        assert cfg.require_mention is True
        assert cfg.enabled is False

    def test_slack_config_fields(self):
        from openclaw.config.schema import SlackConfig
        cfg = SlackConfig()
        assert cfg.bot_token == ""
        assert cfg.app_token == ""
        assert cfg.user_token == ""
        assert cfg.require_mention is True

    def test_whatsapp_config_fields(self):
        from openclaw.config.schema import WhatsAppConfig
        cfg = WhatsAppConfig()
        assert cfg.api_token == ""
        assert cfg.phone_number_id == ""
        assert cfg.verify_token == ""
        assert cfg.bridge_url == ""

    def test_signal_config_fields(self):
        from openclaw.config.schema import SignalConfig
        cfg = SignalConfig()
        assert cfg.api_url == "http://localhost:8080"
        assert cfg.phone_number == ""

    def test_webchat_config(self):
        from openclaw.config.schema import WebChatConfig
        cfg = WebChatConfig()
        assert cfg.enabled is True

    def test_channels_config_has_webchat(self):
        from openclaw.config.schema import ChannelsConfig
        cfg = ChannelsConfig()
        assert hasattr(cfg, "webchat")
        assert cfg.webchat.enabled is True

    def test_full_config_round_trip(self):
        from openclaw.config.schema import OpenClawConfig
        cfg = OpenClawConfig()
        data = cfg.model_dump()
        assert "webchat" in data["channels"]
        assert "api_token" in data["channels"]["whatsapp"]
        assert "guild_ids" in data["channels"]["discord"]
        assert "api_url" in data["channels"]["signal"]


# =============================================================================
# REGISTRY ALIAS TESTS
# =============================================================================

class TestRegistryAliases:
    """Test expanded channel aliases."""

    def test_new_aliases(self):
        from openclaw.channels.registry import normalize_channel_id
        assert normalize_channel_id("im") == "imessage"
        assert normalize_channel_id("gc") == "googlechat"
        assert normalize_channel_id("teams") == "msteams"
        assert normalize_channel_id("mx") == "matrix"
        # Existing aliases still work
        assert normalize_channel_id("tg") == "telegram"
        assert normalize_channel_id("wa") == "whatsapp"
        assert normalize_channel_id("dc") == "discord"
