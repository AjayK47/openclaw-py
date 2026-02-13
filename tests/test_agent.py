"""
Tests for Phase 2: Agent Runtime + Session Management
======================================================

These tests cover:
    - LLM models (parsing, token counting, context windows)
    - Workspace management (ensure, load bootstrap files)
    - Session keys (parsing, building, classification)
    - Session store (JSONL read/write, metadata CRUD)
    - Session manager (create, load, list, reset, delete)
    - System prompt builder
    - Compaction (chunking, summarization)
    - Model failover (error classification, fallback chain)
    - Agent runtime (integration test with mocks)
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# =============================================================================
# MODEL TESTS
# =============================================================================


class TestModelParsing:
    """Tests for model reference parsing."""

    def test_parse_with_provider(self):
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("anthropic/claude-sonnet-4-20250514")
        assert ref is not None
        assert ref.provider == "anthropic"
        assert ref.model == "claude-sonnet-4-20250514"

    def test_parse_openai(self):
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("openai/gpt-4o")
        assert ref is not None
        assert ref.provider == "openai"
        assert ref.model == "gpt-4o"

    def test_parse_bare_model_uses_default_provider(self):
        """Bare model names use the default provider (anthropic), not inference."""
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("claude-sonnet-4-20250514")
        assert ref is not None
        assert ref.provider == "anthropic"

    def test_parse_bare_gpt_default_provider(self):
        """Bare GPT model uses default provider, not inferred 'openai'."""
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("gpt-4o")
        assert ref is not None
        assert ref.provider == "anthropic"  # default provider, not inferred

    def test_parse_bare_gemini_default_provider(self):
        """Bare Gemini model uses default provider, not inferred 'google'."""
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("gemini-2.5-pro")
        assert ref is not None
        assert ref.provider == "anthropic"  # default provider, not inferred

    def test_parse_bare_with_custom_default(self):
        """Bare model names use the specified default_provider."""
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("gpt-4o", default_provider="openai")
        assert ref is not None
        assert ref.provider == "openai"
        assert ref.model == "gpt-4o"

    def test_parse_anthropic_alias_normalization(self):
        """Anthropic model aliases are normalized when provider is anthropic."""
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("anthropic/sonnet-4")
        assert ref is not None
        assert ref.provider == "anthropic"
        assert ref.model == "claude-sonnet-4-20250514"

    def test_parse_google_model_normalization(self):
        """Google model names are normalized (gemini-3-pro → gemini-3-pro-preview)."""
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("google/gemini-3-pro")
        assert ref is not None
        assert ref.provider == "google"
        assert ref.model == "gemini-3-pro-preview"

    def test_parse_ollama(self):
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("ollama/llama3.1")
        assert ref is not None
        assert ref.provider == "ollama"
        assert ref.model == "llama3.1"

    def test_parse_empty(self):
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("")
        assert ref is None

    def test_parse_provider_only(self):
        from openclaw.agent.models import parse_model_ref
        ref = parse_model_ref("anthropic/")
        assert ref is None

    def test_model_ref_key(self):
        from openclaw.agent.models import ModelRef
        ref = ModelRef(provider="anthropic", model="claude-sonnet-4-20250514")
        assert ref.key == "anthropic/claude-sonnet-4-20250514"


class TestProviderNormalization:
    """Tests for provider ID normalization.

    Reference only handles 4 special cases: z.ai→zai, opencode-zen→opencode,
    qwen→qwen-portal, kimi-code→kimi-coding. Everything else is passthrough.
    """

    def test_zai_alias(self):
        from openclaw.agent.models import normalize_provider_id
        assert normalize_provider_id("z.ai") == "zai"
        assert normalize_provider_id("z-ai") == "zai"

    def test_opencode_zen_alias(self):
        from openclaw.agent.models import normalize_provider_id
        assert normalize_provider_id("opencode-zen") == "opencode"

    def test_qwen_alias(self):
        from openclaw.agent.models import normalize_provider_id
        assert normalize_provider_id("qwen") == "qwen-portal"

    def test_kimi_code_alias(self):
        from openclaw.agent.models import normalize_provider_id
        assert normalize_provider_id("kimi-code") == "kimi-coding"

    def test_case_insensitive(self):
        from openclaw.agent.models import normalize_provider_id
        assert normalize_provider_id("ANTHROPIC") == "anthropic"
        assert normalize_provider_id("OpenAI") == "openai"

    def test_passthrough_no_invented_aliases(self):
        """Providers that aren't in the 4 special cases pass through as-is."""
        from openclaw.agent.models import normalize_provider_id
        assert normalize_provider_id("claude") == "claude"  # NOT 'anthropic'
        assert normalize_provider_id("gpt") == "gpt"  # NOT 'openai'
        assert normalize_provider_id("gemini") == "gemini"  # NOT 'google'
        assert normalize_provider_id("local") == "local"  # NOT 'ollama'
        assert normalize_provider_id("custom") == "custom"


class TestContextWindow:
    """Tests for context window resolution."""

    def test_known_model(self):
        from openclaw.agent.models import resolve_context_window
        assert resolve_context_window("gpt-4o") == 128_000

    def test_claude_model(self):
        from openclaw.agent.models import resolve_context_window
        assert resolve_context_window("claude-sonnet-4-20250514") == 200_000

    def test_unknown_model_default(self):
        from openclaw.agent.models import resolve_context_window, DEFAULT_CONTEXT_TOKENS
        assert resolve_context_window("unknown-model-42") == DEFAULT_CONTEXT_TOKENS


class TestTokenCounting:
    """Tests for token estimation."""

    def test_empty_string(self):
        from openclaw.agent.models import estimate_tokens
        assert estimate_tokens("") == 0

    def test_short_string(self):
        from openclaw.agent.models import estimate_tokens
        tokens = estimate_tokens("Hello, world!")
        assert tokens > 0
        assert tokens < 20

    def test_messages_tokens(self):
        from openclaw.agent.models import estimate_messages_tokens
        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there!"},
        ]
        tokens = estimate_messages_tokens(messages)
        assert tokens > 0

    def test_empty_messages(self):
        from openclaw.agent.models import estimate_messages_tokens
        assert estimate_messages_tokens([]) == 0


class TestLLMProvider:
    """Tests for the LLM provider."""

    def test_resolve_model_default(self):
        from openclaw.agent.models import LLMProvider
        llm = LLMProvider()
        ref = llm.resolve_model(None)
        assert ref.provider == "anthropic"

    def test_resolve_model_explicit(self):
        from openclaw.agent.models import LLMProvider
        llm = LLMProvider()
        ref = llm.resolve_model("openai/gpt-4o")
        assert ref.provider == "openai"
        assert ref.model == "gpt-4o"

    def test_build_litellm_model_openai(self):
        from openclaw.agent.models import LLMProvider, ModelRef
        llm = LLMProvider()
        ref = ModelRef(provider="openai", model="gpt-4o")
        assert llm._build_litellm_model(ref) == "gpt-4o"

    def test_build_litellm_model_anthropic(self):
        from openclaw.agent.models import LLMProvider, ModelRef
        llm = LLMProvider()
        ref = ModelRef(provider="anthropic", model="claude-sonnet-4-20250514")
        assert llm._build_litellm_model(ref) == "anthropic/claude-sonnet-4-20250514"


# =============================================================================
# WORKSPACE TESTS
# =============================================================================


class TestWorkspace:
    """Tests for workspace management."""

    def test_ensure_workspace(self):
        from openclaw.agent.workspace import ensure_workspace
        with tempfile.TemporaryDirectory() as tmpdir:
            info = ensure_workspace(tmpdir)
            assert info.dir == tmpdir
            # Default templates should be created
            assert os.path.isfile(os.path.join(tmpdir, "AGENTS.md"))
            assert os.path.isfile(os.path.join(tmpdir, "SOUL.md"))

    def test_ensure_workspace_no_overwrite(self):
        from openclaw.agent.workspace import ensure_workspace
        with tempfile.TemporaryDirectory() as tmpdir:
            # Write a custom AGENTS.md
            agents_path = os.path.join(tmpdir, "AGENTS.md")
            custom_content = "# Custom instructions"
            with open(agents_path, "w") as f:
                f.write(custom_content)

            ensure_workspace(tmpdir)

            # Should NOT overwrite existing file
            with open(agents_path, "r") as f:
                assert f.read() == custom_content

    def test_load_bootstrap_files(self):
        from openclaw.agent.workspace import load_bootstrap_files
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create AGENTS.md
            with open(os.path.join(tmpdir, "AGENTS.md"), "w") as f:
                f.write("# Instructions\nDo things.")

            files = load_bootstrap_files(tmpdir)
            agents = next((f for f in files if f.name == "AGENTS.md"), None)
            assert agents is not None
            assert not agents.missing
            assert agents.content == "# Instructions\nDo things."

    def test_load_bootstrap_files_missing(self):
        from openclaw.agent.workspace import load_bootstrap_files
        with tempfile.TemporaryDirectory() as tmpdir:
            files = load_bootstrap_files(tmpdir)
            # All files should be reported as missing
            for f in files:
                assert f.missing

    def test_strip_front_matter(self):
        from openclaw.agent.workspace import _strip_front_matter
        content = "---\ntitle: Test\n---\n\nActual content"
        result = _strip_front_matter(content)
        assert result == "Actual content"

    def test_strip_front_matter_none(self):
        from openclaw.agent.workspace import _strip_front_matter
        content = "No front matter here"
        assert _strip_front_matter(content) == content

    def test_resolve_default_workspace_dir(self):
        from openclaw.agent.workspace import resolve_default_workspace_dir
        result = resolve_default_workspace_dir()
        assert ".openclaw-py" in result
        assert "workspace" in result

    def test_resolve_workspace_env_override(self):
        from openclaw.agent.workspace import resolve_default_workspace_dir
        with patch.dict(os.environ, {"OPENCLAW_WORKSPACE_DIR": "/custom/workspace"}):
            assert resolve_default_workspace_dir() == "/custom/workspace"


# =============================================================================
# SESSION KEY TESTS
# =============================================================================


class TestSessionKey:
    """Tests for session key utilities."""

    def test_build_session_key(self):
        from openclaw.session.key import build_session_key
        key = build_session_key("main", "telegram", "direct", "123")
        assert key == "agent:main:telegram:direct:123"

    def test_build_session_key_defaults(self):
        from openclaw.session.key import build_session_key
        key = build_session_key()
        assert key == "agent:main:webchat:direct:anonymous"

    def test_parse_session_key(self):
        from openclaw.session.key import parse_agent_session_key
        parsed = parse_agent_session_key("agent:main:telegram:direct:123")
        assert parsed is not None
        assert parsed.agent_id == "main"
        assert parsed.rest == "telegram:direct:123"

    def test_parse_invalid_key(self):
        from openclaw.session.key import parse_agent_session_key
        parsed = parse_agent_session_key("invalid-key")
        assert parsed is None

    def test_classify_direct(self):
        from openclaw.session.key import classify_session_key
        assert classify_session_key("agent:main:webchat:direct:anon") == "direct"

    def test_classify_group(self):
        from openclaw.session.key import classify_session_key
        assert classify_session_key("agent:main:discord:group:server-chan") == "group"

    def test_classify_global(self):
        from openclaw.session.key import classify_session_key
        assert classify_session_key("global") == "global"

    def test_classify_unknown(self):
        from openclaw.session.key import classify_session_key
        assert classify_session_key("unknown") == "unknown"

    def test_is_cron_run(self):
        from openclaw.session.key import is_cron_run_session_key
        assert is_cron_run_session_key("cron-run:daily-backup")
        assert is_cron_run_session_key("cron:run:cleanup")
        assert not is_cron_run_session_key("agent:main:webchat:direct:anon")

    def test_normalize_agent_id(self):
        from openclaw.session.key import normalize_agent_id
        assert normalize_agent_id("MAIN") == "main"
        assert normalize_agent_id("  Bot  ") == "bot"
        assert normalize_agent_id("") == "main"


# =============================================================================
# SESSION STORE TESTS
# =============================================================================


class TestSessionStore:
    """Tests for JSONL session store."""

    def test_transcript_roundtrip(self):
        from openclaw.session.store import (
            TranscriptMessage,
            append_to_transcript,
            read_transcript,
            delete_transcript,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                sid = "test-session-001"

                # Write messages
                msg1 = TranscriptMessage(role="user", content="Hello!", ts=1000)
                msg2 = TranscriptMessage(role="assistant", content="Hi there!", ts=2000)
                append_to_transcript(sid, msg1)
                append_to_transcript(sid, msg2)

                # Read back
                messages = read_transcript(sid)
                assert len(messages) == 2
                assert messages[0].role == "user"
                assert messages[0].content == "Hello!"
                assert messages[1].role == "assistant"
                assert messages[1].content == "Hi there!"

                # Clean up
                assert delete_transcript(sid)

    def test_transcript_empty(self):
        from openclaw.session.store import read_transcript
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                messages = read_transcript("nonexistent")
                assert messages == []

    def test_transcript_overwrite(self):
        from openclaw.session.store import (
            TranscriptMessage,
            append_to_transcript,
            overwrite_transcript,
            read_transcript,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                sid = "test-overwrite-001"

                # Write 5 messages
                for i in range(5):
                    append_to_transcript(sid, TranscriptMessage(
                        role="user", content=f"msg {i}",
                    ))

                assert len(read_transcript(sid)) == 5

                # Overwrite with 2
                overwrite_transcript(sid, [
                    TranscriptMessage(role="system", content="Summary"),
                    TranscriptMessage(role="user", content="Last msg"),
                ])

                messages = read_transcript(sid)
                assert len(messages) == 2
                assert messages[0].role == "system"
                assert messages[1].content == "Last msg"

    def test_transcript_message_to_dict(self):
        from openclaw.session.store import TranscriptMessage
        msg = TranscriptMessage(
            role="assistant",
            content="Hello",
            tool_calls=[{"id": "tc1", "type": "function", "function": {"name": "test", "arguments": "{}"}}],
            ts=1234,
        )
        d = msg.to_dict()
        assert d["role"] == "assistant"
        assert d["content"] == "Hello"
        assert len(d["tool_calls"]) == 1
        assert d["ts"] == 1234

    def test_transcript_message_to_llm_message(self):
        from openclaw.session.store import TranscriptMessage
        msg = TranscriptMessage(role="user", content="Hi", tool_call_id="tc1", name="test_tool")
        llm_msg = msg.to_llm_message()
        assert llm_msg["role"] == "user"
        assert llm_msg["content"] == "Hi"
        assert llm_msg["tool_call_id"] == "tc1"
        assert llm_msg["name"] == "test_tool"

    def test_session_store_roundtrip(self):
        from openclaw.session.store import (
            SessionEntry,
            load_session_store,
            save_session_store,
            upsert_session_entry,
            delete_session_entry,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                # Save
                entry = SessionEntry(
                    session_id="s1",
                    session_key="agent:main:webchat:direct:anon",
                    created_at=1000,
                    updated_at=2000,
                    display_name="Test Session",
                )
                upsert_session_entry("agent:main:webchat:direct:anon", entry)

                # Load
                store = load_session_store()
                assert "agent:main:webchat:direct:anon" in store
                loaded = store["agent:main:webchat:direct:anon"]
                assert loaded.session_id == "s1"
                assert loaded.display_name == "Test Session"

                # Delete
                assert delete_session_entry("agent:main:webchat:direct:anon")
                store = load_session_store()
                assert "agent:main:webchat:direct:anon" not in store

    def test_first_user_message(self):
        from openclaw.session.store import (
            TranscriptMessage,
            append_to_transcript,
            read_first_user_message,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                sid = "test-first-msg"
                append_to_transcript(sid, TranscriptMessage(role="system", content="System prompt"))
                append_to_transcript(sid, TranscriptMessage(role="user", content="Hello!"))
                append_to_transcript(sid, TranscriptMessage(role="assistant", content="Hi!"))

                first = read_first_user_message(sid)
                assert first == "Hello!"

    def test_last_message_preview(self):
        from openclaw.session.store import (
            TranscriptMessage,
            append_to_transcript,
            read_last_message_preview,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                sid = "test-last-msg"
                append_to_transcript(sid, TranscriptMessage(role="user", content="Hello"))
                append_to_transcript(sid, TranscriptMessage(role="assistant", content="World"))

                preview = read_last_message_preview(sid)
                assert preview == "World"


# =============================================================================
# SESSION MANAGER TESTS
# =============================================================================


class TestSessionManager:
    """Tests for the high-level SessionManager."""

    def test_create_session(self):
        from openclaw.session.manager import SessionManager
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                mgr = SessionManager()
                entry = mgr.create_session(
                    agent_id="main",
                    channel="webchat",
                    kind="direct",
                    peer_id="test-user",
                )
                assert entry.session_id
                assert entry.session_key == "agent:main:webchat:direct:test-user"

    def test_get_or_create_session_new(self):
        from openclaw.session.manager import SessionManager
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                mgr = SessionManager()
                key = "agent:main:webchat:direct:new-user"
                entry = mgr.get_or_create_session(key)
                assert entry.session_id

    def test_get_or_create_session_existing(self):
        from openclaw.session.manager import SessionManager
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                mgr = SessionManager()
                key = "agent:main:webchat:direct:exist-user"
                e1 = mgr.create_session(key)
                e2 = mgr.get_or_create_session(key)
                assert e1.session_id == e2.session_id

    def test_append_and_load_messages(self):
        from openclaw.session.manager import SessionManager
        from openclaw.session.store import TranscriptMessage
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                mgr = SessionManager()
                key = "agent:main:cli:direct:local"
                mgr.create_session(key)

                mgr.append_message(key, TranscriptMessage(role="user", content="Hello"))
                mgr.append_message(key, TranscriptMessage(role="assistant", content="Hi!"))

                messages = mgr.load_messages(key)
                assert len(messages) == 2

    def test_append_messages_batch(self):
        from openclaw.session.manager import SessionManager
        from openclaw.session.store import TranscriptMessage
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                mgr = SessionManager()
                key = "agent:main:cli:direct:batch"
                mgr.create_session(key)

                mgr.append_messages(key, [
                    TranscriptMessage(role="user", content="A"),
                    TranscriptMessage(role="assistant", content="B"),
                    TranscriptMessage(role="user", content="C"),
                ])

                messages = mgr.load_messages(key)
                assert len(messages) == 3

    def test_reset_session(self):
        from openclaw.session.manager import SessionManager
        from openclaw.session.store import TranscriptMessage
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                mgr = SessionManager()
                key = "agent:main:webchat:direct:reset-me"
                e1 = mgr.create_session(key)
                mgr.append_message(key, TranscriptMessage(role="user", content="Hello"))

                assert len(mgr.load_messages(key)) == 1

                assert mgr.reset_session(key)

                # Session still exists but messages are gone
                e2 = mgr.load_session(key)
                assert e2 is not None
                assert e2.session_id != e1.session_id  # New session ID
                assert len(mgr.load_messages(key)) == 0

    def test_delete_session(self):
        from openclaw.session.manager import SessionManager
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                mgr = SessionManager()
                key = "agent:main:webchat:direct:delete-me"
                mgr.create_session(key)

                assert mgr.delete_session(key)
                assert mgr.load_session(key) is None

    def test_list_sessions(self):
        from openclaw.session.manager import SessionManager
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                mgr = SessionManager()
                mgr.create_session("agent:main:webchat:direct:user1")
                mgr.create_session("agent:main:webchat:direct:user2")
                mgr.create_session("agent:main:telegram:direct:user3")

                result = mgr.list_sessions()
                assert result.count == 3

    def test_list_sessions_limit(self):
        from openclaw.session.manager import SessionManager
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                mgr = SessionManager()
                for i in range(5):
                    mgr.create_session(f"agent:main:webchat:direct:user{i}")

                result = mgr.list_sessions(limit=2)
                assert result.count == 2

    def test_limit_history_turns(self):
        from openclaw.session.manager import SessionManager
        from openclaw.session.store import TranscriptMessage
        mgr = SessionManager()
        messages = [
            TranscriptMessage(role="user", content="msg1"),
            TranscriptMessage(role="assistant", content="resp1"),
            TranscriptMessage(role="user", content="msg2"),
            TranscriptMessage(role="assistant", content="resp2"),
            TranscriptMessage(role="user", content="msg3"),
            TranscriptMessage(role="assistant", content="resp3"),
        ]
        limited = mgr._limit_history_turns(messages, 2)
        assert len(limited) == 4  # last 2 user turns + their responses
        assert limited[0].content == "msg2"

    def test_derive_title_display_name(self):
        from openclaw.session.manager import SessionManager
        from openclaw.session.store import SessionEntry
        mgr = SessionManager()
        entry = SessionEntry(
            session_id="s1",
            session_key="k1",
            display_name="My Chat",
        )
        assert mgr._derive_title(entry) == "My Chat"

    def test_derive_title_from_first_message(self):
        from openclaw.session.manager import SessionManager
        from openclaw.session.store import SessionEntry, TranscriptMessage, append_to_transcript
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                mgr = SessionManager()
                sid = "test-derive-title"
                append_to_transcript(sid, TranscriptMessage(role="user", content="How do I deploy to AWS?"))
                entry = SessionEntry(session_id=sid, session_key="k1")
                title = mgr._derive_title(entry)
                assert title == "How do I deploy to AWS?"


# =============================================================================
# SYSTEM PROMPT TESTS
# =============================================================================


class TestSystemPrompt:
    """Tests for system prompt building."""

    def test_build_identity(self):
        from openclaw.agent.prompt import build_identity_section
        result = build_identity_section()
        assert "OpenClaw" in result

    def test_build_identity_with_soul(self):
        from openclaw.agent.prompt import build_identity_section
        result = build_identity_section("I am a friendly bot.")
        assert "I am a friendly bot." in result

    def test_build_instructions(self):
        from openclaw.agent.prompt import build_instructions_section
        result = build_instructions_section("Follow these rules")
        assert "<instructions>" in result
        assert "Follow these rules" in result

    def test_build_instructions_empty(self):
        from openclaw.agent.prompt import build_instructions_section
        assert build_instructions_section(None) == ""

    def test_build_tools_section(self):
        from openclaw.agent.prompt import build_tools_section
        result = build_tools_section(tool_names=["read_file", "exec_command"])
        assert "<tools>" in result
        assert "read_file" in result

    def test_build_workspace_section(self):
        from openclaw.agent.prompt import build_workspace_section
        result = build_workspace_section("/home/user/project")
        assert "<workspace>" in result
        assert "/home/user/project" in result

    def test_build_runtime_section(self):
        from openclaw.agent.prompt import build_runtime_section
        result = build_runtime_section("gpt-4o", "openai")
        assert "<runtime>" in result
        assert "openai/gpt-4o" in result

    def test_build_time_section(self):
        from openclaw.agent.prompt import build_time_section
        result = build_time_section()
        assert "<time>" in result
        assert "Current time" in result

    def test_build_full_prompt(self):
        from openclaw.agent.prompt import build_system_prompt
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create bootstrap files
            with open(os.path.join(tmpdir, "AGENTS.md"), "w") as f:
                f.write("Be helpful.")
            with open(os.path.join(tmpdir, "SOUL.md"), "w") as f:
                f.write("I am friendly.")

            prompt = build_system_prompt(
                workspace_dir=tmpdir,
                model="gpt-4o",
                provider="openai",
                tool_names=["read_file"],
            )

            assert "OpenClaw" in prompt
            assert "Be helpful." in prompt
            assert "I am friendly." in prompt
            assert "read_file" in prompt
            assert "openai/gpt-4o" in prompt
            assert "<runtime>" in prompt
            assert "<time>" in prompt

    def test_build_prompt_no_workspace(self):
        from openclaw.agent.prompt import build_system_prompt
        from openclaw.agent.workspace import WorkspaceBootstrapFile
        prompt = build_system_prompt(
            bootstrap_files=[
                WorkspaceBootstrapFile(name="AGENTS.md", path="/fake", content="Test", missing=False),
            ],
        )
        assert "Test" in prompt


# =============================================================================
# COMPACTION TESTS
# =============================================================================


class TestCompactionChunking:
    """Tests for message chunking logic."""

    def test_split_empty(self):
        from openclaw.agent.compaction import split_messages_by_token_share
        assert split_messages_by_token_share([]) == []

    def test_split_single_part(self):
        from openclaw.agent.compaction import split_messages_by_token_share
        from openclaw.session.store import TranscriptMessage
        messages = [TranscriptMessage(role="user", content="Hello")]
        chunks = split_messages_by_token_share(messages, parts=1)
        assert len(chunks) == 1

    def test_split_two_parts(self):
        from openclaw.agent.compaction import split_messages_by_token_share
        from openclaw.session.store import TranscriptMessage
        messages = [
            TranscriptMessage(role="user", content=f"Message {i} " * 50)
            for i in range(10)
        ]
        chunks = split_messages_by_token_share(messages, parts=2)
        assert len(chunks) == 2
        total_msgs = sum(len(c) for c in chunks)
        assert total_msgs == 10

    def test_chunk_by_max_tokens(self):
        from openclaw.agent.compaction import chunk_messages_by_max_tokens
        from openclaw.session.store import TranscriptMessage
        messages = [
            TranscriptMessage(role="user", content="A" * 500)
            for _ in range(10)
        ]
        chunks = chunk_messages_by_max_tokens(messages, max_tokens=500)
        assert len(chunks) > 1
        total = sum(len(c) for c in chunks)
        assert total == 10


class TestCompactionResult:
    """Tests for compact_session."""

    @pytest.mark.asyncio
    async def test_compact_empty(self):
        from openclaw.agent.compaction import compact_session
        from openclaw.agent.models import LLMProvider
        llm = LLMProvider()
        result = await compact_session([], llm)
        assert result.ok
        assert not result.compacted
        assert result.reason == "empty"

    @pytest.mark.asyncio
    async def test_compact_within_limit(self):
        from openclaw.agent.compaction import compact_session
        from openclaw.agent.models import LLMProvider
        from openclaw.session.store import TranscriptMessage
        llm = LLMProvider()
        messages = [
            TranscriptMessage(role="user", content="Short message"),
        ]
        result = await compact_session(messages, llm, context_window=200_000)
        assert result.ok
        assert not result.compacted
        assert result.reason == "within_limit"


# =============================================================================
# FAILOVER TESTS
# =============================================================================


class TestErrorClassification:
    """Tests for error classification.

    Reference FailoverReason: auth | format | rate_limit | billing | timeout | unknown
    """

    def test_rate_limit(self):
        from openclaw.agent.failover import classify_failover_reason
        assert classify_failover_reason("Error 429: rate limit exceeded") == "rate_limit"
        assert classify_failover_reason("Too many requests") == "rate_limit"

    def test_overloaded_is_rate_limit(self):
        from openclaw.agent.failover import classify_failover_reason
        assert classify_failover_reason("overloaded_error") == "rate_limit"
        assert classify_failover_reason("Server is overloaded") == "rate_limit"

    def test_auth_error(self):
        from openclaw.agent.failover import classify_failover_reason
        assert classify_failover_reason("Invalid API key provided") == "auth"
        assert classify_failover_reason("unauthorized access") == "auth"

    def test_timeout(self):
        from openclaw.agent.failover import classify_failover_reason
        assert classify_failover_reason("Request timed out") == "timeout"
        assert classify_failover_reason("deadline exceeded") == "timeout"

    def test_transient_http_as_timeout(self):
        """5xx HTTP codes are classified as timeout for retry purposes."""
        from openclaw.agent.failover import classify_failover_reason
        assert classify_failover_reason("500 Internal Server Error") == "timeout"
        assert classify_failover_reason("503 Service Unavailable") == "timeout"

    def test_billing(self):
        from openclaw.agent.failover import classify_failover_reason
        assert classify_failover_reason("payment required") == "billing"
        assert classify_failover_reason("insufficient credits") == "billing"

    def test_format(self):
        """Format errors are a distinct reason — NOT retryable."""
        from openclaw.agent.failover import classify_failover_reason
        assert classify_failover_reason("tool_use_id is required") == "format"
        assert classify_failover_reason("string should match pattern") == "format"
        assert classify_failover_reason("invalid request format") == "format"

    def test_context_overflow_separate(self):
        """Context overflow is detected by is_context_overflow_error, not classify_failover_reason."""
        from openclaw.agent.failover import classify_failover_reason, is_context_overflow_error
        # classify_failover_reason returns None for context overflow (not a FailoverReason)
        assert classify_failover_reason("context length exceeded") is None
        # But is_context_overflow_error detects it
        assert is_context_overflow_error("context length exceeded")
        assert is_context_overflow_error("maximum context length")
        assert is_context_overflow_error("request_too_large")
        assert is_context_overflow_error("prompt is too long")
        assert is_context_overflow_error("exceeds model context window")

    def test_image_errors_excluded(self):
        """Image dimension/size errors should NOT trigger failover."""
        from openclaw.agent.failover import classify_failover_reason
        assert classify_failover_reason(
            "image dimensions exceed max allowed size for many-image requests: 1024 pixels"
        ) is None

    def test_no_match_returns_none(self):
        from openclaw.agent.failover import classify_failover_reason
        assert classify_failover_reason("Something weird happened") is None

    def test_retryable_reasons(self):
        from openclaw.agent.failover import is_retryable_reason
        assert is_retryable_reason("rate_limit")
        assert is_retryable_reason("auth")
        assert is_retryable_reason("timeout")
        assert is_retryable_reason("unknown")
        assert not is_retryable_reason("billing")
        assert not is_retryable_reason("format")
        assert not is_retryable_reason(None)


class TestFallbackResolution:
    """Tests for building fallback candidate lists."""

    def test_no_fallbacks(self):
        from openclaw.agent.failover import resolve_fallback_candidates
        from openclaw.agent.models import ModelRef
        primary = ModelRef(provider="anthropic", model="claude-sonnet-4-20250514")
        candidates = resolve_fallback_candidates(primary, [])
        assert len(candidates) == 1
        assert candidates[0].key == "anthropic/claude-sonnet-4-20250514"

    def test_with_fallbacks(self):
        from openclaw.agent.failover import resolve_fallback_candidates
        from openclaw.agent.models import ModelRef
        primary = ModelRef(provider="anthropic", model="claude-sonnet-4-20250514")
        candidates = resolve_fallback_candidates(primary, [
            "openai/gpt-4o",
            "google/gemini-2.5-pro",
        ])
        assert len(candidates) == 3
        assert candidates[0].key == "anthropic/claude-sonnet-4-20250514"
        assert candidates[1].key == "openai/gpt-4o"
        assert candidates[2].key == "google/gemini-2.5-pro"

    def test_deduplicate_fallbacks(self):
        from openclaw.agent.failover import resolve_fallback_candidates
        from openclaw.agent.models import ModelRef
        primary = ModelRef(provider="anthropic", model="claude-sonnet-4-20250514")
        candidates = resolve_fallback_candidates(primary, [
            "anthropic/claude-sonnet-4-20250514",  # same as primary
            "openai/gpt-4o",
        ])
        assert len(candidates) == 2  # deduplicated


class TestRunWithFallback:
    """Tests for run_with_model_fallback."""

    @pytest.mark.asyncio
    async def test_success_on_first(self):
        from openclaw.agent.failover import run_with_model_fallback
        from openclaw.agent.models import LLMProvider

        async def run_fn(provider, model):
            return "success"

        result = await run_with_model_fallback(
            llm=LLMProvider(),
            primary_model="anthropic/claude-sonnet-4-20250514",
            run_fn=run_fn,
        )
        assert result.success
        assert result.result == "success"
        assert len(result.attempts) == 0

    @pytest.mark.asyncio
    async def test_fallback_on_failure(self):
        from openclaw.agent.failover import run_with_model_fallback
        from openclaw.agent.models import LLMProvider

        call_count = 0

        async def run_fn(provider, model):
            nonlocal call_count
            call_count += 1
            if provider == "anthropic":
                raise Exception("429 rate limit exceeded")
            return "fallback_success"

        result = await run_with_model_fallback(
            llm=LLMProvider(),
            primary_model="anthropic/claude-sonnet-4-20250514",
            fallback_models=["openai/gpt-4o"],
            run_fn=run_fn,
        )
        assert result.success
        assert result.result == "fallback_success"
        assert result.provider == "openai"
        assert len(result.attempts) >= 1

    @pytest.mark.asyncio
    async def test_all_fail_raises(self):
        """When all candidates fail, AllModelsFailedError is raised (matches reference)."""
        from openclaw.agent.failover import run_with_model_fallback, AllModelsFailedError
        from openclaw.agent.models import LLMProvider

        async def run_fn(provider, model):
            raise Exception("503 Service Unavailable")

        with pytest.raises(AllModelsFailedError) as exc_info:
            await run_with_model_fallback(
                llm=LLMProvider(),
                primary_model="anthropic/claude-opus-4-6",
                fallback_models=["openai/gpt-4o"],
                run_fn=run_fn,
            )
        assert len(exc_info.value.attempts) >= 2
        assert "All models failed" in str(exc_info.value)


# =============================================================================
# AGENT RUNTIME TESTS
# =============================================================================


class TestAgentRuntime:
    """Tests for the agent runtime (with mocked LLM)."""

    def _mock_llm(self):
        """Create a mock LLM provider."""
        from openclaw.agent.models import LLMProvider, LLMResponse, ModelRef

        llm = LLMProvider()

        # Mock the complete method
        async def mock_complete(messages, *, model=None, tools=None, max_tokens=16384, temperature=0.0, stream=False, **kwargs):
            return LLMResponse(
                text="Hello! I'm here to help.",
                tool_calls=[],
                finish_reason="stop",
                usage={"input": 100, "output": 50, "total": 150},
                model="claude-sonnet-4-20250514",
                provider="anthropic",
                duration_ms=500,
            )

        llm.complete = mock_complete
        return llm

    @pytest.mark.asyncio
    async def test_basic_run(self):
        from openclaw.agent.runtime import AgentRuntime
        with tempfile.TemporaryDirectory() as tmpdir:
            sessions_dir = os.path.join(tmpdir, "sessions")
            workspace_dir = os.path.join(tmpdir, "workspace")

            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": sessions_dir}):
                runtime = AgentRuntime(
                    llm=self._mock_llm(),
                    workspace_dir=workspace_dir,
                )

                result = await runtime.run(
                    message="Hello!",
                    session_key="agent:main:webchat:direct:test",
                )

                assert result.text == "Hello! I'm here to help."
                assert not result.aborted
                assert result.error is None
                assert result.meta.session_id

    @pytest.mark.asyncio
    async def test_run_creates_session(self):
        from openclaw.agent.runtime import AgentRuntime
        from openclaw.session.manager import SessionManager
        with tempfile.TemporaryDirectory() as tmpdir:
            sessions_dir = os.path.join(tmpdir, "sessions")
            workspace_dir = os.path.join(tmpdir, "workspace")

            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": sessions_dir}):
                runtime = AgentRuntime(
                    llm=self._mock_llm(),
                    workspace_dir=workspace_dir,
                )
                key = "agent:main:webchat:direct:auto-create"
                await runtime.run(message="Hi", session_key=key)

                # Session should exist now
                mgr = SessionManager()
                entry = mgr.load_session(key)
                assert entry is not None
                assert entry.session_id

    @pytest.mark.asyncio
    async def test_run_persists_messages(self):
        from openclaw.agent.runtime import AgentRuntime
        from openclaw.session.manager import SessionManager
        with tempfile.TemporaryDirectory() as tmpdir:
            sessions_dir = os.path.join(tmpdir, "sessions")
            workspace_dir = os.path.join(tmpdir, "workspace")

            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": sessions_dir}):
                runtime = AgentRuntime(
                    llm=self._mock_llm(),
                    workspace_dir=workspace_dir,
                )
                key = "agent:main:webchat:direct:persist"
                await runtime.run(message="Hello!", session_key=key)

                mgr = SessionManager()
                messages = mgr.load_messages(key)
                # Should have user message + assistant response
                assert len(messages) >= 2
                assert any(m.role == "user" and m.content == "Hello!" for m in messages)
                assert any(m.role == "assistant" for m in messages)

    @pytest.mark.asyncio
    async def test_run_with_tool_call(self):
        from openclaw.agent.models import LLMProvider, LLMResponse
        from openclaw.agent.runtime import AgentRuntime
        with tempfile.TemporaryDirectory() as tmpdir:
            sessions_dir = os.path.join(tmpdir, "sessions")
            workspace_dir = os.path.join(tmpdir, "workspace")

            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": sessions_dir}):
                llm = LLMProvider()
                call_idx = 0

                async def mock_complete(messages, *, model=None, tools=None, max_tokens=16384, temperature=0.0, stream=False, **kwargs):
                    nonlocal call_idx
                    call_idx += 1
                    if call_idx == 1:
                        # First call: return a tool call
                        return LLMResponse(
                            text="Let me check that.",
                            tool_calls=[{
                                "id": "tc_001",
                                "type": "function",
                                "function": {
                                    "name": "get_time",
                                    "arguments": "{}",
                                },
                            }],
                            finish_reason="tool_calls",
                            usage={"input": 100, "output": 50, "total": 150},
                        )
                    else:
                        # Second call: final response
                        return LLMResponse(
                            text="The current time is 12:00.",
                            tool_calls=[],
                            finish_reason="stop",
                            usage={"input": 200, "output": 60, "total": 260},
                        )

                llm.complete = mock_complete

                runtime = AgentRuntime(
                    llm=llm,
                    workspace_dir=workspace_dir,
                )

                # Register a tool
                runtime.register_tool(
                    name="get_time",
                    description="Get the current time",
                    parameters={"type": "object", "properties": {}},
                    handler=lambda: "12:00 PM",
                )

                result = await runtime.run(
                    message="What time is it?",
                    session_key="agent:main:webchat:direct:tool-test",
                )

                assert "12:00" in result.text
                assert not result.aborted

    @pytest.mark.asyncio
    async def test_tool_registration(self):
        from openclaw.agent.runtime import AgentRuntime
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                runtime = AgentRuntime(
                    llm=self._mock_llm(),
                    workspace_dir=tmpdir,
                )
                runtime.register_tool(
                    name="test_tool",
                    description="A test tool",
                    parameters={"type": "object", "properties": {"arg": {"type": "string"}}},
                    handler=lambda arg="": f"result: {arg}",
                )
                assert len(runtime._tools) == 1
                assert runtime._tools[0]["function"]["name"] == "test_tool"
                assert "test_tool" in runtime._tool_handlers

    @pytest.mark.asyncio
    async def test_execute_unknown_tool(self):
        from openclaw.agent.runtime import AgentRuntime
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                runtime = AgentRuntime(
                    llm=self._mock_llm(),
                    workspace_dir=tmpdir,
                )
                result = await runtime._execute_tool("nonexistent", "{}")
                assert "Unknown tool" in result

    @pytest.mark.asyncio
    async def test_execute_tool_bad_args(self):
        from openclaw.agent.runtime import AgentRuntime
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"OPENCLAW_SESSIONS_DIR": tmpdir}):
                runtime = AgentRuntime(
                    llm=self._mock_llm(),
                    workspace_dir=tmpdir,
                )
                runtime.register_tool(
                    "test", "test", {"type": "object"}, lambda: "ok",
                )
                result = await runtime._execute_tool("test", "not valid json {{")
                assert "Invalid arguments" in result


# =============================================================================
# TOOL-RESULT PAIRING REPAIR TESTS (Fix #7)
# =============================================================================


class TestToolResultPairingRepair:
    """Tests for repair_tool_use_result_pairing."""

    def test_no_orphans(self):
        from openclaw.agent.compaction import repair_tool_use_result_pairing
        from openclaw.session.store import TranscriptMessage
        messages = [
            TranscriptMessage(
                role="assistant", content="Let me check.",
                tool_calls=[{"id": "tc1", "type": "function", "function": {"name": "test", "arguments": "{}"}}],
            ),
            TranscriptMessage(role="tool", content="result", tool_call_id="tc1", name="test"),
            TranscriptMessage(role="assistant", content="Done."),
        ]
        repaired = repair_tool_use_result_pairing(messages)
        assert len(repaired) == 3

    def test_drops_orphaned_tool_result(self):
        """Tool results without a matching tool_call are dropped."""
        from openclaw.agent.compaction import repair_tool_use_result_pairing
        from openclaw.session.store import TranscriptMessage
        messages = [
            # Orphaned tool result — no assistant message with tool_calls has tc1
            TranscriptMessage(role="tool", content="orphan result", tool_call_id="tc1", name="test"),
            TranscriptMessage(role="user", content="Hello"),
        ]
        repaired = repair_tool_use_result_pairing(messages)
        assert len(repaired) == 1
        assert repaired[0].role == "user"

    def test_injects_placeholder_for_missing_result(self):
        """Tool calls without results get placeholder results injected."""
        from openclaw.agent.compaction import repair_tool_use_result_pairing
        from openclaw.session.store import TranscriptMessage
        messages = [
            TranscriptMessage(
                role="assistant", content="Checking...",
                tool_calls=[{"id": "tc1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
            ),
            # No tool result for tc1!
            TranscriptMessage(role="user", content="Next message"),
        ]
        repaired = repair_tool_use_result_pairing(messages)
        assert len(repaired) == 3  # assistant + placeholder + user
        placeholder = repaired[1]
        assert placeholder.role == "tool"
        assert placeholder.tool_call_id == "tc1"
        assert "omitted during compaction" in placeholder.content

    def test_empty_messages(self):
        from openclaw.agent.compaction import repair_tool_use_result_pairing
        assert repair_tool_use_result_pairing([]) == []


# =============================================================================
# CONTEXT OVERFLOW DETECTION TESTS (Fix #5)
# =============================================================================


class TestContextOverflowDetection:
    """Tests for precise context overflow detection."""

    def test_specific_patterns(self):
        from openclaw.agent.failover import is_context_overflow_error
        assert is_context_overflow_error("request_too_large")
        assert is_context_overflow_error("request exceeds the maximum size")
        assert is_context_overflow_error("context length exceeded")
        assert is_context_overflow_error("maximum context length")
        assert is_context_overflow_error("prompt is too long")
        assert is_context_overflow_error("exceeds model context window")
        assert is_context_overflow_error("context overflow: 150K tokens > 100K limit")
        assert is_context_overflow_error("413 request too large")

    def test_negative_cases(self):
        from openclaw.agent.failover import is_context_overflow_error
        assert not is_context_overflow_error("")
        assert not is_context_overflow_error(None)
        assert not is_context_overflow_error("rate limit exceeded")
        assert not is_context_overflow_error("something else")

    def test_likely_context_overflow(self):
        from openclaw.agent.failover import is_likely_context_overflow_error
        assert is_likely_context_overflow_error("context window exceeded maximum tokens")
        assert is_likely_context_overflow_error("request too large for model")
        # Rate limit should NOT be classified as context overflow
        assert not is_likely_context_overflow_error("rate limit exceeded")
        assert not is_likely_context_overflow_error(None)
