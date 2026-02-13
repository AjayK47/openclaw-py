"""Tests for Phase 12 and Phase 13 features.

Covers:
  Phase 13:
    - Hook/extension framework (internal hooks, plugin hooks, HookRunner)
    - Session memory ingestion
    - Plugin manifest, registry, API
    - Skill marketplace
    - Hook loader, bundled hooks

  Phase 12:
    - MS Teams channel (normalization, channel logic)
    - Multi-account support
    - Telegram webhook mode
    - Streaming/chunked delivery pipeline
    - Rate limiting / retry-with-backoff
    - Channel directory
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ============================================================================
# PHASE 13 — HOOKS
# ============================================================================

class TestInternalHooks:
    """Tests for the internal hook system."""

    def test_register_and_trigger(self):
        from openclaw.hooks.types import InternalHookEvent
        from openclaw.hooks.registry import (
            register_internal_hook,
            trigger_internal_hook,
            clear_internal_hooks,
        )

        clear_internal_hooks()
        calls = []

        async def handler(event: InternalHookEvent):
            calls.append(event.event_key)

        register_internal_hook("command:new", handler)
        event = InternalHookEvent(type="command", action="new", session_key="s1")

        asyncio.get_event_loop().run_until_complete(trigger_internal_hook(event))
        assert "command:new" in calls
        clear_internal_hooks()

    def test_type_handler_receives_all_actions(self):
        from openclaw.hooks.types import InternalHookEvent
        from openclaw.hooks.registry import (
            register_internal_hook,
            trigger_internal_hook,
            clear_internal_hooks,
        )

        clear_internal_hooks()
        calls = []

        async def handler(event: InternalHookEvent):
            calls.append(event.action)

        register_internal_hook("command", handler)

        for action in ["new", "reset", "stop"]:
            event = InternalHookEvent(type="command", action=action)
            asyncio.get_event_loop().run_until_complete(trigger_internal_hook(event))

        assert "new" in calls
        assert "reset" in calls
        assert "stop" in calls
        clear_internal_hooks()

    def test_unregister_hook(self):
        from openclaw.hooks.types import InternalHookEvent
        from openclaw.hooks.registry import (
            register_internal_hook,
            unregister_internal_hook,
            trigger_internal_hook,
            clear_internal_hooks,
        )

        clear_internal_hooks()
        calls = []

        async def handler(event: InternalHookEvent):
            calls.append(1)

        register_internal_hook("test:event", handler)
        unregister_internal_hook("test:event", handler)

        event = InternalHookEvent(type="test", action="event")
        asyncio.get_event_loop().run_until_complete(trigger_internal_hook(event))
        assert len(calls) == 0
        clear_internal_hooks()

    def test_hook_event_key_property(self):
        from openclaw.hooks.types import InternalHookEvent

        event = InternalHookEvent(type="session", action="start")
        assert event.event_key == "session:start"

    def test_no_handlers_does_not_error(self):
        from openclaw.hooks.types import InternalHookEvent
        from openclaw.hooks.registry import trigger_internal_hook, clear_internal_hooks

        clear_internal_hooks()
        event = InternalHookEvent(type="nonexistent", action="event")
        asyncio.get_event_loop().run_until_complete(trigger_internal_hook(event))


class TestHookRunner:
    """Tests for the plugin HookRunner."""

    def test_register_and_run_void(self):
        from openclaw.hooks.registry import HookRunner
        from openclaw.hooks.types import PluginHookRegistration

        runner = HookRunner()
        calls = []

        async def handler(data, ctx):
            calls.append(data.get("key"))

        reg = PluginHookRegistration(
            plugin_id="test-plugin",
            hook_name="gateway_start",
            handler=handler,
        )
        runner.register(reg)

        asyncio.get_event_loop().run_until_complete(
            runner.run_void("gateway_start", {"key": "value"})
        )
        assert calls == ["value"]

    def test_run_modifying_hook(self):
        from openclaw.hooks.registry import HookRunner
        from openclaw.hooks.types import PluginHookRegistration

        runner = HookRunner()

        async def handler(data, ctx):
            return {**data, "modified": True}

        reg = PluginHookRegistration(
            plugin_id="test",
            hook_name="before_agent_start",
            handler=handler,
            priority=50,
        )
        runner.register(reg)

        result = asyncio.get_event_loop().run_until_complete(
            runner.run_modifying("before_agent_start", {"original": True})
        )
        assert result["original"] is True
        assert result["modified"] is True

    def test_priority_ordering(self):
        from openclaw.hooks.registry import HookRunner
        from openclaw.hooks.types import PluginHookRegistration

        runner = HookRunner()
        order = []

        async def handler_a(data, ctx):
            order.append("a")
            return data

        async def handler_b(data, ctx):
            order.append("b")
            return data

        runner.register(PluginHookRegistration(
            plugin_id="a", hook_name="test", handler=handler_a, priority=200,
        ))
        runner.register(PluginHookRegistration(
            plugin_id="b", hook_name="test", handler=handler_b, priority=50,
        ))

        asyncio.get_event_loop().run_until_complete(
            runner.run_modifying("test", {})
        )
        assert order == ["b", "a"]  # Lower priority runs first

    def test_has_hooks(self):
        from openclaw.hooks.registry import HookRunner
        from openclaw.hooks.types import PluginHookRegistration

        runner = HookRunner()
        assert not runner.has_hooks("gateway_start")

        async def handler(data, ctx):
            pass

        runner.register(PluginHookRegistration(
            plugin_id="test", hook_name="gateway_start", handler=handler,
        ))
        assert runner.has_hooks("gateway_start")

    def test_unregister_by_plugin(self):
        from openclaw.hooks.registry import HookRunner
        from openclaw.hooks.types import PluginHookRegistration

        runner = HookRunner()

        async def handler(data, ctx):
            pass

        runner.register(PluginHookRegistration(
            plugin_id="test", hook_name="gateway_start", handler=handler,
        ))
        assert runner.has_hooks("gateway_start")

        removed = runner.unregister("test")
        assert removed == 1
        assert not runner.has_hooks("gateway_start")

    def test_get_hook_runner_singleton(self):
        from openclaw.hooks.registry import get_hook_runner, reset_hook_runner

        reset_hook_runner()
        runner1 = get_hook_runner()
        runner2 = get_hook_runner()
        assert runner1 is runner2
        reset_hook_runner()


# ============================================================================
# PHASE 13 — SESSION MEMORY
# ============================================================================

class TestSessionMemoryHook:
    """Tests for the session memory hook."""

    def test_register_session_memory_hook(self):
        from openclaw.hooks.registry import clear_internal_hooks
        from openclaw.hooks.bundled.session_memory import register_session_memory_hook

        clear_internal_hooks()
        register_session_memory_hook()
        # Should not error
        clear_internal_hooks()

    def test_generate_slug(self):
        from openclaw.hooks.bundled.session_memory import _generate_slug

        lines = ["**User**: How do I write a Python function"]
        slug = _generate_slug(lines)
        assert "How" in slug or "Python" in slug

    def test_generate_slug_no_user_message(self):
        from openclaw.hooks.bundled.session_memory import _generate_slug

        lines = ["**Assistant**: Here's the code"]
        slug = _generate_slug(lines)
        assert "session-" in slug


class TestCommandLoggerHook:
    """Tests for the command logger hook."""

    def test_register_and_log(self):
        from openclaw.hooks.registry import clear_internal_hooks
        from openclaw.hooks.bundled.command_logger import (
            register_command_logger_hook,
            command_logger_handler,
            get_command_log,
            clear_command_log,
        )
        from openclaw.hooks.types import InternalHookEvent

        clear_internal_hooks()
        clear_command_log()
        register_command_logger_hook()

        event = InternalHookEvent(
            type="command", action="new", session_key="s1",
            messages=["hello"],
        )
        asyncio.get_event_loop().run_until_complete(command_logger_handler(event))

        log = get_command_log()
        assert len(log) == 1
        assert log[0]["action"] == "new"
        clear_command_log()
        clear_internal_hooks()


# ============================================================================
# PHASE 13 — MEMORY INDEX MANAGER
# ============================================================================

class TestMemoryIndexManager:
    """Tests for the memory index manager."""

    def test_create_manager(self):
        from openclaw.memory.manager import MemoryIndexManager

        with tempfile.TemporaryDirectory() as tmpdir:
            mgr = MemoryIndexManager(tmpdir)
            assert mgr.total_chunks == 0
            assert mgr.total_files == 0

    def test_sync_indexes_md_files(self):
        from openclaw.memory.manager import MemoryIndexManager

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create a test file
            with open(os.path.join(tmpdir, "test.md"), "w") as f:
                f.write("---\ntitle: test\n---\n# Test\n\nHello world content")

            mgr = MemoryIndexManager(tmpdir)
            updated = asyncio.get_event_loop().run_until_complete(mgr.sync())
            assert updated == 1
            assert mgr.total_files == 1
            assert mgr.total_chunks >= 1

    def test_search_finds_content(self):
        from openclaw.memory.manager import MemoryIndexManager

        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "python.md"), "w") as f:
                f.write("# Python\n\nPython is a programming language.\n\ndef hello(): pass")

            mgr = MemoryIndexManager(tmpdir, chunk_size=200)
            asyncio.get_event_loop().run_until_complete(mgr.sync())

            result = asyncio.get_event_loop().run_until_complete(
                mgr.search("programming language")
            )
            assert result.total_hits > 0
            assert any("programming" in c.content.lower() for c in result.chunks)

    def test_sync_detects_changes(self):
        from openclaw.memory.manager import MemoryIndexManager

        with tempfile.TemporaryDirectory() as tmpdir:
            filepath = os.path.join(tmpdir, "test.md")
            with open(filepath, "w") as f:
                f.write("# Original")

            mgr = MemoryIndexManager(tmpdir)
            asyncio.get_event_loop().run_until_complete(mgr.sync())

            # No changes
            updated = asyncio.get_event_loop().run_until_complete(mgr.sync())
            assert updated == 0

            # Modify file
            with open(filepath, "w") as f:
                f.write("# Modified content")
            updated = asyncio.get_event_loop().run_until_complete(mgr.sync())
            assert updated == 1

    def test_stats(self):
        from openclaw.memory.manager import MemoryIndexManager

        with tempfile.TemporaryDirectory() as tmpdir:
            mgr = MemoryIndexManager(tmpdir)
            stats = mgr.stats()
            assert "total_chunks" in stats
            assert "total_files" in stats
            assert stats["memory_dir"] == tmpdir


# ============================================================================
# PHASE 13 — PLUGIN SYSTEM
# ============================================================================

class TestPluginManifest:
    """Tests for plugin manifest loading."""

    def test_load_json_manifest(self):
        from openclaw.plugins.manifest import load_plugin_manifest, save_plugin_manifest, PluginManifest

        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = PluginManifest(
                id="test-plugin",
                name="Test Plugin",
                description="A test plugin",
                channels=["test"],
            )
            save_plugin_manifest(manifest, tmpdir)

            loaded = load_plugin_manifest(tmpdir)
            assert loaded is not None
            assert loaded.id == "test-plugin"
            assert loaded.name == "Test Plugin"
            assert loaded.channels == ["test"]

    def test_load_missing_manifest(self):
        from openclaw.plugins.manifest import load_plugin_manifest

        with tempfile.TemporaryDirectory() as tmpdir:
            assert load_plugin_manifest(tmpdir) is None

    def test_load_invalid_manifest(self):
        from openclaw.plugins.manifest import load_plugin_manifest

        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "openclaw.plugin.json")
            with open(path, "w") as f:
                f.write("{}")  # Missing 'id'

            assert load_plugin_manifest(tmpdir) is None


class TestPluginRegistry:
    """Tests for the plugin registry."""

    def test_create_registry(self):
        from openclaw.plugins.registry import PluginRegistry

        reg = PluginRegistry()
        assert reg.list_plugins() == []

    def test_load_plugin_with_manifest(self):
        from openclaw.plugins.registry import PluginRegistry
        from openclaw.plugins.manifest import PluginManifest, save_plugin_manifest

        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = PluginManifest(id="myplug", name="My Plugin")
            save_plugin_manifest(manifest, tmpdir)

            # Create a simple plugin module
            with open(os.path.join(tmpdir, "plugin.py"), "w") as f:
                f.write("def register(api): api.register_hook('gateway_start', lambda e: None)\n")

            reg = PluginRegistry()
            loaded = reg.load_plugin(tmpdir)
            assert loaded.manifest.id == "myplug"
            assert loaded.enabled  # No errors

    def test_plugin_lifecycle(self):
        from openclaw.plugins.registry import PluginRegistry
        from openclaw.plugins.manifest import PluginManifest, save_plugin_manifest

        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = PluginManifest(id="lifecycle-test")
            save_plugin_manifest(manifest, tmpdir)
            with open(os.path.join(tmpdir, "plugin.py"), "w") as f:
                f.write("def register(api): pass\n")

            reg = PluginRegistry()
            reg.load_plugin(tmpdir)
            assert reg.get_plugin("lifecycle-test") is not None

            reg.disable_plugin("lifecycle-test")
            assert not reg.get_plugin("lifecycle-test").enabled

            reg.enable_plugin("lifecycle-test")
            assert reg.get_plugin("lifecycle-test").enabled

            reg.unload_plugin("lifecycle-test")
            assert reg.get_plugin("lifecycle-test") is None

    def test_singleton(self):
        from openclaw.plugins.registry import get_plugin_registry, reset_plugin_registry

        reset_plugin_registry()
        r1 = get_plugin_registry()
        r2 = get_plugin_registry()
        assert r1 is r2
        reset_plugin_registry()


class TestPluginApi:
    """Tests for the plugin API."""

    def test_register_hook(self):
        from openclaw.plugins.api import PluginApi
        from openclaw.hooks.registry import clear_internal_hooks

        clear_internal_hooks()
        api = PluginApi("test-plugin")

        async def handler(event):
            pass

        api.register_hook("command:new", handler)
        assert "command:new" in api._registered_hooks
        clear_internal_hooks()

    def test_register_multiple_hooks(self):
        from openclaw.plugins.api import PluginApi
        from openclaw.hooks.registry import clear_internal_hooks

        clear_internal_hooks()
        api = PluginApi("test")

        async def handler(event):
            pass

        api.register_hook(["command:new", "session:start"], handler)
        assert len(api._registered_hooks) == 2
        clear_internal_hooks()

    def test_register_route(self):
        from openclaw.plugins.api import PluginApi
        from openclaw.plugins.registry import reset_plugin_registry

        reset_plugin_registry()
        api = PluginApi("test")

        async def handler():
            return {"ok": True}

        api.register_route("POST", "/webhook", handler, description="Webhook endpoint")
        assert len(api._registered_routes) == 1
        assert api._registered_routes[0]["method"] == "POST"
        reset_plugin_registry()

    def test_summary(self):
        from openclaw.plugins.api import PluginApi

        api = PluginApi("summary-test")
        s = api.summary()
        assert s["plugin_id"] == "summary-test"
        assert "hooks" in s
        assert "channels" in s
        assert "tools" in s
        assert "routes" in s


# ============================================================================
# PHASE 13 — SKILL MARKETPLACE
# ============================================================================

class TestSkillMarketplace:
    """Tests for the skill marketplace."""

    def test_create_marketplace(self):
        from openclaw.skills.marketplace import SkillMarketplace

        with tempfile.TemporaryDirectory() as tmpdir:
            mp = SkillMarketplace(tmpdir)
            assert mp.status()["installed_count"] == 0

    def test_install_from_local(self):
        from openclaw.skills.marketplace import SkillMarketplace

        with tempfile.TemporaryDirectory() as tmpdir:
            skills_dir = os.path.join(tmpdir, "skills")
            source_dir = os.path.join(tmpdir, "source_skill")
            os.makedirs(source_dir)

            # Create a SKILL.md
            with open(os.path.join(source_dir, "SKILL.md"), "w") as f:
                f.write("---\nname: test-skill\ndescription: A test skill\n---\n# Test\n")

            mp = SkillMarketplace(skills_dir)
            pkg = mp.install_from_local(source_dir, "test-skill")
            assert pkg is not None
            assert pkg.installed
            assert mp.is_installed("test-skill")

    def test_uninstall(self):
        from openclaw.skills.marketplace import SkillMarketplace

        with tempfile.TemporaryDirectory() as tmpdir:
            skills_dir = os.path.join(tmpdir, "skills")
            source_dir = os.path.join(tmpdir, "source")
            os.makedirs(source_dir)
            with open(os.path.join(source_dir, "SKILL.md"), "w") as f:
                f.write("---\nname: rm-test\n---\n")

            mp = SkillMarketplace(skills_dir)
            mp.install_from_local(source_dir, "rm-test")
            assert mp.is_installed("rm-test")

            mp.uninstall("rm-test")
            assert not mp.is_installed("rm-test")

    def test_search_catalog(self):
        from openclaw.skills.marketplace import SkillMarketplace

        with tempfile.TemporaryDirectory() as tmpdir:
            mp = SkillMarketplace(tmpdir)
            mp.refresh_catalog([
                {"name": "web-search", "description": "Search the web", "tags": ["web", "search"]},
                {"name": "code-review", "description": "Review code", "tags": ["code"]},
            ])

            results = mp.search("web")
            assert len(results) == 1
            assert results[0].name == "web-search"

    def test_scan_installed_skills(self):
        from openclaw.skills.marketplace import SkillMarketplace

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create a skill directory
            skill_dir = os.path.join(tmpdir, "my-skill")
            os.makedirs(skill_dir)
            with open(os.path.join(skill_dir, "SKILL.md"), "w") as f:
                f.write("---\ndescription: My cool skill\n---\n# My Skill\n")

            mp = SkillMarketplace(tmpdir)
            count = mp.refresh_catalog()
            assert count >= 1


# ============================================================================
# PHASE 12 — MS TEAMS
# ============================================================================

class TestMSTeamsNormalize:
    """Tests for MS Teams message normalization."""

    def test_normalize_basic_message(self):
        from openclaw.channels.msteams.normalize import normalize_teams_activity

        activity = {
            "type": "message",
            "text": "Hello bot",
            "from": {"id": "user1", "name": "John"},
            "conversation": {"id": "conv1", "conversationType": "personal"},
            "id": "msg1",
        }

        msg = normalize_teams_activity(activity)
        assert msg is not None
        assert msg.body == "Hello bot"
        assert msg.sender_id == "user1"
        assert msg.sender_name == "John"
        assert msg.channel == "msteams"

    def test_normalize_strips_bot_mention(self):
        from openclaw.channels.msteams.normalize import normalize_teams_activity

        activity = {
            "type": "message",
            "text": "<at>Bot</at> what is Python?",
            "from": {"id": "user1", "name": "John"},
            "conversation": {"id": "conv1", "conversationType": "channel"},
            "entities": [{
                "type": "mention",
                "mentioned": {"id": "bot1"},
                "text": "<at>Bot</at>",
            }],
            "id": "msg2",
        }

        msg = normalize_teams_activity(activity, bot_id="bot1")
        assert msg is not None
        assert "what is Python?" in msg.body
        assert "<at>Bot</at>" not in msg.body

    def test_normalize_ignores_non_message(self):
        from openclaw.channels.msteams.normalize import normalize_teams_activity

        activity = {"type": "typing", "from": {"id": "user1"}}
        assert normalize_teams_activity(activity) is None

    def test_normalize_allow_from(self):
        from openclaw.channels.msteams.normalize import normalize_teams_activity

        activity = {
            "type": "message",
            "text": "Hello",
            "from": {"id": "blocked_user", "name": "Blocked"},
            "conversation": {"id": "conv1", "conversationType": "personal"},
        }

        msg = normalize_teams_activity(activity, allow_from=["allowed_user"])
        assert msg is None

    def test_normalize_channel_type(self):
        from openclaw.channels.msteams.normalize import normalize_teams_activity
        from openclaw.channels.base import ChatType

        activity = {
            "type": "message",
            "text": "Hello channel",
            "from": {"id": "user1", "name": "User"},
            "conversation": {"id": "19:channel1", "conversationType": "channel", "name": "General"},
        }

        msg = normalize_teams_activity(activity)
        assert msg is not None
        assert msg.chat_type == ChatType.CHANNEL
        assert msg.group_subject == "General"

    def test_normalize_skips_self_messages(self):
        from openclaw.channels.msteams.normalize import normalize_teams_activity

        activity = {
            "type": "message",
            "text": "My own message",
            "from": {"id": "bot1", "name": "Bot"},
            "conversation": {"id": "conv1", "conversationType": "personal"},
        }

        msg = normalize_teams_activity(activity, bot_id="bot1")
        assert msg is None


class TestMSTeamsChannel:
    """Tests for the MS Teams channel."""

    def test_channel_properties(self):
        from openclaw.channels.msteams.channel import MSTeamsChannel
        from openclaw.channels.base import ChatType

        config = MagicMock()
        config.app_id = "test-app-id"
        config.app_password = "test-password"
        config.enabled = True
        config.webhook_port = 3978
        config.webhook_path = "/api/messages"
        config.allow_from = []

        ch = MSTeamsChannel(config)
        assert ch.id == "msteams"
        assert ch.meta.label == "Microsoft Teams"
        assert ChatType.DIRECT in ch.capabilities.chat_types
        assert ch.capabilities.threads is True
        assert ch.is_configured()
        assert ch.is_enabled()

    def test_channel_not_configured(self):
        from openclaw.channels.msteams.channel import MSTeamsChannel

        config = MagicMock()
        config.app_id = ""
        config.app_password = ""
        config.enabled = False

        ch = MSTeamsChannel(config)
        assert not ch.is_configured()
        assert not ch.is_enabled()


class TestMSTeamsConfig:
    """Tests for MS Teams config schema."""

    def test_msteams_config_defaults(self):
        from openclaw.config.schema import MSTeamsConfig

        cfg = MSTeamsConfig()
        assert not cfg.enabled
        assert cfg.app_id == ""
        assert cfg.webhook_port == 3978
        assert cfg.webhook_path == "/api/messages"

    def test_channels_config_includes_msteams(self):
        from openclaw.config.schema import ChannelsConfig

        cfg = ChannelsConfig()
        assert hasattr(cfg, "msteams")
        assert cfg.msteams.webhook_port == 3978


# ============================================================================
# PHASE 12 — MULTI-ACCOUNT SUPPORT
# ============================================================================

class TestMultiAccountManager:
    """Tests for multi-account channel support."""

    def test_create_manager(self):
        from openclaw.channels.multi_account import MultiAccountManager

        mgr = MultiAccountManager()
        assert mgr.list_all_accounts() == []

    def test_add_and_list_accounts(self):
        from openclaw.channels.multi_account import MultiAccountManager

        mgr = MultiAccountManager()
        mgr.add_account("telegram", "bot1", label="Main Bot")
        mgr.add_account("telegram", "bot2", label="Secondary Bot")

        accounts = mgr.list_accounts("telegram")
        assert len(accounts) == 2
        assert accounts[0].account_id == "bot1"
        assert accounts[1].account_id == "bot2"

    def test_get_default_account(self):
        from openclaw.channels.multi_account import MultiAccountManager

        mgr = MultiAccountManager()
        mgr.add_account("telegram", "bot1", enabled=False)
        mgr.add_account("telegram", "bot2", enabled=True)

        default = mgr.get_default_account("telegram")
        assert default is not None
        assert default.account_id == "bot2"

    def test_remove_account(self):
        from openclaw.channels.multi_account import MultiAccountManager

        mgr = MultiAccountManager()
        mgr.add_account("telegram", "bot1")
        assert mgr.remove_account("telegram", "bot1")
        assert mgr.list_accounts("telegram") == []

    def test_start_account(self):
        from openclaw.channels.multi_account import MultiAccountManager

        mgr = MultiAccountManager()
        started = []

        async def start_fn(entry, on_msg):
            started.append(entry.account_id)

        mgr.register_channel("telegram", start_account_fn=start_fn)
        mgr.add_account("telegram", "bot1")

        asyncio.get_event_loop().run_until_complete(
            mgr.start_account("telegram", "bot1")
        )
        assert "bot1" in started

    def test_stop_account(self):
        from openclaw.channels.multi_account import MultiAccountManager, ChannelState

        mgr = MultiAccountManager()
        stopped = []

        async def start_fn(entry, on_msg):
            pass

        async def stop_fn(entry):
            stopped.append(entry.account_id)

        mgr.register_channel("telegram", start_account_fn=start_fn, stop_account_fn=stop_fn)
        mgr.add_account("telegram", "bot1")
        asyncio.get_event_loop().run_until_complete(mgr.start_account("telegram", "bot1"))
        asyncio.get_event_loop().run_until_complete(mgr.stop_account("telegram", "bot1"))
        assert "bot1" in stopped

    def test_get_status(self):
        from openclaw.channels.multi_account import MultiAccountManager

        mgr = MultiAccountManager()
        mgr.add_account("telegram", "bot1", label="Main")
        status = mgr.get_status("telegram")
        assert len(status) == 1
        assert status[0]["account_id"] == "bot1"
        assert status[0]["label"] == "Main"

    def test_summary(self):
        from openclaw.channels.multi_account import MultiAccountManager

        mgr = MultiAccountManager()
        mgr.add_account("telegram", "bot1")
        mgr.add_account("discord", "dc1")
        s = mgr.summary()
        assert "telegram" in s
        assert "discord" in s

    def test_singleton(self):
        from openclaw.channels.multi_account import (
            get_multi_account_manager,
            reset_multi_account_manager,
        )

        reset_multi_account_manager()
        m1 = get_multi_account_manager()
        m2 = get_multi_account_manager()
        assert m1 is m2
        reset_multi_account_manager()


# ============================================================================
# PHASE 12 — TELEGRAM WEBHOOK
# ============================================================================

class TestTelegramWebhook:
    """Tests for Telegram webhook mode."""

    def test_webhook_config_fields(self):
        from openclaw.config.schema import TelegramConfig

        cfg = TelegramConfig(
            enabled=True,
            token="test:token",
            webhook_url="https://example.com",
            webhook_port=8443,
            webhook_secret="secret123",
        )
        assert cfg.webhook_url == "https://example.com"
        assert cfg.webhook_port == 8443
        assert cfg.webhook_secret == "secret123"

    def test_webhook_server_creation(self):
        from openclaw.channels.telegram.webhook import TelegramWebhookServer

        bot = MagicMock()
        dp = MagicMock()

        server = TelegramWebhookServer(
            bot, dp,
            webhook_url="https://example.com",
            webhook_port=8443,
            webhook_path="/webhook/telegram",
        )
        assert server._webhook_url == "https://example.com"
        assert server._webhook_port == 8443

    def test_setup_returns_none_without_url(self):
        from openclaw.channels.telegram.webhook import setup_telegram_webhook

        config = MagicMock()
        config.webhook_url = ""

        result = asyncio.get_event_loop().run_until_complete(
            setup_telegram_webhook(MagicMock(), MagicMock(), config)
        )
        assert result is None


# ============================================================================
# PHASE 12 — STREAMING / CHUNKED DELIVERY
# ============================================================================

class TestChunking:
    """Tests for text chunking."""

    def test_chunk_short_text(self):
        from openclaw.channels.delivery import chunk_text_smart

        result = chunk_text_smart("Hello world", max_chars=100)
        assert result == ["Hello world"]

    def test_chunk_empty_text(self):
        from openclaw.channels.delivery import chunk_text_smart

        assert chunk_text_smart("") == []
        assert chunk_text_smart("", max_chars=10) == []

    def test_chunk_at_paragraph_boundary(self):
        from openclaw.channels.delivery import chunk_text_smart

        text = "Paragraph one.\n\nParagraph two.\n\nParagraph three."
        chunks = chunk_text_smart(text, max_chars=35)
        assert len(chunks) >= 2
        assert "Paragraph one." in chunks[0]

    def test_chunk_at_newline_boundary(self):
        from openclaw.channels.delivery import chunk_text_smart

        text = "Line one.\nLine two.\nLine three.\nLine four.\nLine five."
        chunks = chunk_text_smart(text, max_chars=25)
        assert len(chunks) >= 2


class TestStreamBuffer:
    """Tests for the streaming buffer."""

    def test_buffer_accumulates(self):
        from openclaw.channels.delivery import StreamBuffer

        buf = StreamBuffer(max_chars=100)
        result = buf.append("Hello ")
        assert result is None  # Not flushed
        assert not buf.is_empty

    def test_buffer_flushes_on_max_chars(self):
        from openclaw.channels.delivery import StreamBuffer

        buf = StreamBuffer(max_chars=10)
        result = buf.append("Hello World!")
        assert result is not None
        assert "Hello World!" in result

    def test_manual_flush(self):
        from openclaw.channels.delivery import StreamBuffer

        buf = StreamBuffer(max_chars=1000)
        buf.append("Hello")
        content = buf.flush()
        assert content == "Hello"
        assert buf.is_empty

    def test_idle_flush_detection(self):
        from openclaw.channels.delivery import StreamBuffer

        buf = StreamBuffer(max_chars=1000, idle_ms=10)
        buf.append("Hello")
        buf.last_append = time.time() - 1  # Simulate time passed
        assert buf.should_idle_flush()


class TestRateLimiter:
    """Tests for the rate limiter."""

    def test_rate_limit_state(self):
        from openclaw.channels.delivery import RateLimitState

        state = RateLimitState(tokens=5.0, max_tokens=10.0)
        assert state.try_consume(1.0)
        assert state.tokens < 5.0

    def test_rate_limit_exhaustion(self):
        from openclaw.channels.delivery import RateLimitState

        state = RateLimitState(tokens=1.0, max_tokens=1.0, refill_rate=0.0)
        assert state.try_consume(1.0)
        assert not state.try_consume(1.0)  # Exhausted

    def test_rate_limit_backoff(self):
        from openclaw.channels.delivery import RateLimitState

        state = RateLimitState(tokens=5.0)
        state.report_rate_limited(retry_after_ms=1000)
        assert state.backoff_until > time.time()
        assert not state.try_consume(1.0)  # Backed off

    def test_rate_limiter_per_channel(self):
        from openclaw.channels.delivery import RateLimiter

        limiter = RateLimiter()
        limiter.configure("telegram", max_tokens=5.0, refill_rate=1.0)
        limiter.configure("discord", max_tokens=10.0, refill_rate=2.0)

        state_tg = limiter.get_state("telegram")
        state_dc = limiter.get_state("discord")
        assert state_tg.max_tokens == 5.0
        assert state_dc.max_tokens == 10.0


class TestDeliveryPipeline:
    """Tests for the outbound delivery pipeline."""

    def test_create_pipeline(self):
        from openclaw.channels.delivery import OutboundDeliveryPipeline

        pipeline = OutboundDeliveryPipeline()
        assert pipeline.registered_channels() == []

    def test_register_sender(self):
        from openclaw.channels.delivery import OutboundDeliveryPipeline

        pipeline = OutboundDeliveryPipeline()

        async def mock_send(to, msg):
            from openclaw.channels.base import DeliveryResult
            return DeliveryResult(ok=True, message_id="sent1")

        pipeline.register_sender("telegram", mock_send, chunk_limit=4096)
        assert "telegram" in pipeline.registered_channels()

    def test_deliver_short_message(self):
        from openclaw.channels.delivery import OutboundDeliveryPipeline
        from openclaw.channels.base import OutboundMessage, DeliveryResult

        pipeline = OutboundDeliveryPipeline()
        sent = []

        async def mock_send(to, msg):
            sent.append(msg.text)
            return DeliveryResult(ok=True, message_id="m1")

        pipeline.register_sender("test", mock_send)

        result = asyncio.get_event_loop().run_until_complete(
            pipeline.deliver("test", "chat1", OutboundMessage(text="Hello"))
        )
        assert result.ok
        assert sent == ["Hello"]

    def test_deliver_chunks_long_message(self):
        from openclaw.channels.delivery import OutboundDeliveryPipeline
        from openclaw.channels.base import OutboundMessage, DeliveryResult

        pipeline = OutboundDeliveryPipeline()
        sent = []

        async def mock_send(to, msg):
            sent.append(msg.text)
            return DeliveryResult(ok=True)

        pipeline.register_sender("test", mock_send, chunk_limit=20)

        long_text = "A" * 50
        result = asyncio.get_event_loop().run_until_complete(
            pipeline.deliver("test", "chat1", OutboundMessage(text=long_text))
        )
        assert result.ok
        assert len(sent) >= 2  # Should be chunked

    def test_deliver_no_sender(self):
        from openclaw.channels.delivery import OutboundDeliveryPipeline
        from openclaw.channels.base import OutboundMessage

        pipeline = OutboundDeliveryPipeline()
        result = asyncio.get_event_loop().run_until_complete(
            pipeline.deliver("nonexistent", "chat1", OutboundMessage(text="Hi"))
        )
        assert not result.ok
        assert "No sender" in result.error

    def test_stream_buffer_management(self):
        from openclaw.channels.delivery import OutboundDeliveryPipeline

        pipeline = OutboundDeliveryPipeline()
        buf = pipeline.get_stream_buffer("test:key", max_chars=100)
        assert buf.max_chars == 100

        pipeline.remove_stream_buffer("test:key")

    def test_singleton(self):
        from openclaw.channels.delivery import (
            get_delivery_pipeline,
            reset_delivery_pipeline,
        )

        reset_delivery_pipeline()
        p1 = get_delivery_pipeline()
        p2 = get_delivery_pipeline()
        assert p1 is p2
        reset_delivery_pipeline()


# ============================================================================
# PHASE 12 — CHANNEL DIRECTORY
# ============================================================================

class TestChannelDirectory:
    """Tests for the channel directory."""

    def test_create_directory(self):
        from openclaw.channels.directory import ChannelDirectory

        d = ChannelDirectory()
        assert d.registered_channels() == []

    def test_register_and_list_peers(self):
        from openclaw.channels.directory import ChannelDirectory

        d = ChannelDirectory()

        class MockAdapter:
            async def list_peers(self, *, account_id="", limit=100):
                return [{"id": "user1", "name": "Alice"}]

            async def list_groups(self, *, account_id="", limit=100):
                return []

            async def list_group_members(self, group_id, *, account_id=""):
                return []

        d.register_adapter("telegram", MockAdapter())
        peers = asyncio.get_event_loop().run_until_complete(d.list_peers())
        assert len(peers) == 1
        assert peers[0].name == "Alice"
        assert peers[0].channel_id == "telegram"

    def test_list_groups(self):
        from openclaw.channels.directory import ChannelDirectory

        d = ChannelDirectory()

        class MockAdapter:
            async def list_peers(self, *, account_id="", limit=100):
                return []

            async def list_groups(self, *, account_id="", limit=100):
                return [{"id": "g1", "name": "Dev Team"}]

            async def list_group_members(self, group_id, *, account_id=""):
                return []

        d.register_adapter("slack", MockAdapter())
        groups = asyncio.get_event_loop().run_until_complete(d.list_groups())
        assert len(groups) == 1
        assert groups[0].name == "Dev Team"
        assert groups[0].type == "group"

    def test_search(self):
        from openclaw.channels.directory import ChannelDirectory

        d = ChannelDirectory()

        class MockAdapter:
            async def list_peers(self, *, account_id="", limit=100):
                return [
                    {"id": "u1", "name": "Alice"},
                    {"id": "u2", "name": "Bob"},
                ]

            async def list_groups(self, *, account_id="", limit=100):
                return [{"id": "g1", "name": "Alice's Team"}]

            async def list_group_members(self, group_id, *, account_id=""):
                return []

        d.register_adapter("discord", MockAdapter())
        results = asyncio.get_event_loop().run_until_complete(d.search("alice"))
        assert len(results) == 2  # User "Alice" + group "Alice's Team"

    def test_list_group_members(self):
        from openclaw.channels.directory import ChannelDirectory

        d = ChannelDirectory()

        class MockAdapter:
            async def list_peers(self, *, account_id="", limit=100):
                return []

            async def list_groups(self, *, account_id="", limit=100):
                return []

            async def list_group_members(self, group_id, *, account_id=""):
                return [{"id": "m1", "name": "Member 1"}]

        d.register_adapter("teams", MockAdapter())
        members = asyncio.get_event_loop().run_until_complete(
            d.list_group_members("teams", "g1")
        )
        assert len(members) == 1
        assert members[0].name == "Member 1"

    def test_singleton(self):
        from openclaw.channels.directory import (
            get_channel_directory,
            reset_channel_directory,
        )

        reset_channel_directory()
        d1 = get_channel_directory()
        d2 = get_channel_directory()
        assert d1 is d2
        reset_channel_directory()


# ============================================================================
# PHASE 13 — HOOK TYPES
# ============================================================================

class TestHookTypes:
    """Tests for hook type definitions."""

    def test_plugin_hook_names(self):
        from openclaw.hooks.types import PLUGIN_HOOK_NAMES

        assert "before_agent_start" in PLUGIN_HOOK_NAMES
        assert "gateway_start" in PLUGIN_HOOK_NAMES
        assert "message_received" in PLUGIN_HOOK_NAMES
        assert len(PLUGIN_HOOK_NAMES) == 14

    def test_hook_entry_creation(self):
        from openclaw.hooks.types import HookEntry, HookMetadata

        entry = HookEntry(
            name="session-memory",
            description="Auto-index session transcripts",
            events=["command:new"],
            metadata=HookMetadata(events=["command:new"], emoji="🧠"),
        )
        assert entry.name == "session-memory"
        assert "command:new" in entry.events

    def test_plugin_hook_registration(self):
        from openclaw.hooks.types import PluginHookRegistration

        async def handler(data, ctx):
            return data

        reg = PluginHookRegistration(
            plugin_id="my-plugin",
            hook_name="before_agent_start",
            handler=handler,
            priority=50,
        )
        assert reg.plugin_id == "my-plugin"
        assert reg.priority == 50


# ============================================================================
# INTEGRATION: Multiple features working together
# ============================================================================

class TestIntegration:
    """Integration tests combining Phase 12 and 13 features."""

    def test_plugin_registers_hooks_and_routes(self):
        """A plugin can register both hooks and HTTP routes."""
        from openclaw.plugins.api import PluginApi
        from openclaw.hooks.registry import clear_internal_hooks, get_hook_runner, reset_hook_runner
        from openclaw.plugins.registry import reset_plugin_registry

        clear_internal_hooks()
        reset_hook_runner()
        reset_plugin_registry()

        api = PluginApi("integration-test")

        # Register an internal hook
        async def on_new(event):
            pass
        api.register_hook("command:new", on_new)

        # Register a lifecycle hook
        async def before_start(data, ctx):
            return {**data, "plugin_added": True}
        api.on("before_agent_start", before_start, priority=10)

        # Register a route
        async def webhook_handler():
            return {"ok": True}
        api.register_route("POST", "/webhook", webhook_handler)

        summary = api.summary()
        assert len(summary["hooks"]) == 1
        assert len(summary["routes"]) == 1

        # Verify lifecycle hook is registered
        runner = get_hook_runner()
        assert runner.has_hooks("before_agent_start")

        clear_internal_hooks()
        reset_hook_runner()
        reset_plugin_registry()

    def test_delivery_pipeline_with_rate_limiting(self):
        """Delivery pipeline properly rate limits messages."""
        from openclaw.channels.delivery import OutboundDeliveryPipeline
        from openclaw.channels.base import OutboundMessage, DeliveryResult

        pipeline = OutboundDeliveryPipeline()
        call_count = 0

        async def mock_send(to, msg):
            nonlocal call_count
            call_count += 1
            return DeliveryResult(ok=True)

        pipeline.register_sender(
            "test", mock_send,
            rate_tokens=2.0,
            rate_refill=100.0,  # High refill for test speed
        )

        # Send multiple messages
        for i in range(5):
            asyncio.get_event_loop().run_until_complete(
                pipeline.deliver("test", "chat1", OutboundMessage(text=f"msg {i}"))
            )

        assert call_count == 5
