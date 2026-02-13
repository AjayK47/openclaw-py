"""
Tests for new/updated channel implementations:
  - Telegram fixes (media types, threading, callbacks, reactions, edited msgs)
  - Signal native JSON-RPC + SSE
  - WhatsApp Baileys bridge
  - iMessage (imsg CLI + BlueBubbles)
"""

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from openclaw.channels.base import ChatType, InboundMessage, OutboundMessage


# =============================================================================
# TELEGRAM FIXES
# =============================================================================

class TestTelegramMediaDetection:
    """Test Telegram media type detection."""

    def test_detect_image(self):
        from openclaw.channels.telegram.channel import _detect_media_type
        assert _detect_media_type("photo.jpg", "image/jpeg") == "photo"
        assert _detect_media_type("pic.png", "image/png") == "photo"

    def test_detect_video(self):
        from openclaw.channels.telegram.channel import _detect_media_type
        assert _detect_media_type("vid.mp4", "video/mp4") == "video"

    def test_detect_audio(self):
        from openclaw.channels.telegram.channel import _detect_media_type
        assert _detect_media_type("song.mp3", "audio/mpeg") == "audio"

    def test_detect_voice(self):
        from openclaw.channels.telegram.channel import _detect_media_type
        assert _detect_media_type("voice.ogg", "audio/ogg; codecs=opus") == "voice"
        assert _detect_media_type("voice.ogg", "audio/ogg") == "voice"

    def test_detect_animation(self):
        from openclaw.channels.telegram.channel import _detect_media_type
        assert _detect_media_type("anim.gif", "image/gif") == "animation"

    def test_detect_document(self):
        from openclaw.channels.telegram.channel import _detect_media_type
        assert _detect_media_type("doc.pdf", "application/pdf") == "document"

    def test_detect_by_extension(self):
        from openclaw.channels.telegram.channel import _detect_media_type
        assert _detect_media_type("photo.jpg", "") == "photo"
        assert _detect_media_type("video.mp4", "") == "video"
        assert _detect_media_type("audio.mp3", "") == "audio"
        assert _detect_media_type("file.xyz", "") == "document"


class TestTelegramThreadParams:
    """Test thread parameter building."""

    def test_empty_thread(self):
        from openclaw.channels.telegram.channel import _build_thread_params
        assert _build_thread_params("") == {}

    def test_normal_thread(self):
        from openclaw.channels.telegram.channel import _build_thread_params
        assert _build_thread_params("42") == {"message_thread_id": 42}

    def test_general_topic_forum(self):
        from openclaw.channels.telegram.channel import _build_thread_params
        # General topic (id=1) in forums should not pass thread_id
        assert _build_thread_params("1", is_forum=True) == {}

    def test_general_topic_non_forum(self):
        from openclaw.channels.telegram.channel import _build_thread_params
        assert _build_thread_params("1", is_forum=False) == {"message_thread_id": 1}


class TestTelegramNormalizerEnhancements:
    """Test normalizer improvements."""

    def test_sticker_only_message(self):
        from openclaw.channels.telegram.normalize import normalize_telegram_message

        msg = MagicMock()
        msg.text = ""
        msg.caption = None
        msg.chat.type = "private"
        msg.chat.id = 123
        msg.chat.title = None
        msg.message_id = 1
        msg.from_user.id = 456
        msg.from_user.first_name = "Test"
        msg.from_user.last_name = ""
        msg.from_user.username = "test"
        msg.entities = None
        msg.caption_entities = None
        msg.reply_to_message = None
        msg.message_thread_id = None
        msg.forward_origin = None
        msg.forward_from = None
        msg.forward_from_chat = None
        msg.photo = None
        msg.document = None
        msg.audio = None
        msg.voice = None
        msg.video = None
        msg.video_note = None
        msg.animation = None
        msg.venue = None
        msg.location = None

        # Set real sticker
        msg.sticker = MagicMock()
        msg.sticker.file_id = "CAADAgADEAADSiT5CB"
        msg.sticker.emoji = "😊"
        msg.sticker.set_name = "TestPack"
        msg.sticker.is_animated = False
        msg.sticker.is_video = False

        result = normalize_telegram_message(msg, bot_token="testtoken")
        assert result is not None
        assert "<media:sticker>" in result.body
        assert result.sticker is not None
        assert result.sticker["file_id"] == "CAADAgADEAADSiT5CB"

    def test_media_only_message(self):
        from openclaw.channels.telegram.normalize import normalize_telegram_message

        msg = MagicMock()
        msg.text = ""
        msg.caption = None
        msg.chat.type = "private"
        msg.chat.id = 123
        msg.chat.title = None
        msg.message_id = 1
        msg.from_user.id = 456
        msg.from_user.first_name = "Test"
        msg.from_user.last_name = ""
        msg.from_user.username = "test"
        msg.entities = None
        msg.caption_entities = None
        msg.reply_to_message = None
        msg.message_thread_id = None
        msg.forward_origin = None
        msg.forward_from = None
        msg.forward_from_chat = None
        msg.sticker = None
        msg.document = None
        msg.audio = None
        msg.voice = None
        msg.video = None
        msg.video_note = None
        msg.animation = None
        msg.venue = None
        msg.location = None

        # Real photo with file_id
        photo_obj = MagicMock()
        photo_obj.file_id = "AgACAgIAAxkBAAIC"
        msg.photo = [photo_obj]

        result = normalize_telegram_message(msg, bot_token="testtoken")
        assert result is not None
        assert "<media:image>" in result.body
        assert len(result.media_urls) == 1

    def test_allow_from_enforcement(self):
        from openclaw.channels.telegram.normalize import normalize_telegram_message

        msg = MagicMock()
        msg.text = "Hello"
        msg.caption = None
        msg.chat.type = "private"
        msg.chat.id = 123
        msg.chat.title = None
        msg.message_id = 1
        msg.from_user.id = 999
        msg.from_user.first_name = "Blocked"
        msg.from_user.last_name = ""
        msg.from_user.username = "blocked_user"
        msg.entities = None
        msg.caption_entities = None
        msg.reply_to_message = None
        msg.message_thread_id = None
        msg.forward_origin = None
        msg.forward_from = None
        msg.forward_from_chat = None
        msg.photo = None
        msg.sticker = None
        msg.document = None
        msg.audio = None
        msg.voice = None
        msg.video = None
        msg.video_note = None
        msg.animation = None
        msg.venue = None
        msg.location = None

        # Not in allow list
        result = normalize_telegram_message(
            msg, allow_from=["123", "other_user"],
        )
        assert result is None

        # In allow list
        result2 = normalize_telegram_message(
            msg, allow_from=["999"],
        )
        assert result2 is not None

        # Wildcard allows all
        result3 = normalize_telegram_message(
            msg, allow_from=["*"],
        )
        assert result3 is not None

    def test_edited_message_normalization(self):
        from openclaw.channels.telegram.normalize import normalize_telegram_edited_message

        msg = MagicMock()
        msg.text = "Edited text"
        msg.caption = None
        msg.chat.type = "private"
        msg.chat.id = 123
        msg.chat.title = None
        msg.message_id = 1
        msg.from_user.id = 456
        msg.from_user.first_name = "Test"
        msg.from_user.last_name = ""
        msg.from_user.username = "test"
        msg.entities = None
        msg.caption_entities = None
        msg.reply_to_message = None
        msg.message_thread_id = None
        msg.forward_origin = None
        msg.forward_from = None
        msg.forward_from_chat = None
        msg.photo = None
        msg.sticker = None
        msg.document = None
        msg.audio = None
        msg.voice = None
        msg.video = None
        msg.video_note = None
        msg.animation = None
        msg.venue = None
        msg.location = None

        result = normalize_telegram_edited_message(msg)
        assert result is not None
        assert result.body == "Edited text"


# =============================================================================
# SIGNAL NATIVE JSON-RPC + SSE
# =============================================================================

class TestSignalJsonRpcApi:
    """Test Signal JSON-RPC client methods."""

    def test_markdown_to_signal_bold(self):
        from openclaw.channels.signal.api import markdown_to_signal_text
        text, styles = markdown_to_signal_text("**hello**")
        assert text == "hello"
        assert any("BOLD" in s for s in styles)

    def test_markdown_to_signal_italic(self):
        from openclaw.channels.signal.api import markdown_to_signal_text
        text, styles = markdown_to_signal_text("*hello*")
        assert text == "hello"
        assert any("ITALIC" in s for s in styles)

    def test_markdown_to_signal_code(self):
        from openclaw.channels.signal.api import markdown_to_signal_text
        text, styles = markdown_to_signal_text("`code`")
        assert text == "code"
        assert any("MONOSPACE" in s for s in styles)

    def test_markdown_to_signal_strikethrough(self):
        from openclaw.channels.signal.api import markdown_to_signal_text
        text, styles = markdown_to_signal_text("~~strike~~")
        assert text == "strike"
        assert any("STRIKETHROUGH" in s for s in styles)

    def test_markdown_to_signal_spoiler(self):
        from openclaw.channels.signal.api import markdown_to_signal_text
        text, styles = markdown_to_signal_text("||hidden||")
        assert text == "hidden"
        assert any("SPOILER" in s for s in styles)

    def test_markdown_to_signal_plain(self):
        from openclaw.channels.signal.api import markdown_to_signal_text
        text, styles = markdown_to_signal_text("plain text")
        assert text == "plain text"
        assert styles == []

    def test_markdown_to_signal_link(self):
        from openclaw.channels.signal.api import markdown_to_signal_text
        text, styles = markdown_to_signal_text("[Google](https://google.com)")
        assert "Google" in text
        assert "https://google.com" in text


class TestSignalNormalize:
    """Test Signal event normalization."""

    def test_normalize_text_message(self):
        from openclaw.channels.signal.normalize import normalize_signal_event
        envelope = {
            "sourceNumber": "+1234567890",
            "sourceName": "Alice",
            "timestamp": 1707849600000,
            "dataMessage": {
                "message": "Hello from Signal",
                "timestamp": 1707849600000,
            },
        }
        result = normalize_signal_event(envelope)
        assert result is not None
        assert result.body == "Hello from Signal"
        assert result.sender_id == "+1234567890"
        assert result.channel == "signal"

    def test_skip_sync_message(self):
        from openclaw.channels.signal.normalize import normalize_signal_event
        envelope = {"syncMessage": {"something": True}}
        assert normalize_signal_event(envelope) is None

    def test_skip_own_messages(self):
        from openclaw.channels.signal.normalize import normalize_signal_event
        envelope = {
            "sourceNumber": "+1111",
            "dataMessage": {"message": "test"},
        }
        assert normalize_signal_event(envelope, self_number="+1111") is None

    def test_group_message(self):
        from openclaw.channels.signal.normalize import normalize_signal_event
        envelope = {
            "sourceNumber": "+1234",
            "sourceName": "Bob",
            "timestamp": 100,
            "dataMessage": {
                "message": "Group msg",
                "groupInfo": {"groupId": "abc123", "groupName": "Team"},
            },
        }
        result = normalize_signal_event(envelope)
        assert result is not None
        assert result.chat_type == ChatType.GROUP
        assert result.group_subject == "Team"

    def test_allow_from_blocks(self):
        from openclaw.channels.signal.normalize import normalize_signal_event
        envelope = {
            "sourceNumber": "+9999",
            "dataMessage": {"message": "blocked"},
        }
        assert normalize_signal_event(
            envelope, allow_from=["+1111"],
        ) is None

    def test_reaction_event(self):
        from openclaw.channels.signal.normalize import normalize_signal_event
        envelope = {
            "sourceNumber": "+1234",
            "sourceName": "Alice",
            "timestamp": 200,
            "reactionMessage": {
                "emoji": "👍",
                "targetSentTimestamp": 100,
            },
        }
        result = normalize_signal_event(envelope)
        assert result is not None
        assert "👍" in result.body

    def test_target_normalization(self):
        from openclaw.channels.signal.normalize import normalize_signal_target
        assert normalize_signal_target("signal:+1234") == "+1234"
        assert normalize_signal_target("+1234") == "+1234"
        assert normalize_signal_target("group:abc") == "group:abc"


class TestSignalChannel:
    """Test Signal channel class."""

    def test_channel_properties(self):
        from openclaw.channels.signal.channel import SignalChannel
        from openclaw.config.schema import OpenClawConfig
        ch = SignalChannel(config=OpenClawConfig())
        assert ch.id == "signal"
        assert ch.meta.label == "Signal"
        assert ch.capabilities.reactions is True

    def test_not_configured_without_phone(self):
        from openclaw.channels.signal.channel import SignalChannel
        from openclaw.config.schema import OpenClawConfig
        ch = SignalChannel(config=OpenClawConfig())
        assert ch.is_configured() is False


# =============================================================================
# WHATSAPP BAILEYS BRIDGE
# =============================================================================

class TestWhatsAppBridgeNormalize:
    """Test WhatsApp bridge event normalization."""

    def test_normalize_text_message(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_event
        data = {
            "id": "ABCDEF",
            "from": "+1234567890",
            "chatType": "direct",
            "chatId": "1234567890@s.whatsapp.net",
            "senderE164": "+1234567890",
            "senderName": "Alice",
            "body": "Hello from WhatsApp",
            "timestamp": 1707849600000,
        }
        result = normalize_whatsapp_event(data)
        assert result is not None
        assert result.body == "Hello from WhatsApp"
        assert result.channel == "whatsapp"
        assert result.sender_name == "Alice"

    def test_normalize_group_message(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_event
        data = {
            "id": "XYZ",
            "from": "123-456@g.us",
            "chatType": "group",
            "chatId": "123-456@g.us",
            "senderJid": "789@s.whatsapp.net",
            "senderE164": "+789",
            "senderName": "Bob",
            "body": "Group msg",
            "groupSubject": "Team Chat",
        }
        result = normalize_whatsapp_event(data)
        assert result is not None
        assert result.chat_type == ChatType.GROUP
        assert result.group_subject == "Team Chat"

    def test_allow_from_blocks(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_event
        data = {
            "id": "X", "from": "+999", "chatType": "direct",
            "chatId": "999@s.whatsapp.net", "senderE164": "+999",
            "body": "blocked",
        }
        assert normalize_whatsapp_event(data, allow_from=["1234567"]) is None

    def test_empty_body_skipped(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_event
        data = {"id": "X", "from": "+1", "chatType": "direct", "chatId": "1@s.whatsapp.net"}
        assert normalize_whatsapp_event(data) is None


class TestWhatsAppTargetNormalize:
    """Test WhatsApp target normalization."""

    def test_strip_prefix(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_target
        assert normalize_whatsapp_target("whatsapp:+1234") == "1234"
        assert normalize_whatsapp_target("wa:+5678") == "5678"

    def test_jid_to_number(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_target
        assert normalize_whatsapp_target("1234@s.whatsapp.net") == "1234"

    def test_group_jid_preserved(self):
        from openclaw.channels.whatsapp.normalize import normalize_whatsapp_target
        assert normalize_whatsapp_target("123-456@g.us") == "123-456@g.us"


class TestWhatsAppChannel:
    """Test WhatsApp channel class."""

    def test_channel_properties(self):
        from openclaw.channels.whatsapp.channel import WhatsAppChannel
        from openclaw.config.schema import OpenClawConfig
        ch = WhatsAppChannel(config=OpenClawConfig())
        assert ch.id == "whatsapp"
        assert ch.meta.label == "WhatsApp"
        assert ch.capabilities.media is True


# =============================================================================
# IMESSAGE (imsg CLI + BlueBubbles)
# =============================================================================

class TestImsgNormalize:
    """Test imsg CLI message normalization."""

    def test_normalize_dm(self):
        from openclaw.channels.imessage.normalize import normalize_imsg_message
        payload = {
            "id": 42,
            "sender": "+1234567890",
            "text": "Hello from iMessage",
            "is_from_me": False,
            "is_group": False,
            "chat_id": 1,
        }
        result = normalize_imsg_message(payload)
        assert result is not None
        assert result.body == "Hello from iMessage"
        assert result.channel == "imessage"
        assert result.sender_id == "+1234567890"
        assert result.chat_type == ChatType.DIRECT

    def test_normalize_group(self):
        from openclaw.channels.imessage.normalize import normalize_imsg_message
        payload = {
            "id": 43,
            "sender": "+1234567890",
            "text": "Group msg",
            "is_from_me": False,
            "is_group": True,
            "chat_name": "Family",
            "chat_id": 2,
            "participants": ["+111", "+222"],
        }
        result = normalize_imsg_message(payload)
        assert result is not None
        assert result.chat_type == ChatType.GROUP
        assert result.group_subject == "Family"

    def test_skip_own_messages(self):
        from openclaw.channels.imessage.normalize import normalize_imsg_message
        payload = {"sender": "+1", "text": "My msg", "is_from_me": True}
        assert normalize_imsg_message(payload) is None

    def test_skip_empty(self):
        from openclaw.channels.imessage.normalize import normalize_imsg_message
        payload = {"sender": "+1", "text": "", "is_from_me": False}
        assert normalize_imsg_message(payload) is None

    def test_attachments(self):
        from openclaw.channels.imessage.normalize import normalize_imsg_message
        payload = {
            "id": 44,
            "sender": "+1234",
            "text": "",
            "is_from_me": False,
            "attachments": [
                {"original_path": "/tmp/photo.jpg", "mime_type": "image/jpeg"},
            ],
        }
        result = normalize_imsg_message(payload)
        assert result is not None
        assert len(result.media_urls) == 1
        assert "image" in result.body

    def test_allow_from(self):
        from openclaw.channels.imessage.normalize import normalize_imsg_message
        payload = {"sender": "+999", "text": "hi", "is_from_me": False}
        assert normalize_imsg_message(payload, allow_from=["+111"]) is None
        assert normalize_imsg_message(payload, allow_from=["+999"]) is not None


class TestBlueBubblesNormalize:
    """Test BlueBubbles webhook normalization."""

    def test_normalize_text(self):
        from openclaw.channels.imessage.normalize import normalize_bluebubbles_webhook
        data = {
            "type": "new-message",
            "data": {
                "text": "Hello BB",
                "handle": {"address": "+1234567890"},
                "isFromMe": False,
                "guid": "msg-guid-123",
                "chatGuid": "iMessage;-;+1234567890",
            },
        }
        result = normalize_bluebubbles_webhook(data)
        assert result is not None
        assert result.body == "Hello BB"
        assert result.provider == "bluebubbles"
        assert result.channel == "imessage"

    def test_group_detection(self):
        from openclaw.channels.imessage.normalize import normalize_bluebubbles_webhook
        data = {
            "data": {
                "text": "Group hi",
                "handle": {"address": "+111"},
                "isFromMe": False,
                "chatGuid": "iMessage;+;chat123456",
            },
        }
        result = normalize_bluebubbles_webhook(data)
        assert result is not None
        assert result.chat_type == ChatType.GROUP

    def test_skip_own(self):
        from openclaw.channels.imessage.normalize import normalize_bluebubbles_webhook
        data = {
            "data": {
                "text": "Mine",
                "handle": {"address": "+1"},
                "isFromMe": True,
            },
        }
        assert normalize_bluebubbles_webhook(data) is None

    def test_tapback_reaction(self):
        from openclaw.channels.imessage.normalize import normalize_bluebubbles_webhook
        data = {
            "data": {
                "text": "",
                "handle": {"address": "+1234"},
                "isFromMe": False,
                "isTapback": True,
                "associatedMessageType": 2000,
                "associatedMessageGuid": "original-msg",
            },
        }
        result = normalize_bluebubbles_webhook(data)
        assert result is not None
        assert "❤️" in result.body

    def test_attachments(self):
        from openclaw.channels.imessage.normalize import normalize_bluebubbles_webhook
        data = {
            "data": {
                "text": "",
                "handle": {"address": "+1234"},
                "isFromMe": False,
                "chatGuid": "iMessage;-;+1234",
                "attachments": [
                    {"guid": "att-123", "mimeType": "image/png"},
                ],
            },
        }
        result = normalize_bluebubbles_webhook(data)
        assert result is not None
        assert len(result.media_urls) == 1
        assert result.media_types == ["image/png"]


class TestIMessageTargetNormalize:
    """Test iMessage target normalization."""

    def test_strip_prefix(self):
        from openclaw.channels.imessage.normalize import normalize_imessage_target
        assert normalize_imessage_target("imessage:+1234") == "+1234"
        assert normalize_imessage_target("imsg:user@icloud.com") == "user@icloud.com"

    def test_passthrough(self):
        from openclaw.channels.imessage.normalize import normalize_imessage_target
        assert normalize_imessage_target("+1234") == "+1234"
        assert normalize_imessage_target("chat_id:42") == "chat_id:42"


class TestIMessageChannel:
    """Test iMessage channel class."""

    def test_channel_properties(self):
        from openclaw.channels.imessage.channel import IMessageChannel
        from openclaw.config.schema import OpenClawConfig
        ch = IMessageChannel(config=OpenClawConfig())
        assert ch.id == "imessage"
        assert ch.meta.label == "iMessage"
        assert "imsg" in ch.meta.aliases
        assert "bluebubbles" in ch.meta.aliases

    def test_not_configured_by_default(self):
        from openclaw.channels.imessage.channel import IMessageChannel
        from openclaw.config.schema import OpenClawConfig
        ch = IMessageChannel(config=OpenClawConfig())
        assert ch.is_configured() is False
        assert ch.is_enabled() is False

    def test_bb_reaction_aliases(self):
        from openclaw.channels.imessage.api import BlueBubblesClient
        assert BlueBubblesClient.REACTION_ALIASES["❤️"] == "love"
        assert BlueBubblesClient.REACTION_ALIASES["👍"] == "like"
        assert BlueBubblesClient.REACTION_ALIASES["😂"] == "laugh"

    def test_bb_effect_map(self):
        from openclaw.channels.imessage.api import BlueBubblesClient
        assert "slam" in BlueBubblesClient.EFFECT_MAP
        assert "confetti" in BlueBubblesClient.EFFECT_MAP
        assert "fireworks" in BlueBubblesClient.EFFECT_MAP

    def test_bb_reaction_type_map(self):
        from openclaw.channels.imessage.api import BlueBubblesClient
        emoji, action = BlueBubblesClient.REACTION_TYPE_MAP[2000]
        assert emoji == "❤️"
        assert action == "added"
        emoji2, action2 = BlueBubblesClient.REACTION_TYPE_MAP[3000]
        assert emoji2 == "❤️"
        assert action2 == "removed"


# =============================================================================
# CONFIG SCHEMA
# =============================================================================

class TestIMessageConfig:
    """Test iMessage config schema."""

    def test_default_config(self):
        from openclaw.config.schema import IMessageConfig
        cfg = IMessageConfig()
        assert cfg.enabled is False
        assert cfg.cli_path == ""
        assert cfg.server_url == ""
        assert cfg.password == ""
        assert cfg.service == "auto"
        assert cfg.region == "US"
        assert cfg.include_attachments is True

    def test_channels_has_imessage(self):
        from openclaw.config.schema import ChannelsConfig
        channels = ChannelsConfig()
        assert hasattr(channels, "imessage")
        assert channels.imessage.enabled is False


class TestOutboundMessageFields:
    """Test new fields on OutboundMessage."""

    def test_thread_id_field(self):
        msg = OutboundMessage(text="test", thread_id="42")
        assert msg.thread_id == "42"

    def test_media_types_field(self):
        msg = OutboundMessage(text="test", media_types=["image/jpeg"])
        assert msg.media_types == ["image/jpeg"]

    def test_defaults(self):
        msg = OutboundMessage()
        assert msg.thread_id == ""
        assert msg.media_types == []
