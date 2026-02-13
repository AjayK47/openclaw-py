"""
Tests for Phase 4: Channels, Agent Events, Gateway↔Agent Wiring
=================================================================

Tests cover:
1. Agent event bus (pub/sub, emit, listeners, active run tracking)
2. Channel base types (InboundMessage, OutboundMessage, ChannelCapabilities)
3. Channel registry (register, lookup, aliases, status)
4. Auto-reply engine (message → agent → reply pipeline)
5. Gateway chat.send / chat.history / chat.abort wiring
6. Telegram channel types and formatting
"""

from __future__ import annotations

import asyncio
import json
import time
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from dataclasses import dataclass


# ============================
# 1. Agent Event Bus Tests
# ============================

class TestAgentEventBus:
    """Test the agent event pub/sub system."""

    def test_singleton(self):
        from openclaw.infra.agent_events import get_event_bus
        bus1 = get_event_bus()
        bus2 = get_event_bus()
        assert bus1 is bus2

    def test_emit_basic(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        event = bus.emit("run-1", "lifecycle", {"phase": "start"}, session_key="s1")
        assert event.run_id == "run-1"
        assert event.stream == "lifecycle"
        assert event.data["phase"] == "start"
        assert event.session_key == "s1"
        assert event.seq == 1
        assert event.ts > 0

    def test_emit_increments_seq(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        e1 = bus.emit("run-1", "assistant", {"text": "hi"})
        e2 = bus.emit("run-1", "assistant", {"text": "there"})
        assert e1.seq == 1
        assert e2.seq == 2

    def test_emit_seq_per_run(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        e1 = bus.emit("run-A", "assistant", {"text": "a"})
        e2 = bus.emit("run-B", "assistant", {"text": "b"})
        assert e1.seq == 1
        assert e2.seq == 1  # Different run → separate counter

    def test_sync_listener(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        received = []
        bus.add_listener(lambda e: received.append(e))
        bus.emit("run-1", "lifecycle", {"phase": "start"})
        assert len(received) == 1
        assert received[0].run_id == "run-1"

    def test_remove_listener(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        received = []
        listener = lambda e: received.append(e)
        bus.add_listener(listener)
        bus.emit("r1", "lifecycle", {})
        assert len(received) == 1
        bus.remove_listener(listener)
        bus.emit("r2", "lifecycle", {})
        assert len(received) == 1  # No new event

    def test_run_context_resolution(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        bus.register_run_context("run-1", {"session_key": "s1"})
        event = bus.emit("run-1", "assistant", {"text": "hi"})
        assert event.session_key == "s1"

    def test_clear_run_context(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        bus.register_run_context("run-1", {"session_key": "s1"})
        bus.clear_run_context("run-1")
        assert bus.get_run_context("run-1") is None

    def test_active_run_tracking(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        bus.register_active_run("run-1", "session-1")
        assert bus.is_run_active("run-1")
        assert not bus.is_run_active("run-2")

    def test_active_runs_for_session(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        bus.register_active_run("r1", "s1")
        bus.register_active_run("r2", "s1")
        bus.register_active_run("r3", "s2")
        runs = bus.get_active_runs_for_session("s1")
        assert len(runs) == 2
        assert {r.run_id for r in runs} == {"r1", "r2"}

    def test_abort_run(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        abort = asyncio.Event()
        bus.register_active_run("run-1", "s1", abort)
        assert not abort.is_set()
        result = bus.abort_run("run-1")
        assert result is True
        assert abort.is_set()

    def test_abort_nonexistent_run(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        assert bus.abort_run("no-such-run") is False

    def test_abort_runs_for_session(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        a1 = asyncio.Event()
        a2 = asyncio.Event()
        bus.register_active_run("r1", "s1", a1)
        bus.register_active_run("r2", "s1", a2)
        aborted = bus.abort_runs_for_session("s1")
        assert set(aborted) == {"r1", "r2"}
        assert a1.is_set()
        assert a2.is_set()

    def test_deregister_active_run(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        bus.register_active_run("r1", "s1")
        bus.deregister_active_run("r1")
        assert not bus.is_run_active("r1")

    def test_convenience_emitters(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        received = []
        bus.add_listener(lambda e: received.append(e))

        bus.emit_lifecycle_start("r1", "s1")
        bus.emit_assistant_text("r1", "hello", "s1")
        bus.emit_tool_start("r1", "exec", "tc1", "s1")
        bus.emit_tool_end("r1", "exec", "tc1", "s1")
        bus.emit_lifecycle_end("r1", "s1")

        assert len(received) == 5
        assert received[0].stream == "lifecycle"
        assert received[0].data["phase"] == "start"
        assert received[1].stream == "assistant"
        assert received[1].data["text"] == "hello"
        assert received[2].stream == "tool"
        assert received[2].data["phase"] == "start"
        assert received[3].stream == "tool"
        assert received[3].data["phase"] == "end"
        assert received[4].stream == "lifecycle"
        assert received[4].data["phase"] == "end"


# ============================
# 2. Channel Base Types Tests
# ============================

class TestChannelBaseTypes:
    """Test the core channel data types."""

    def test_chat_type_enum(self):
        from openclaw.channels.base import ChatType
        assert ChatType.DIRECT.value == "direct"
        assert ChatType.GROUP.value == "group"
        assert ChatType.CHANNEL.value == "channel"

    def test_channel_meta(self):
        from openclaw.channels.base import ChannelMeta
        meta = ChannelMeta(id="telegram", label="Telegram", blurb="Messaging app")
        assert meta.id == "telegram"
        assert meta.label == "Telegram"
        assert meta.order == 99  # default

    def test_channel_capabilities_defaults(self):
        from openclaw.channels.base import ChannelCapabilities, ChatType
        caps = ChannelCapabilities()
        assert caps.chat_types == [ChatType.DIRECT]
        assert caps.media is False
        assert caps.reactions is False
        assert caps.polls is False
        assert caps.native_commands is False

    def test_channel_capabilities_custom(self):
        from openclaw.channels.base import ChannelCapabilities, ChatType
        caps = ChannelCapabilities(
            chat_types=[ChatType.DIRECT, ChatType.GROUP],
            media=True,
            reactions=True,
            threads=True,
        )
        assert len(caps.chat_types) == 2
        assert caps.media is True
        assert caps.reactions is True
        assert caps.threads is True

    def test_inbound_message(self):
        from openclaw.channels.base import InboundMessage, ChatType
        msg = InboundMessage(
            body="Hello!",
            channel="telegram",
            session_key="agent:main:telegram:direct:123",
            sender_id="123",
            sender_name="John",
        )
        assert msg.body == "Hello!"
        assert msg.channel == "telegram"
        assert msg.chat_type == ChatType.DIRECT
        assert msg.sender_name == "John"
        assert msg.media_urls == []

    def test_outbound_message(self):
        from openclaw.channels.base import OutboundMessage
        msg = OutboundMessage(text="Hi there!", reply_to_id="msg-123")
        assert msg.text == "Hi there!"
        assert msg.reply_to_id == "msg-123"
        assert msg.is_error is False

    def test_delivery_result(self):
        from openclaw.channels.base import DeliveryResult
        ok = DeliveryResult(ok=True, message_id="m1")
        assert ok.ok
        assert ok.message_id == "m1"

        err = DeliveryResult(ok=False, error="timeout")
        assert not err.ok
        assert err.error == "timeout"

    def test_channel_state_enum(self):
        from openclaw.channels.base import ChannelState
        assert ChannelState.STOPPED.value == "stopped"
        assert ChannelState.RUNNING.value == "running"
        assert ChannelState.ERROR.value == "error"
        assert ChannelState.DISABLED.value == "disabled"

    def test_channel_status(self):
        from openclaw.channels.base import ChannelStatus, ChannelState
        status = ChannelStatus(
            channel_id="telegram",
            state=ChannelState.RUNNING,
            enabled=True,
            configured=True,
            connected=True,
        )
        assert status.channel_id == "telegram"
        assert status.state == ChannelState.RUNNING
        assert status.connected

    def test_internal_channel_constants(self):
        from openclaw.channels.base import INTERNAL_CHANNEL, WEBCHAT_CHANNEL
        assert INTERNAL_CHANNEL == "__internal__"
        assert WEBCHAT_CHANNEL == "webchat"


# ============================
# 3. Channel Registry Tests
# ============================

class TestChannelRegistry:
    """Test the channel registry and lifecycle."""

    def _make_mock_plugin(self, channel_id="test", label="Test Channel", enabled=True, configured=True):
        from openclaw.channels.base import ChannelMeta, ChannelCapabilities, ChatType
        plugin = MagicMock()
        plugin.id = channel_id
        plugin.meta = ChannelMeta(id=channel_id, label=label)
        plugin.capabilities = ChannelCapabilities(chat_types=[ChatType.DIRECT])
        plugin.is_enabled = MagicMock(return_value=enabled)
        plugin.is_configured = MagicMock(return_value=configured)
        plugin.start = AsyncMock()
        plugin.stop = AsyncMock()
        plugin.send = AsyncMock()
        return plugin

    def test_register(self):
        from openclaw.channels.registry import ChannelRegistry
        reg = ChannelRegistry()
        plugin = self._make_mock_plugin("telegram", "Telegram")
        reg.register(plugin)
        assert reg.get("telegram") is plugin

    def test_register_duplicate(self):
        from openclaw.channels.registry import ChannelRegistry
        reg = ChannelRegistry()
        p1 = self._make_mock_plugin("telegram")
        p2 = self._make_mock_plugin("telegram")
        reg.register(p1)
        reg.register(p2)  # Should warn, not replace
        assert reg.get("telegram") is p1

    def test_unregister(self):
        from openclaw.channels.registry import ChannelRegistry
        reg = ChannelRegistry()
        plugin = self._make_mock_plugin("telegram")
        reg.register(plugin)
        reg.unregister("telegram")
        assert reg.get("telegram") is None

    def test_list_plugins_order(self):
        from openclaw.channels.registry import ChannelRegistry
        reg = ChannelRegistry()
        tg = self._make_mock_plugin("telegram", "Telegram")
        dc = self._make_mock_plugin("discord", "Discord")
        web = self._make_mock_plugin("webchat", "WebChat")
        reg.register(dc)
        reg.register(web)
        reg.register(tg)
        plugins = reg.list_plugins()
        ids = [p.id for p in plugins]
        # Should be in canonical order: webchat, telegram, discord
        assert ids.index("webchat") < ids.index("telegram")
        assert ids.index("telegram") < ids.index("discord")

    def test_list_channel_ids(self):
        from openclaw.channels.registry import ChannelRegistry
        reg = ChannelRegistry()
        reg.register(self._make_mock_plugin("telegram"))
        reg.register(self._make_mock_plugin("discord"))
        ids = reg.list_channel_ids()
        assert "telegram" in ids
        assert "discord" in ids

    def test_alias_lookup(self):
        from openclaw.channels.registry import ChannelRegistry
        reg = ChannelRegistry()
        reg.register(self._make_mock_plugin("telegram"))
        assert reg.get("tg") is not None  # alias
        assert reg.get("telegram") is not None

    def test_get_nonexistent(self):
        from openclaw.channels.registry import ChannelRegistry
        reg = ChannelRegistry()
        assert reg.get("nope") is None

    @pytest.mark.asyncio
    async def test_start_all_enabled(self):
        from openclaw.channels.registry import ChannelRegistry
        from openclaw.channels.base import ChannelState
        reg = ChannelRegistry()
        plugin = self._make_mock_plugin("telegram", enabled=True, configured=True)
        reg.register(plugin)
        handler = AsyncMock()
        await reg.start_all(handler)
        plugin.start.assert_called_once()
        status = reg.get_status("telegram")
        assert status.state == ChannelState.RUNNING

    @pytest.mark.asyncio
    async def test_start_all_disabled(self):
        from openclaw.channels.registry import ChannelRegistry
        from openclaw.channels.base import ChannelState
        reg = ChannelRegistry()
        plugin = self._make_mock_plugin("telegram", enabled=False)
        reg.register(plugin)
        await reg.start_all(AsyncMock())
        plugin.start.assert_not_called()
        status = reg.get_status("telegram")
        assert status.state == ChannelState.DISABLED

    @pytest.mark.asyncio
    async def test_start_all_not_configured(self):
        from openclaw.channels.registry import ChannelRegistry
        from openclaw.channels.base import ChannelState
        reg = ChannelRegistry()
        plugin = self._make_mock_plugin("telegram", enabled=True, configured=False)
        reg.register(plugin)
        await reg.start_all(AsyncMock())
        plugin.start.assert_not_called()
        status = reg.get_status("telegram")
        assert status.state == ChannelState.STOPPED

    @pytest.mark.asyncio
    async def test_start_failure_sets_error(self):
        from openclaw.channels.registry import ChannelRegistry
        from openclaw.channels.base import ChannelState
        reg = ChannelRegistry()
        plugin = self._make_mock_plugin("telegram")
        plugin.start = AsyncMock(side_effect=RuntimeError("connection failed"))
        reg.register(plugin)
        await reg.start_all(AsyncMock())
        status = reg.get_status("telegram")
        assert status.state == ChannelState.ERROR
        assert "connection failed" in status.error

    @pytest.mark.asyncio
    async def test_stop_all(self):
        from openclaw.channels.registry import ChannelRegistry
        from openclaw.channels.base import ChannelState
        reg = ChannelRegistry()
        plugin = self._make_mock_plugin("telegram")
        reg.register(plugin)
        await reg.start_all(AsyncMock())
        await reg.stop_all()
        plugin.stop.assert_called_once()
        status = reg.get_status("telegram")
        assert status.state == ChannelState.STOPPED

    def test_get_all_status(self):
        from openclaw.channels.registry import ChannelRegistry
        reg = ChannelRegistry()
        reg.register(self._make_mock_plugin("telegram", "Telegram"))
        reg.register(self._make_mock_plugin("discord", "Discord", enabled=False))
        status = reg.get_all_status()
        assert "telegram" in status
        assert "discord" in status
        assert status["telegram"]["enabled"] is True
        assert status["discord"]["enabled"] is False
        assert status["telegram"]["label"] == "Telegram"

    def test_normalize_channel_id(self):
        from openclaw.channels.registry import normalize_channel_id
        assert normalize_channel_id("telegram") == "telegram"
        assert normalize_channel_id("tg") == "telegram"
        assert normalize_channel_id("TG") == "telegram"
        assert normalize_channel_id("wa") == "whatsapp"
        assert normalize_channel_id("dc") == "discord"
        assert normalize_channel_id("web") == "webchat"
        assert normalize_channel_id("unknown") == "unknown"


# ============================
# 4. Auto-Reply Engine Tests
# ============================

class TestAutoReplyEngine:
    """Test the auto-reply pipeline."""

    @pytest.mark.asyncio
    async def test_handle_message_basic(self):
        from openclaw.channels.auto_reply import AutoReplyEngine
        from openclaw.channels.base import InboundMessage
        from openclaw.agent.runtime import AgentRunResult

        mock_agent = AsyncMock()
        mock_agent.run = AsyncMock(return_value=AgentRunResult(
            text="Hello there!",
            payloads=[{"text": "Hello there!"}],
        ))

        engine = AutoReplyEngine(agent=mock_agent)
        msg = InboundMessage(
            body="Hi!",
            channel="webchat",
            session_key="agent:main:webchat:direct:anon",
            sender_id="anon",
        )

        result = await engine.handle_message(msg)
        assert result is not None
        assert result.text == "Hello there!"
        mock_agent.run.assert_called_once()
        call_kwargs = mock_agent.run.call_args.kwargs
        assert call_kwargs["message"] == "Hi!"
        assert call_kwargs["session_key"] == "agent:main:webchat:direct:anon"

    @pytest.mark.asyncio
    async def test_handle_message_with_delivery(self):
        from openclaw.channels.auto_reply import AutoReplyEngine
        from openclaw.channels.base import InboundMessage, DeliveryResult
        from openclaw.agent.runtime import AgentRunResult

        mock_agent = AsyncMock()
        mock_agent.run = AsyncMock(return_value=AgentRunResult(
            text="Reply!",
            payloads=[{"text": "Reply!"}],
        ))

        deliver_fn = AsyncMock(return_value=DeliveryResult(ok=True))
        engine = AutoReplyEngine(agent=mock_agent, deliver_reply=deliver_fn)

        msg = InboundMessage(
            body="Hello",
            channel="telegram",
            session_key="agent:main:telegram:direct:123",
            sender_id="123",
            originating_to="123",
        )

        result = await engine.handle_message(msg)
        assert result is not None
        deliver_fn.assert_called_once()
        call_args = deliver_fn.call_args
        assert call_args[0][0] == "telegram"  # channel
        assert call_args[0][1] == "123"       # to
        assert call_args[0][2].text == "Reply!"

    @pytest.mark.asyncio
    async def test_handle_message_error(self):
        from openclaw.channels.auto_reply import AutoReplyEngine
        from openclaw.channels.base import InboundMessage

        mock_agent = AsyncMock()
        mock_agent.run = AsyncMock(side_effect=RuntimeError("LLM down"))

        engine = AutoReplyEngine(agent=mock_agent)
        msg = InboundMessage(
            body="Hi",
            channel="webchat",
            session_key="agent:main:webchat:direct:anon",
        )

        result = await engine.handle_message(msg)
        assert result is None  # Error returns None

    @pytest.mark.asyncio
    async def test_handle_message_emits_events(self):
        from openclaw.channels.auto_reply import AutoReplyEngine
        from openclaw.channels.base import InboundMessage
        from openclaw.agent.runtime import AgentRunResult
        from openclaw.infra.agent_events import AgentEventBus

        mock_agent = AsyncMock()
        mock_agent.run = AsyncMock(return_value=AgentRunResult(
            text="done",
            payloads=[{"text": "done"}],
        ))

        # Use a fresh event bus
        bus = AgentEventBus()
        received = []
        bus.add_listener(lambda e: received.append(e))

        engine = AutoReplyEngine(agent=mock_agent)
        engine._event_bus = bus

        msg = InboundMessage(
            body="Hi",
            channel="webchat",
            session_key="s1",
        )

        await engine.handle_message(msg)

        # Should have emitted lifecycle start + end
        lifecycle_events = [e for e in received if e.stream == "lifecycle"]
        assert len(lifecycle_events) >= 2
        assert lifecycle_events[0].data["phase"] == "start"
        assert lifecycle_events[-1].data["phase"] == "end"


# ============================
# 5. Gateway Chat Wiring Tests
# ============================

class TestGatewayChatWiring:
    """Test the gateway ↔ agent wiring via HTTP/WS."""

    @pytest.mark.asyncio
    async def test_http_health_still_works(self):
        """Verify Phase 1 endpoints still work after Phase 4 changes."""
        from openclaw.gateway.server import GatewayServer
        from fastapi.testclient import TestClient

        server = GatewayServer(port=18790)
        with TestClient(server.app) as client:
            resp = client.get("/health")
            assert resp.status_code == 200
            assert resp.json()["status"] == "ok"

    @pytest.mark.asyncio
    async def test_http_api_health(self):
        from openclaw.gateway.server import GatewayServer
        from fastapi.testclient import TestClient

        server = GatewayServer(port=18790)
        with TestClient(server.app) as client:
            resp = client.get("/api/health")
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "ok"
            assert "version" in data

    @pytest.mark.asyncio
    async def test_chat_history_method(self):
        """Test chat.history returns empty for new session."""
        from openclaw.gateway.server import GatewayServer

        server = GatewayServer(port=18790)
        result = await server._handle_chat_history({
            "sessionKey": "agent:main:webchat:direct:test",
            "limit": 10,
        })
        assert result["ok"] is True
        assert "messages" in result["payload"]

    @pytest.mark.asyncio
    async def test_chat_abort_nonexistent(self):
        """Test chat.abort with no active runs."""
        from openclaw.gateway.server import GatewayServer

        server = GatewayServer(port=18790)
        result = await server._handle_chat_abort({
            "runId": "no-such-run",
        })
        assert result["ok"] is True
        assert result["payload"]["aborted"] is False

    @pytest.mark.asyncio
    async def test_chat_abort_by_session(self):
        """Test chat.abort by session key."""
        from openclaw.gateway.server import GatewayServer
        from openclaw.infra.agent_events import get_event_bus

        server = GatewayServer(port=18790)
        bus = get_event_bus()
        abort_evt = asyncio.Event()
        bus.register_active_run("test-run", "test-session", abort_evt)

        result = await server._handle_chat_abort({
            "sessionKey": "test-session",
        })
        assert result["ok"] is True
        assert result["payload"]["aborted"] is True
        assert "test-run" in result["payload"]["runIds"]
        assert abort_evt.is_set()

        # Cleanup
        bus.deregister_active_run("test-run")

    @pytest.mark.asyncio
    async def test_sessions_list_method(self):
        """Test sessions.list returns sessions."""
        from openclaw.gateway.server import GatewayServer

        server = GatewayServer(port=18790)
        server._init_agent_runtime()
        result = await server._handle_sessions_list({})
        assert result["ok"] is True
        payload = result["payload"]
        assert "sessions" in payload
        assert "count" in payload

    @pytest.mark.asyncio
    async def test_channels_status_method(self):
        """Test channels.status returns channel info."""
        from openclaw.gateway.server import GatewayServer

        server = GatewayServer(port=18790)
        result = await server._handle_method("channels.status", {}, MagicMock())
        assert result["ok"] is True
        assert "channels" in result["payload"]

    @pytest.mark.asyncio
    async def test_handle_method_health(self):
        from openclaw.gateway.server import GatewayServer
        server = GatewayServer(port=18790)
        result = await server._handle_method("health", {}, MagicMock())
        assert result["ok"] is True
        assert result["payload"]["status"] == "ok"

    @pytest.mark.asyncio
    async def test_handle_method_unknown(self):
        from openclaw.gateway.server import GatewayServer
        server = GatewayServer(port=18790)
        result = await server._handle_method("totally.fake.method", {}, MagicMock())
        assert result["ok"] is False
        assert "Unknown method" in result["error"]["message"]

    @pytest.mark.asyncio
    async def test_handle_send_no_channel(self):
        from openclaw.gateway.server import GatewayServer
        server = GatewayServer(port=18790)
        result = await server._handle_send({"to": "user", "message": "hi", "channel": "nope"})
        assert result["ok"] is False

    @pytest.mark.asyncio
    async def test_handle_send_missing_params(self):
        from openclaw.gateway.server import GatewayServer
        server = GatewayServer(port=18790)
        result = await server._handle_send({"to": "", "message": ""})
        assert result["ok"] is False

    @pytest.mark.asyncio
    async def test_init_agent_runtime(self):
        """Test agent runtime initializes correctly with tools."""
        from openclaw.gateway.server import GatewayServer

        server = GatewayServer(port=18790)
        server._init_agent_runtime()
        assert server._agent_runtime is not None
        assert server._auto_reply is not None
        # Should have tools registered
        assert len(server._agent_runtime._tools) >= 5  # exec, process, read, write, edit, message


# ============================
# 6. Channel Registry Singleton
# ============================

class TestChannelRegistrySingleton:
    """Test the singleton pattern."""

    def test_get_channel_registry(self):
        from openclaw.channels.registry import get_channel_registry
        r1 = get_channel_registry()
        r2 = get_channel_registry()
        assert r1 is r2


# ============================
# 7. Event Bus Error Handling
# ============================

class TestEventBusErrorHandling:
    """Test error resilience in the event bus."""

    def test_listener_error_doesnt_crash(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()

        def bad_listener(e):
            raise ValueError("boom")

        good_received = []
        bus.add_listener(bad_listener)
        bus.add_listener(lambda e: good_received.append(e))

        # Should not raise, and good listener should still receive
        bus.emit("r1", "lifecycle", {"phase": "start"})
        assert len(good_received) == 1

    def test_emit_error_convenience(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        received = []
        bus.add_listener(lambda e: received.append(e))
        bus.emit_error("r1", "something broke", "s1")
        assert received[0].stream == "error"
        assert received[0].data["message"] == "something broke"

    def test_emit_lifecycle_error(self):
        from openclaw.infra.agent_events import AgentEventBus
        bus = AgentEventBus()
        received = []
        bus.add_listener(lambda e: received.append(e))
        bus.emit_lifecycle_error("r1", "kaboom", "s1")
        assert received[0].stream == "lifecycle"
        assert received[0].data["phase"] == "error"
        assert received[0].data["error"] == "kaboom"


# ============================
# 8. Gateway Agent Runtime Init
# ============================

class TestGatewayAgentInit:
    """Test that the gateway properly initializes agent components."""

    def test_agent_runtime_has_tools(self):
        from openclaw.gateway.server import GatewayServer
        server = GatewayServer(port=18791)
        server._init_agent_runtime()

        tool_names = [t["function"]["name"] for t in server._agent_runtime._tools]
        assert "exec" in tool_names
        assert "read" in tool_names
        assert "write" in tool_names
        assert "edit" in tool_names
        assert "process" in tool_names
        assert "message" in tool_names

    def test_auto_reply_engine_created(self):
        from openclaw.gateway.server import GatewayServer
        from openclaw.channels.auto_reply import AutoReplyEngine
        server = GatewayServer(port=18791)
        server._init_agent_runtime()
        assert server._auto_reply is not None

    def test_event_bus_wired(self):
        from openclaw.gateway.server import GatewayServer
        server = GatewayServer(port=18791)
        server._init_agent_runtime()
        server._wire_event_bus()
        # Event bus should have async listeners
        assert len(server._event_bus._async_listeners) >= 1


# ============================
# 9. Telegram Formatting Tests
# ============================

class TestTelegramFormatting:
    """Test markdown → Telegram HTML conversion and text chunking."""

    def test_escape_html(self):
        from openclaw.channels.telegram.format import escape_html
        assert escape_html("<script>alert('xss')</script>") == "&lt;script&gt;alert('xss')&lt;/script&gt;"

    def test_bold(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        assert "<b>bold</b>" in markdown_to_telegram_html("**bold**")

    def test_italic(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        assert "<i>italic</i>" in markdown_to_telegram_html("*italic*")

    def test_inline_code(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        result = markdown_to_telegram_html("`code`")
        assert "<code>" in result
        assert "code" in result

    def test_code_block(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        result = markdown_to_telegram_html("```python\nprint('hello')\n```")
        assert "<pre>" in result
        assert "<code" in result
        assert "print" in result

    def test_code_block_with_language(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        result = markdown_to_telegram_html("```javascript\nconsole.log('hi')\n```")
        assert 'language-javascript' in result

    def test_strikethrough(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        assert "<s>strike</s>" in markdown_to_telegram_html("~~strike~~")

    def test_spoiler(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        assert "<tg-spoiler>secret</tg-spoiler>" in markdown_to_telegram_html("||secret||")

    def test_link(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        result = markdown_to_telegram_html("[click](https://example.com)")
        assert '<a href="https://example.com">click</a>' in result

    def test_blockquote(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        result = markdown_to_telegram_html("> quoted text")
        assert "<blockquote>" in result
        assert "quoted text" in result

    def test_complex_formatting(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        text = "**Bold** and *italic* with `code` and a [link](https://x.com)"
        result = markdown_to_telegram_html(text)
        assert "<b>Bold</b>" in result
        assert "<i>italic</i>" in result
        assert "<code>" in result
        assert '<a href=' in result

    def test_fallback_on_error(self):
        from openclaw.channels.telegram.format import markdown_to_telegram_html
        # Simple text should always work
        assert "hello" in markdown_to_telegram_html("hello")

    def test_chunk_text_short(self):
        from openclaw.channels.telegram.format import chunk_text
        result = chunk_text("short text", limit=100)
        assert result == ["short text"]

    def test_chunk_text_splits(self):
        from openclaw.channels.telegram.format import chunk_text
        text = "A" * 50 + "\n\n" + "B" * 50
        result = chunk_text(text, limit=60)
        assert len(result) >= 2
        assert "A" in result[0]
        assert "B" in result[-1]

    def test_chunk_text_splits_on_newline(self):
        from openclaw.channels.telegram.format import chunk_text
        text = "Line 1\nLine 2\nLine 3\nLine 4"
        result = chunk_text(text, limit=15)
        assert len(result) >= 2

    def test_chunk_text_hard_split(self):
        from openclaw.channels.telegram.format import chunk_text
        text = "A" * 200
        result = chunk_text(text, limit=50)
        assert len(result) == 4
        for chunk in result:
            assert len(chunk) <= 50

    def test_chunk_preserves_content(self):
        from openclaw.channels.telegram.format import chunk_text
        text = "Hello World " * 100
        chunks = chunk_text(text, limit=100)
        reassembled = " ".join(chunks)
        # All content should be preserved (modulo whitespace)
        assert text.strip().replace("  ", " ") in reassembled.replace("  ", " ") or \
            len("".join(chunks)) >= len(text.strip()) - len(chunks)


# ============================
# 10. Telegram Channel Tests
# ============================

class TestTelegramChannel:
    """Test the Telegram channel plugin."""

    def test_channel_id(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        ch = TelegramChannel()
        assert ch.id == "telegram"

    def test_channel_meta(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        ch = TelegramChannel()
        assert ch.meta.id == "telegram"
        assert ch.meta.label == "Telegram"
        assert ch.meta.order == 2

    def test_channel_capabilities(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.channels.base import ChatType
        ch = TelegramChannel()
        caps = ch.capabilities
        assert ChatType.DIRECT in caps.chat_types
        assert ChatType.GROUP in caps.chat_types
        assert caps.media is True
        assert caps.reactions is True
        assert caps.reply is True

    def test_is_configured_no_token(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.config.schema import OpenClawConfig
        config = OpenClawConfig()
        ch = TelegramChannel(config=config)
        assert ch.is_configured() is False

    def test_is_configured_with_token(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.config.schema import OpenClawConfig
        config = OpenClawConfig(
            channels={"telegram": {"token": "123:ABC", "enabled": True}}
        )
        ch = TelegramChannel(config=config)
        assert ch.is_configured() is True

    def test_is_enabled_default(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        ch = TelegramChannel()
        # Default is False in schema (enabled: bool = False)
        assert ch.is_enabled() is False

    def test_is_enabled_enabled(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.config.schema import OpenClawConfig
        config = OpenClawConfig(
            channels={"telegram": {"enabled": True, "token": "123:ABC"}}
        )
        ch = TelegramChannel(config=config)
        assert ch.is_enabled() is True

    def test_is_enabled_disabled(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.config.schema import OpenClawConfig
        config = OpenClawConfig(
            channels={"telegram": {"enabled": False}}
        )
        ch = TelegramChannel(config=config)
        assert ch.is_enabled() is False

    @pytest.mark.asyncio
    async def test_send_without_bot(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.channels.base import OutboundMessage
        ch = TelegramChannel()
        result = await ch.send("12345", OutboundMessage(text="hi"))
        assert result.ok is False
        assert "not started" in result.error.lower()

    @pytest.mark.asyncio
    async def test_send_invalid_chat_id(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.channels.base import OutboundMessage
        ch = TelegramChannel()
        ch._bot = MagicMock()  # Fake bot
        result = await ch.send("not_a_number", OutboundMessage(text="hi"))
        assert result.ok is False
        assert "Invalid" in result.error

    @pytest.mark.asyncio
    async def test_send_success(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.channels.base import OutboundMessage

        ch = TelegramChannel()
        mock_bot = AsyncMock()
        mock_msg = MagicMock()
        mock_msg.message_id = 42
        mock_bot.send_message = AsyncMock(return_value=mock_msg)
        ch._bot = mock_bot

        result = await ch.send("12345", OutboundMessage(text="Hello!"))
        assert result.ok is True
        assert result.message_id == "42"
        mock_bot.send_message.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_with_long_message_chunks(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.channels.base import OutboundMessage

        ch = TelegramChannel()
        mock_bot = AsyncMock()
        mock_msg = MagicMock()
        mock_msg.message_id = 99
        mock_bot.send_message = AsyncMock(return_value=mock_msg)
        ch._bot = mock_bot

        long_text = "A" * 5000  # Over 4096 limit
        result = await ch.send("12345", OutboundMessage(text=long_text))
        assert result.ok is True
        assert mock_bot.send_message.call_count >= 2  # Must chunk

    @pytest.mark.asyncio
    async def test_start_without_token_raises(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.config.schema import OpenClawConfig
        config = OpenClawConfig()
        ch = TelegramChannel(config=config)
        with pytest.raises(RuntimeError, match="token not configured"):
            await ch.start(AsyncMock())

    @pytest.mark.asyncio
    async def test_handle_incoming_dm(self):
        """Test inbound DM message processing."""
        from openclaw.channels.telegram.channel import TelegramChannel

        ch = TelegramChannel()
        received = []
        ch._on_message = AsyncMock(side_effect=lambda msg: received.append(msg))
        ch._bot = MagicMock()

        # Create a mock Telegram message (DM)
        message = MagicMock()
        message.text = "Hello bot!"
        message.caption = None
        message.chat.type = "private"
        message.chat.id = 12345
        message.from_user.id = 12345
        message.from_user.first_name = "John"
        message.from_user.last_name = "Doe"
        message.from_user.username = "johndoe"
        message.message_id = 1
        message.photo = None
        message.entities = None
        message.reply_to_message = None

        await ch._handle_incoming(message)

        assert len(received) == 1
        inbound = received[0]
        assert inbound.body == "Hello bot!"
        assert inbound.channel == "telegram"
        assert inbound.sender_id == "12345"
        assert inbound.sender_name == "John Doe"
        assert "telegram" in inbound.session_key
        assert "direct" in inbound.session_key

    @pytest.mark.asyncio
    async def test_handle_incoming_empty_text_ignored(self):
        from openclaw.channels.telegram.channel import TelegramChannel

        ch = TelegramChannel()
        ch._on_message = AsyncMock()

        message = MagicMock()
        message.text = ""
        message.caption = None

        await ch._handle_incoming(message)
        ch._on_message.assert_not_called()

    @pytest.mark.asyncio
    async def test_handle_incoming_group_without_mention_ignored(self):
        from openclaw.channels.telegram.channel import TelegramChannel

        ch = TelegramChannel()
        received = []
        ch._on_message = AsyncMock(side_effect=lambda msg: received.append(msg))
        ch._bot = MagicMock()
        ch._bot._me = MagicMock()
        ch._bot._me.username = "mybot"
        ch._bot._me.id = 999

        message = MagicMock()
        message.text = "Hello everyone"
        message.caption = None
        message.chat.type = "group"
        message.chat.id = -100
        message.from_user.id = 1
        message.entities = None
        message.reply_to_message = None

        await ch._handle_incoming(message)
        assert len(received) == 0  # Bot not mentioned → ignored

    @pytest.mark.asyncio
    async def test_handle_incoming_channel_ignored(self):
        from openclaw.channels.telegram.channel import TelegramChannel

        ch = TelegramChannel()
        ch._on_message = AsyncMock()

        message = MagicMock()
        message.text = "Channel post"
        message.caption = None
        message.chat.type = "channel"

        await ch._handle_incoming(message)
        ch._on_message.assert_not_called()

    def test_strip_bot_mention(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        ch = TelegramChannel()
        ch._bot = MagicMock()
        ch._bot._me = MagicMock()
        ch._bot._me.username = "mybot"
        result = ch._strip_bot_mention("@mybot what is 2+2?")
        assert result == "what is 2+2?"

    def test_strip_bot_mention_no_bot(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        ch = TelegramChannel()
        result = ch._strip_bot_mention("@mybot hello")
        assert result == "@mybot hello"  # No bot info → unchanged


# ============================
# 11. Channel Plugin Protocol Tests
# ============================

class TestChannelPluginProtocol:
    """Test that TelegramChannel conforms to ChannelPlugin protocol."""

    def test_telegram_is_channel_plugin(self):
        from openclaw.channels.base import ChannelPlugin
        from openclaw.channels.telegram.channel import TelegramChannel
        ch = TelegramChannel()
        # Runtime checkable protocol
        assert isinstance(ch, ChannelPlugin)

    def test_telegram_has_all_methods(self):
        from openclaw.channels.telegram.channel import TelegramChannel
        ch = TelegramChannel()
        assert hasattr(ch, 'id')
        assert hasattr(ch, 'meta')
        assert hasattr(ch, 'capabilities')
        assert hasattr(ch, 'start')
        assert hasattr(ch, 'stop')
        assert hasattr(ch, 'send')
        assert hasattr(ch, 'is_configured')
        assert hasattr(ch, 'is_enabled')


# ============================
# 12. Integration: Registry + Telegram
# ============================

class TestRegistryTelegramIntegration:
    """Test registering Telegram in the channel registry."""

    def test_register_telegram(self):
        from openclaw.channels.registry import ChannelRegistry
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.config.schema import OpenClawConfig

        reg = ChannelRegistry()
        config = OpenClawConfig(
            channels={"telegram": {"token": "123:ABC", "enabled": True}}
        )
        tg = TelegramChannel(config=config)
        reg.register(tg)

        assert reg.get("telegram") is tg
        assert reg.get("tg") is tg  # alias

    def test_register_unconfigured_telegram(self):
        from openclaw.channels.registry import ChannelRegistry
        from openclaw.channels.telegram.channel import TelegramChannel
        from openclaw.channels.base import ChannelState

        reg = ChannelRegistry()
        tg = TelegramChannel()  # No token
        reg.register(tg)

        status = reg.get_all_status()
        assert "telegram" in status
        assert status["telegram"]["configured"] is False
