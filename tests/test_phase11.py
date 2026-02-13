"""Phase 11 — Feature Depth: Tests for all new Phase 11 features.

Covers:
  - New agent tools (web_search, web_fetch, image_generation, canvas, cron, session, channel_action)
  - Agent runtime features (thinking, stream_coalescer, directives, response_template)
  - Gateway RPC handlers (sessions, agents, skills, cron, nodes, misc)
  - PTY exec support
  - Config hot-reload
"""

import asyncio
import json
import os
import time
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


# =============================================================================
# 1. NEW AGENT TOOLS
# =============================================================================

class TestWebSearchTool:
    """Tests for web_search tool."""

    def test_create_web_search_tool(self):
        from openclaw.tools.web_search_tool import create_web_search_tool
        tool = create_web_search_tool()
        assert tool.name == "web_search"
        assert "query" in tool.parameters["properties"]
        assert "query" in tool.parameters["required"]

    @pytest.mark.asyncio
    async def test_web_search_missing_query(self):
        from openclaw.tools.web_search_tool import web_search_execute
        result = await web_search_execute("tc1", {})
        assert result.is_error
        assert "required" in result.to_text().lower()

    @pytest.mark.asyncio
    async def test_web_search_custom_fn(self):
        async def mock_search(q, n, p):
            return [{"title": "Test", "url": "https://example.com", "snippet": "A test", "position": 1}]

        from openclaw.tools.web_search_tool import create_web_search_tool
        tool = create_web_search_tool(search_fn=mock_search)
        result = await tool.execute("tc1", {"query": "hello"})
        assert not result.is_error
        text = result.to_text()
        assert "Test" in text
        assert "example.com" in text

    def test_web_search_schema_has_provider(self):
        from openclaw.tools.web_search_tool import WEB_SEARCH_SCHEMA
        assert "provider" in WEB_SEARCH_SCHEMA["properties"]
        assert "enum" in WEB_SEARCH_SCHEMA["properties"]["provider"]


class TestWebFetchTool:
    """Tests for web_fetch tool."""

    def test_create_web_fetch_tool(self):
        from openclaw.tools.web_fetch_tool import create_web_fetch_tool
        tool = create_web_fetch_tool()
        assert tool.name == "web_fetch"
        assert "url" in tool.parameters["properties"]

    @pytest.mark.asyncio
    async def test_web_fetch_missing_url(self):
        from openclaw.tools.web_fetch_tool import web_fetch_execute
        result = await web_fetch_execute("tc1", {})
        assert result.is_error

    def test_ssrf_protection(self):
        from openclaw.tools.web_fetch_tool import _is_safe_url
        assert not _is_safe_url("http://localhost:8080")
        assert not _is_safe_url("http://127.0.0.1")
        assert not _is_safe_url("http://169.254.169.254")
        assert not _is_safe_url("ftp://example.com")
        assert _is_safe_url("https://example.com")
        assert _is_safe_url("http://google.com")

    def test_html_to_text(self):
        from openclaw.tools.web_fetch_tool import _html_to_text
        html = "<html><body><h1>Hello</h1><p>World</p><script>evil()</script></body></html>"
        text = _html_to_text(html)
        assert "Hello" in text
        assert "World" in text
        assert "evil" not in text


class TestImageGenerationTool:
    """Tests for image_generation tool."""

    def test_create_image_gen_tool(self):
        from openclaw.tools.image_generation_tool import create_image_generation_tool
        tool = create_image_generation_tool()
        assert tool.name == "image_generation"
        assert "prompt" in tool.parameters["properties"]

    @pytest.mark.asyncio
    async def test_image_gen_missing_prompt(self):
        from openclaw.tools.image_generation_tool import image_gen_execute
        result = await image_gen_execute("tc1", {})
        assert result.is_error

    @pytest.mark.asyncio
    async def test_image_gen_custom_fn(self):
        async def mock_gen(prompt, opts):
            return {"url": "https://img.example.com/1.png", "provider": "test", "model": "test-v1"}

        from openclaw.tools.image_generation_tool import create_image_generation_tool
        tool = create_image_generation_tool(generate_fn=mock_gen)
        result = await tool.execute("tc1", {"prompt": "a cat"})
        assert not result.is_error
        assert "img.example.com" in result.to_text()


class TestCanvasTool:
    """Tests for canvas tool."""

    def test_create_canvas_tool(self):
        from openclaw.tools.canvas_tool import create_canvas_tool
        tool = create_canvas_tool()
        assert tool.name == "canvas"

    @pytest.mark.asyncio
    async def test_canvas_create(self):
        from openclaw.tools.canvas_tool import canvas_execute, _canvas_store
        _canvas_store.clear()
        result = await canvas_execute("tc1", {"action": "create", "type": "html", "title": "Test", "content": "<h1>Hi</h1>"})
        assert not result.is_error
        data = json.loads(result.to_text())
        assert data["status"] == "created"
        assert data["canvas_id"] in _canvas_store

    @pytest.mark.asyncio
    async def test_canvas_update(self):
        from openclaw.tools.canvas_tool import canvas_execute, _canvas_store
        _canvas_store.clear()
        r1 = await canvas_execute("tc1", {"action": "create", "type": "html", "title": "T", "content": "v1"})
        cid = json.loads(r1.to_text())["canvas_id"]

        r2 = await canvas_execute("tc2", {"action": "update", "canvas_id": cid, "content": "v2"})
        assert not r2.is_error
        assert _canvas_store[cid]["content"] == "v2"
        assert _canvas_store[cid]["version"] == 2

    @pytest.mark.asyncio
    async def test_canvas_close(self):
        from openclaw.tools.canvas_tool import canvas_execute, _canvas_store
        _canvas_store.clear()
        r1 = await canvas_execute("tc1", {"action": "create", "type": "html"})
        cid = json.loads(r1.to_text())["canvas_id"]

        r2 = await canvas_execute("tc2", {"action": "close", "canvas_id": cid})
        assert not r2.is_error
        assert cid not in _canvas_store

    @pytest.mark.asyncio
    async def test_canvas_update_missing_id(self):
        from openclaw.tools.canvas_tool import canvas_execute
        result = await canvas_execute("tc1", {"action": "update"})
        assert result.is_error


class TestCronTool:
    """Tests for cron tool."""

    def test_create_cron_tool(self):
        from openclaw.tools.cron_tool import create_cron_tool
        tool = create_cron_tool()
        assert tool.name == "cron"
        assert "action" in tool.parameters["properties"]


class TestSessionTool:
    """Tests for session management tool."""

    def test_create_session_tool(self):
        from openclaw.tools.session_tools import create_session_tool
        tool = create_session_tool()
        assert tool.name == "session"
        assert "action" in tool.parameters["properties"]
        assert "session_key" in tool.parameters["properties"]


class TestChannelActionTool:
    """Tests for channel action tool."""

    def test_create_channel_action_tool(self):
        from openclaw.tools.channel_action_tools import create_channel_action_tool
        tool = create_channel_action_tool()
        assert tool.name == "channel_action"

    @pytest.mark.asyncio
    async def test_channel_action_missing_channel(self):
        from openclaw.tools.channel_action_tools import channel_action_execute
        result = await channel_action_execute("tc1", {"action": "react"})
        assert result.is_error
        assert "channel" in result.to_text().lower()

    @pytest.mark.asyncio
    async def test_channel_action_missing_emoji(self):
        from openclaw.tools.channel_action_tools import channel_action_execute
        result = await channel_action_execute("tc1", {"action": "react", "channel": "telegram"})
        assert result.is_error
        assert "emoji" in result.to_text().lower()

    @pytest.mark.asyncio
    async def test_channel_action_custom_fn(self):
        async def mock_fn(channel, action, params):
            return {"delivered": True}

        from openclaw.tools.channel_action_tools import create_channel_action_tool
        tool = create_channel_action_tool(action_fn=mock_fn)
        result = await tool.execute("tc1", {
            "action": "react", "channel": "telegram",
            "message_id": "123", "emoji": "👍",
        })
        assert not result.is_error


class TestToolsInit:
    """Tests for tools __init__.py assembly."""

    def test_create_coding_tools(self):
        from openclaw.tools import create_coding_tools
        tools = create_coding_tools()
        names = [t.name for t in tools]
        assert "exec" in names
        assert "message" in names
        assert len(tools) == 6

    def test_create_extended_tools(self):
        from openclaw.tools import create_extended_tools
        tools = create_extended_tools()
        names = [t.name for t in tools]
        assert "web_search" in names
        assert "web_fetch" in names
        assert "image_generation" in names
        assert "canvas" in names
        assert "cron" in names
        assert "session" in names
        assert "channel_action" in names
        assert len(tools) == 13  # 6 core + 7 extended


# =============================================================================
# 2. AGENT RUNTIME FEATURES
# =============================================================================

class TestThinking:
    """Tests for thinking.py."""

    def test_think_level_enum(self):
        from openclaw.agent.thinking import ThinkLevel
        assert ThinkLevel.OFF.value == "off"
        assert ThinkLevel.HIGH.value == "high"
        assert ThinkLevel.XHIGH.value == "xhigh"

    def test_normalize_think_level(self):
        from openclaw.agent.thinking import normalize_think_level, ThinkLevel
        assert normalize_think_level("off") == ThinkLevel.OFF
        assert normalize_think_level("high") == ThinkLevel.HIGH
        assert normalize_think_level("max") == ThinkLevel.XHIGH
        assert normalize_think_level("yes") == ThinkLevel.MEDIUM
        assert normalize_think_level("3") == ThinkLevel.MEDIUM
        assert normalize_think_level(None) == ThinkLevel.OFF
        assert normalize_think_level("garbage") == ThinkLevel.OFF
        assert normalize_think_level(ThinkLevel.LOW) == ThinkLevel.LOW

    def test_map_thinking_params_anthropic(self):
        from openclaw.agent.thinking import map_thinking_params, ThinkLevel
        params = map_thinking_params(ThinkLevel.HIGH, "anthropic", "claude-3.5-sonnet")
        assert "thinking" in params
        assert params["thinking"]["type"] == "enabled"
        assert params["thinking"]["budget_tokens"] == 25600

    def test_map_thinking_params_openai(self):
        from openclaw.agent.thinking import map_thinking_params, ThinkLevel
        params = map_thinking_params(ThinkLevel.MEDIUM, "openai", "o1-preview")
        assert params.get("reasoning_effort") == "medium"

    def test_map_thinking_params_off(self):
        from openclaw.agent.thinking import map_thinking_params, ThinkLevel
        params = map_thinking_params(ThinkLevel.OFF, "anthropic", "claude-3.5-sonnet")
        assert params == {}

    def test_pick_fallback_think_level(self):
        from openclaw.agent.thinking import pick_fallback_think_level, ThinkLevel
        # Should find fallback for thinking-related error
        result = pick_fallback_think_level("budget_tokens not supported", {ThinkLevel.HIGH})
        assert result is not None
        assert result != ThinkLevel.HIGH

        # Non-thinking error should return None
        result = pick_fallback_think_level("rate limit exceeded", set())
        assert result is None

    def test_supports_thinking(self):
        from openclaw.agent.thinking import supports_thinking
        assert supports_thinking("anthropic", "claude-3.5-sonnet")
        assert supports_thinking("openai", "o1-preview")
        assert not supports_thinking("openai", "gpt-4o")


class TestStreamCoalescer:
    """Tests for stream_coalescer.py."""

    @pytest.mark.asyncio
    async def test_passthrough_when_disabled(self):
        from openclaw.agent.stream_coalescer import StreamCoalescer, CoalesceConfig
        flushed = []
        c = StreamCoalescer(CoalesceConfig(enabled=False), on_flush=lambda t: flushed.append(t))
        await c.enqueue("hello")
        await c.enqueue(" world")
        assert flushed == ["hello", " world"]

    @pytest.mark.asyncio
    async def test_buffer_until_max_chars(self):
        from openclaw.agent.stream_coalescer import StreamCoalescer, CoalesceConfig
        flushed = []
        c = StreamCoalescer(
            CoalesceConfig(min_chars=10, max_chars=20, idle_ms=0, enabled=True),
            on_flush=lambda t: flushed.append(t),
        )
        await c.enqueue("short")  # 5 chars, under min
        assert len(flushed) == 0
        await c.enqueue("x" * 20)  # Now 25 chars, over max
        assert len(flushed) == 1
        assert len(flushed[0]) == 25

    @pytest.mark.asyncio
    async def test_flush_remaining(self):
        from openclaw.agent.stream_coalescer import StreamCoalescer, CoalesceConfig
        flushed = []
        c = StreamCoalescer(
            CoalesceConfig(min_chars=100, max_chars=200, idle_ms=0, enabled=True),
            on_flush=lambda t: flushed.append(t),
        )
        await c.enqueue("buffered")
        assert len(flushed) == 0
        await c.flush()
        assert flushed == ["buffered"]

    @pytest.mark.asyncio
    async def test_paragraph_flush(self):
        from openclaw.agent.stream_coalescer import StreamCoalescer, CoalesceConfig
        flushed = []
        c = StreamCoalescer(
            CoalesceConfig(min_chars=5, max_chars=500, idle_ms=0, flush_on_newline=True, enabled=True),
            on_flush=lambda t: flushed.append(t),
        )
        await c.enqueue("Hello world\n\nNew paragraph")
        assert len(flushed) == 1


class TestDirectives:
    """Tests for directives.py."""

    def test_parse_think_directive(self):
        from openclaw.agent.directives import parse_inline_directives
        result = parse_inline_directives("/think high\nWhat is Python?")
        assert result.think_level == "high"
        assert result.cleaned_message == "What is Python?"
        assert len(result.raw_directives) == 1

    def test_parse_model_directive(self):
        from openclaw.agent.directives import parse_inline_directives
        result = parse_inline_directives("/model gpt-4o\nHello")
        assert result.model == "gpt-4o"
        assert result.cleaned_message == "Hello"

    def test_parse_verbose_directive(self):
        from openclaw.agent.directives import parse_inline_directives
        result = parse_inline_directives("/verbose on\nExplain this")
        assert result.verbose is True
        assert result.cleaned_message == "Explain this"

    def test_parse_exec_directive(self):
        from openclaw.agent.directives import parse_inline_directives
        result = parse_inline_directives("/exec off\nDo something")
        assert result.exec_enabled is False

    def test_parse_clear_directive(self):
        from openclaw.agent.directives import parse_inline_directives
        result = parse_inline_directives("/clear\nStart fresh")
        assert result.clear is True

    def test_parse_temperature_directive(self):
        from openclaw.agent.directives import parse_inline_directives
        result = parse_inline_directives("/temp 0.7\nBe creative")
        assert result.temperature == 0.7

    def test_parse_multiple_directives(self):
        from openclaw.agent.directives import parse_inline_directives
        result = parse_inline_directives("/think high\n/model gpt-4o\nDo something complex")
        assert result.think_level == "high"
        assert result.model == "gpt-4o"
        assert result.cleaned_message == "Do something complex"
        assert len(result.raw_directives) == 2

    def test_no_directives(self):
        from openclaw.agent.directives import parse_inline_directives
        result = parse_inline_directives("Just a normal message")
        assert not result.has_directives
        assert result.cleaned_message == "Just a normal message"

    def test_streaming_directive_accumulator(self):
        from openclaw.agent.directives import StreamingDirectiveAccumulator
        acc = StreamingDirectiveAccumulator()
        clean = acc.process("Hello [[reply:123]] world")
        assert clean == "Hello  world"
        assert len(acc.directives) == 1
        assert acc.directives[0].name == "reply"
        assert acc.directives[0].value == "123"

    def test_streaming_partial_tag(self):
        from openclaw.agent.directives import StreamingDirectiveAccumulator
        acc = StreamingDirectiveAccumulator()
        clean1 = acc.process("Hello [[rep")
        assert clean1 == "Hello "
        clean2 = acc.process("ly:456]] world")
        assert clean2 == " world"
        assert len(acc.directives) == 1


class TestResponseTemplate:
    """Tests for response_template.py."""

    def test_resolve_basic_template(self):
        from openclaw.agent.response_template import resolve_response_prefix_template
        result = resolve_response_prefix_template("{model}", model="gpt-4o")
        assert result == "GPT-4o"

    def test_resolve_multi_var_template(self):
        from openclaw.agent.response_template import resolve_response_prefix_template
        result = resolve_response_prefix_template(
            "[{provider}/{model}]",
            model="claude-3-5-sonnet-20241022",
            provider="anthropic",
        )
        assert result == "[Anthropic/Claude 3.5S]"

    def test_extract_short_model_name(self):
        from openclaw.agent.response_template import extract_short_model_name
        assert extract_short_model_name("gpt-4o-2024-05-13") == "GPT-4o"
        assert extract_short_model_name("claude-3-5-sonnet-20241022") == "Claude 3.5S"
        assert extract_short_model_name("o1-preview") == "o1"
        assert extract_short_model_name("") == "Unknown"

    def test_resolve_empty_template(self):
        from openclaw.agent.response_template import resolve_response_prefix_template
        assert resolve_response_prefix_template("") == ""
        assert resolve_response_prefix_template("", model="gpt-4") == ""

    def test_thinking_level_in_template(self):
        from openclaw.agent.response_template import resolve_response_prefix_template
        result = resolve_response_prefix_template("{model} [{thinkingLevel}]", model="o1", thinking_level="high")
        assert "high" in result

    def test_extract_short_provider_name(self):
        from openclaw.agent.response_template import extract_short_provider_name
        assert extract_short_provider_name("openai") == "OpenAI"
        assert extract_short_provider_name("anthropic") == "Anthropic"
        assert extract_short_provider_name("") == "LLM"


# =============================================================================
# 3. CONFIG HOT-RELOAD
# =============================================================================

class TestConfigHotReload:
    """Tests for config hot-reload."""

    def test_config_watcher_creation(self):
        from openclaw.config.hot_reload import ConfigWatcher
        watcher = ConfigWatcher("/tmp/test_config.json")
        assert not watcher.is_running

    def test_config_watcher_callbacks(self):
        from openclaw.config.hot_reload import ConfigWatcher
        watcher = ConfigWatcher("/tmp/test_config.json")
        callback = AsyncMock()
        watcher.on_change(callback)
        assert len(watcher._callbacks) == 1
        watcher.remove_callback(callback)
        assert len(watcher._callbacks) == 0

    def test_create_config_watcher_singleton(self):
        from openclaw.config.hot_reload import create_config_watcher, get_config_watcher
        watcher = create_config_watcher("/tmp/test.json")
        assert get_config_watcher() is watcher


# =============================================================================
# 4. PTY EXEC SUPPORT
# =============================================================================

class TestPtyExec:
    """Tests for PTY support in exec tool."""

    def test_exec_schema_has_pty(self):
        from openclaw.tools.exec_tool import EXEC_SCHEMA
        assert "pty" in EXEC_SCHEMA["properties"]
        assert EXEC_SCHEMA["properties"]["pty"]["type"] == "boolean"


# =============================================================================
# 5. GATEWAY RPC HANDLERS
# =============================================================================

class TestGatewayPhase11Handlers:
    """Tests for Phase 11 gateway RPC handler routing.

    We test that the dispatch method routes to the correct handlers
    by checking that we get a proper response (not "not yet implemented").
    """

    def _make_server(self):
        """Create a minimal server instance for testing."""
        from openclaw.gateway.server import GatewayServer
        server = GatewayServer.__new__(GatewayServer)
        server._agent_runtime = None
        server._event_bus = MagicMock()
        server._session_locks = {}
        server.state = MagicMock()
        return server

    @pytest.mark.asyncio
    async def test_sessions_reset_no_runtime(self):
        server = self._make_server()
        result = await server._handle_sessions_reset({"sessionKey": "test"})
        assert result["ok"] is False

    @pytest.mark.asyncio
    async def test_sessions_delete_no_key(self):
        server = self._make_server()
        result = await server._handle_sessions_delete({})
        assert result["ok"] is False
        assert "sessionKey" in result["error"]["message"]

    @pytest.mark.asyncio
    async def test_sessions_preview_no_runtime(self):
        server = self._make_server()
        result = await server._handle_sessions_preview({"sessionKey": "test"})
        assert result["ok"] is False

    @pytest.mark.asyncio
    async def test_sessions_compact_no_runtime(self):
        server = self._make_server()
        result = await server._handle_sessions_compact({"sessionKey": "test"})
        assert result["ok"] is False

    @pytest.mark.asyncio
    async def test_channels_logout_no_channel(self):
        server = self._make_server()
        result = await server._handle_channels_logout({})
        assert result["ok"] is False

    def test_skills_status(self):
        server = self._make_server()
        result = server._handle_skills_status({})
        # Should not crash — either succeeds or returns error
        assert "ok" in result

    def test_cron_status(self):
        server = self._make_server()
        result = server._handle_cron_status({})
        assert "ok" in result

    def test_cron_list(self):
        server = self._make_server()
        result = server._handle_cron_list({})
        assert "ok" in result

    def test_cron_runs(self):
        server = self._make_server()
        result = server._handle_cron_runs({})
        assert result["ok"] is True

    def test_talk_mode(self):
        server = self._make_server()
        result = server._handle_talk_mode({"enabled": True})
        assert result["ok"] is True
        assert result["payload"]["talkMode"] is True

    def test_wake(self):
        server = self._make_server()
        result = server._handle_wake({})
        assert result["ok"] is True
        assert result["payload"]["awake"] is True

    def test_last_heartbeat(self):
        server = self._make_server()
        result = server._handle_last_heartbeat({})
        assert result["ok"] is True
        assert "lastHeartbeat" in result["payload"]

    def test_set_heartbeats(self):
        server = self._make_server()
        result = server._handle_set_heartbeats({"interval": 5000})
        assert result["ok"] is True

    def test_usage_status(self):
        server = self._make_server()
        result = server._handle_usage_status({})
        assert result["ok"] is True

    def test_usage_cost(self):
        server = self._make_server()
        result = server._handle_usage_cost({})
        assert result["ok"] is True
        assert "totalCost" in result["payload"]

    @pytest.mark.asyncio
    async def test_update_run(self):
        server = self._make_server()
        result = await server._handle_update_run({})
        assert result["ok"] is True

    @pytest.mark.asyncio
    async def test_browser_request(self):
        server = self._make_server()
        result = await server._handle_browser_request({"url": "https://example.com"})
        assert result["ok"] is True

    def test_system_presence(self):
        server = self._make_server()
        result = server._handle_system_presence({"status": "active"}, MagicMock())
        assert result["ok"] is True

    def test_system_event(self):
        server = self._make_server()
        result = server._handle_system_event({"type": "test"}, MagicMock())
        assert result["ok"] is True

    def test_logs_tail(self):
        server = self._make_server()
        result = server._handle_logs_tail({"limit": 50})
        assert result["ok"] is True

    def test_exec_approvals_node_get(self):
        server = self._make_server()
        result = server._handle_exec_approvals_node_get({"nodeId": "node1"})
        assert result["ok"] is True

    def test_exec_approvals_node_set(self):
        server = self._make_server()
        result = server._handle_exec_approvals_node_set({"nodeId": "node1"})
        assert result["ok"] is True

    def test_exec_approvals_node_get_no_id(self):
        server = self._make_server()
        result = server._handle_exec_approvals_node_get({})
        assert result["ok"] is False

    @pytest.mark.asyncio
    async def test_agent_wait(self):
        server = self._make_server()
        result = await server._handle_agent_wait({"timeout": 0.01})
        assert result["ok"] is True

    @pytest.mark.asyncio
    async def test_skills_install(self):
        server = self._make_server()
        result = await server._handle_skills_install({"name": "test-skill"})
        assert result["ok"] is True

    @pytest.mark.asyncio
    async def test_skills_update(self):
        server = self._make_server()
        result = await server._handle_skills_update({"name": "test-skill"})
        assert result["ok"] is True

    def test_cron_add_no_name(self):
        server = self._make_server()
        result = server._handle_cron_add({})
        assert result["ok"] is False

    def test_cron_update_no_id(self):
        server = self._make_server()
        result = server._handle_cron_update({})
        assert result["ok"] is False

    def test_cron_remove_no_id(self):
        server = self._make_server()
        result = server._handle_cron_remove({})
        assert result["ok"] is False

    def test_node_rename_no_params(self):
        server = self._make_server()
        result = server._handle_node_rename({})
        assert result["ok"] is False

    def test_node_pair_verify_no_id(self):
        server = self._make_server()
        result = server._handle_node_pair_verify({})
        assert result["ok"] is False

    @pytest.mark.asyncio
    async def test_sessions_patch_no_runtime(self):
        server = self._make_server()
        result = await server._handle_sessions_patch({"sessionKey": "test", "summary": "new"})
        assert result["ok"] is False


# =============================================================================
# 6. MODELS.PY UPDATES
# =============================================================================

class TestModelsUpdates:
    """Tests for thinking field additions to StreamChunk and LLMResponse."""

    def test_stream_chunk_thinking(self):
        from openclaw.agent.models import StreamChunk
        chunk = StreamChunk(text="hello", thinking="reasoning about hello")
        assert chunk.thinking == "reasoning about hello"

    def test_stream_chunk_default_thinking(self):
        from openclaw.agent.models import StreamChunk
        chunk = StreamChunk(text="hello")
        assert chunk.thinking == ""

    def test_llm_response_thinking(self):
        from openclaw.agent.models import LLMResponse
        resp = LLMResponse(text="answer", thinking="chain of thought")
        assert resp.thinking == "chain of thought"
