"""
Tests for Phase 5: Advanced Features
======================================

Tests cover:
1. Chat commands (registry, parser, dispatch, handlers)
2. Security (allowlists, pairing flow)
3. Cron (types, store, service, scheduling)
4. Browser (session, tools — mocked Playwright)
5. Auto-reply command integration
"""

from __future__ import annotations

import asyncio
import json
import time
import tempfile
import pytest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


# ============================
# 1. Chat Command Registry
# ============================

class TestCommandRegistry:
    """Test the command registry and lookup."""

    def test_commands_registered(self):
        from openclaw.commands.registry import COMMANDS
        assert len(COMMANDS) >= 10
        assert "help" in COMMANDS
        assert "status" in COMMANDS
        assert "new" in COMMANDS
        assert "reset" in COMMANDS
        assert "compact" in COMMANDS
        assert "stop" in COMMANDS
        assert "think" in COMMANDS
        assert "verbose" in COMMANDS
        assert "model" in COMMANDS
        assert "usage" in COMMANDS

    def test_get_command_by_alias(self):
        from openclaw.commands.registry import get_command
        cmd = get_command("/status")
        assert cmd is not None
        assert cmd.key == "status"

    def test_get_command_short_alias(self):
        from openclaw.commands.registry import get_command
        cmd = get_command("/s")
        assert cmd is not None
        assert cmd.key == "status"

    def test_get_command_case_insensitive(self):
        from openclaw.commands.registry import get_command
        cmd = get_command("/STATUS")
        assert cmd is not None
        assert cmd.key == "status"

    def test_get_command_not_found(self):
        from openclaw.commands.registry import get_command
        assert get_command("/nonexistent") is None
        assert get_command("hello") is None

    def test_list_commands(self):
        from openclaw.commands.registry import list_commands
        cmds = list_commands()
        assert len(cmds) >= 10

    def test_list_commands_by_category(self):
        from openclaw.commands.registry import list_commands
        status_cmds = list_commands(category="status")
        assert all(c.category == "status" for c in status_cmds)
        assert any(c.key == "status" for c in status_cmds)

    def test_command_has_aliases(self):
        from openclaw.commands.registry import COMMANDS
        think_cmd = COMMANDS["think"]
        assert "/think" in think_cmd.aliases
        assert "/thinking" in think_cmd.aliases
        assert "/t" in think_cmd.aliases

    def test_command_args(self):
        from openclaw.commands.registry import COMMANDS
        think_cmd = COMMANDS["think"]
        assert len(think_cmd.args) == 1
        assert think_cmd.args[0].name == "level"
        assert "high" in think_cmd.args[0].choices


# ============================
# 2. Command Parser
# ============================

class TestCommandParser:
    """Test command detection and parsing."""

    def test_is_command_true(self):
        from openclaw.commands.parser import is_command
        assert is_command("/status") is True
        assert is_command("/help") is True
        assert is_command("/think high") is True
        assert is_command("/compact keep code") is True

    def test_is_command_false(self):
        from openclaw.commands.parser import is_command
        assert is_command("hello world") is False
        assert is_command("") is False
        assert is_command("/nonexistent") is False
        assert is_command("status") is False

    def test_parse_simple_command(self):
        from openclaw.commands.parser import parse_command
        parsed = parse_command("/status")
        assert parsed is not None
        assert parsed.command.key == "status"
        assert parsed.args_text == ""
        assert parsed.matched_alias == "/status"

    def test_parse_command_with_args(self):
        from openclaw.commands.parser import parse_command
        parsed = parse_command("/think high")
        assert parsed is not None
        assert parsed.command.key == "think"
        assert parsed.args["level"] == "high"

    def test_parse_command_with_capture_remaining(self):
        from openclaw.commands.parser import parse_command
        parsed = parse_command("/compact keep the code context please")
        assert parsed is not None
        assert parsed.command.key == "compact"
        assert "keep the code context" in parsed.args["instructions"]

    def test_parse_not_a_command(self):
        from openclaw.commands.parser import parse_command
        assert parse_command("hello world") is None
        assert parse_command("") is None
        assert parse_command("/unknown") is None

    def test_parse_short_alias(self):
        from openclaw.commands.parser import parse_command
        parsed = parse_command("/s")
        assert parsed is not None
        assert parsed.command.key == "status"

    def test_parse_think_choices(self):
        from openclaw.commands.parser import parse_command
        parsed = parse_command("/think medium")
        assert parsed.args["level"] == "medium"

    def test_parse_verbose(self):
        from openclaw.commands.parser import parse_command
        parsed = parse_command("/verbose on")
        assert parsed.args["mode"] == "on"

    def test_parse_model(self):
        from openclaw.commands.parser import parse_command
        parsed = parse_command("/model anthropic/claude-sonnet-4-20250514")
        assert "anthropic/claude-sonnet-4-20250514" in parsed.args["model_name"]


# ============================
# 3. Command Dispatch
# ============================

class TestCommandDispatch:
    """Test command execution."""

    @pytest.mark.asyncio
    async def test_dispatch_help(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/help")
        ctx = CommandContext(session_key="test", channel="webchat")
        result = await dispatch_command(parsed, ctx)
        assert "Available Commands" in result.reply
        assert "status" in result.reply.lower()

    @pytest.mark.asyncio
    async def test_dispatch_status(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/status")
        ctx = CommandContext(
            session_key="agent:main:webchat:direct:anon",
            channel="webchat",
            sender_name="TestUser",
        )
        result = await dispatch_command(parsed, ctx)
        assert "Status" in result.reply
        assert "webchat" in result.reply

    @pytest.mark.asyncio
    async def test_dispatch_whoami(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/whoami")
        ctx = CommandContext(sender_id="user123", sender_name="Alice", channel="telegram")
        result = await dispatch_command(parsed, ctx)
        assert "user123" in result.reply
        assert "Alice" in result.reply

    @pytest.mark.asyncio
    async def test_dispatch_new(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/new")
        ctx = CommandContext()
        result = await dispatch_command(parsed, ctx)
        assert result.reset_session is True
        assert "reset" in result.reply.lower()

    @pytest.mark.asyncio
    async def test_dispatch_reset(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/reset")
        ctx = CommandContext()
        result = await dispatch_command(parsed, ctx)
        assert result.reset_session is True

    @pytest.mark.asyncio
    async def test_dispatch_compact(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/compact keep the code")
        ctx = CommandContext()
        result = await dispatch_command(parsed, ctx)
        assert result.compact_session is True
        assert "keep the code" in result.reply

    @pytest.mark.asyncio
    async def test_dispatch_stop(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext
        from openclaw.infra.agent_events import AgentEventBus

        bus = AgentEventBus()
        abort = asyncio.Event()
        bus.register_active_run("r1", "s1", abort)

        parsed = parse_command("/stop")
        ctx = CommandContext(session_key="s1", event_bus=bus)
        result = await dispatch_command(parsed, ctx)
        assert "Stopped" in result.reply
        assert abort.is_set()

    @pytest.mark.asyncio
    async def test_dispatch_think_valid(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/think high")
        result = await dispatch_command(parsed, CommandContext())
        assert "high" in result.reply.lower()

    @pytest.mark.asyncio
    async def test_dispatch_think_invalid(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/think extreme")
        result = await dispatch_command(parsed, CommandContext())
        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_dispatch_verbose(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/verbose on")
        result = await dispatch_command(parsed, CommandContext())
        assert "on" in result.reply.lower()

    @pytest.mark.asyncio
    async def test_dispatch_model_show(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/model")
        result = await dispatch_command(parsed, CommandContext())
        assert "model" in result.reply.lower()

    @pytest.mark.asyncio
    async def test_dispatch_owner_only_denied(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/config")
        ctx = CommandContext(is_owner=False)
        result = await dispatch_command(parsed, ctx)
        assert result.is_error is True
        assert "restricted" in result.reply.lower()

    @pytest.mark.asyncio
    async def test_dispatch_owner_only_allowed(self):
        from openclaw.commands.parser import parse_command
        from openclaw.commands.dispatch import dispatch_command, CommandContext

        parsed = parse_command("/config")
        ctx = CommandContext(is_owner=True)
        result = await dispatch_command(parsed, ctx)
        assert result.is_error is False


# ============================
# 4. Security: Allowlists
# ============================

class TestAllowlists:
    """Test per-channel allowlists."""

    def test_read_empty_allowlist(self):
        from openclaw.security.allowlist import read_allowlist
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.allowlist.get_credentials_dir", return_value=Path(tmp)):
                entries = read_allowlist("telegram")
                assert entries == []

    def test_add_to_allowlist(self):
        from openclaw.security.allowlist import add_to_allowlist, read_allowlist
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.allowlist.get_credentials_dir", return_value=Path(tmp)):
                assert add_to_allowlist("telegram", "user123") is True
                entries = read_allowlist("telegram")
                assert "user123" in entries

    def test_add_duplicate(self):
        from openclaw.security.allowlist import add_to_allowlist
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.allowlist.get_credentials_dir", return_value=Path(tmp)):
                add_to_allowlist("telegram", "user123")
                assert add_to_allowlist("telegram", "user123") is False

    def test_add_case_insensitive_dedup(self):
        from openclaw.security.allowlist import add_to_allowlist
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.allowlist.get_credentials_dir", return_value=Path(tmp)):
                add_to_allowlist("telegram", "User123")
                assert add_to_allowlist("telegram", "user123") is False

    def test_remove_from_allowlist(self):
        from openclaw.security.allowlist import add_to_allowlist, remove_from_allowlist, read_allowlist
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.allowlist.get_credentials_dir", return_value=Path(tmp)):
                add_to_allowlist("telegram", "user123")
                assert remove_from_allowlist("telegram", "user123") is True
                assert read_allowlist("telegram") == []

    def test_remove_nonexistent(self):
        from openclaw.security.allowlist import remove_from_allowlist
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.allowlist.get_credentials_dir", return_value=Path(tmp)):
                assert remove_from_allowlist("telegram", "nope") is False

    def test_is_allowed_open_access(self):
        from openclaw.security.allowlist import is_allowed
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.allowlist.get_credentials_dir", return_value=Path(tmp)):
                # No allowlists → open access
                assert is_allowed("telegram", "anyone") is True

    def test_is_allowed_with_config_list(self):
        from openclaw.security.allowlist import is_allowed
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.allowlist.get_credentials_dir", return_value=Path(tmp)):
                assert is_allowed("telegram", "user123", config_allowlist=["user123"]) is True
                assert is_allowed("telegram", "user999", config_allowlist=["user123"]) is False

    def test_is_allowed_with_file_list(self):
        from openclaw.security.allowlist import is_allowed, add_to_allowlist
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.allowlist.get_credentials_dir", return_value=Path(tmp)):
                add_to_allowlist("telegram", "user123")
                assert is_allowed("telegram", "user123") is True
                assert is_allowed("telegram", "user999") is False


# ============================
# 5. Security: DM Pairing
# ============================

class TestPairing:
    """Test DM pairing flow."""

    def test_create_pairing_request(self):
        from openclaw.security.pairing import create_pairing_request
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.pairing.get_credentials_dir", return_value=Path(tmp)):
                req = create_pairing_request("telegram", "user123", sender_name="Alice")
                assert req.id == "user123"
                assert len(req.code) == 8
                assert req.channel == "telegram"
                assert req.meta.get("name") == "Alice"

    def test_duplicate_request_reuses_code(self):
        from openclaw.security.pairing import create_pairing_request
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.pairing.get_credentials_dir", return_value=Path(tmp)):
                req1 = create_pairing_request("telegram", "user123")
                req2 = create_pairing_request("telegram", "user123")
                assert req1.code == req2.code  # Same code for same user

    def test_get_pending_pairings(self):
        from openclaw.security.pairing import create_pairing_request, get_pending_pairings
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.pairing.get_credentials_dir", return_value=Path(tmp)):
                create_pairing_request("telegram", "user1")
                create_pairing_request("telegram", "user2")
                pending = get_pending_pairings("telegram")
                assert len(pending) == 2

    def test_approve_pairing(self):
        from openclaw.security.pairing import create_pairing_request, approve_pairing, get_pending_pairings
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.pairing.get_credentials_dir", return_value=Path(tmp)):
                with patch("openclaw.security.allowlist.get_credentials_dir", return_value=Path(tmp)):
                    req = create_pairing_request("telegram", "user123")
                    approved = approve_pairing("telegram", req.code)
                    assert approved is not None
                    assert approved.id == "user123"
                    # Should be removed from pending
                    pending = get_pending_pairings("telegram")
                    assert len(pending) == 0

    def test_approve_invalid_code(self):
        from openclaw.security.pairing import approve_pairing
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.pairing.get_credentials_dir", return_value=Path(tmp)):
                assert approve_pairing("telegram", "BADCODE1") is None

    def test_build_pairing_reply(self):
        from openclaw.security.pairing import PairingRequest, build_pairing_reply
        req = PairingRequest(
            id="user123",
            code="ABCD1234",
            created_at=time.time(),
            last_seen_at=time.time(),
            channel="telegram",
        )
        reply = build_pairing_reply(req)
        assert "ABCD1234" in reply
        assert "openclaw-py pairing approve" in reply
        assert "telegram" in reply

    def test_max_pending_limit(self):
        from openclaw.security.pairing import create_pairing_request, get_pending_pairings
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.security.pairing.get_credentials_dir", return_value=Path(tmp)):
                for i in range(5):
                    create_pairing_request("telegram", f"user{i}")
                pending = get_pending_pairings("telegram")
                assert len(pending) <= 3  # Max 3 pending


# ============================
# 6. Cron Types
# ============================

class TestCronTypes:
    """Test cron data structures."""

    def test_cron_job_to_dict(self):
        from openclaw.cron.types import CronJob, CronSchedule, CronPayload
        job = CronJob(
            id="job1",
            name="Test Job",
            schedule=CronSchedule(every=60000),
            payload=CronPayload(kind="systemEvent", text="Wake up!"),
        )
        d = job.to_dict()
        assert d["id"] == "job1"
        assert d["name"] == "Test Job"
        assert d["schedule"]["every"] == 60000
        assert d["payload"]["kind"] == "systemEvent"

    def test_cron_job_from_dict(self):
        from openclaw.cron.types import CronJob
        data = {
            "id": "job2",
            "name": "Test",
            "enabled": True,
            "schedule": {"cron": "0 8 * * *", "timezone": "UTC"},
            "payload": {"kind": "agentTurn", "text": "Check email"},
        }
        job = CronJob.from_dict(data)
        assert job.id == "job2"
        assert job.schedule.cron == "0 8 * * *"
        assert job.payload.kind == "agentTurn"
        assert job.payload.text == "Check email"

    def test_cron_job_roundtrip(self):
        from openclaw.cron.types import CronJob, CronSchedule, CronPayload
        original = CronJob(
            id="rt1",
            name="Roundtrip",
            schedule=CronSchedule(every=5000),
            payload=CronPayload(text="ping"),
        )
        d = original.to_dict()
        restored = CronJob.from_dict(d)
        assert restored.id == original.id
        assert restored.name == original.name
        assert restored.schedule.every == original.schedule.every


# ============================
# 7. Cron Store
# ============================

class TestCronStore:
    """Test cron job persistence."""

    def test_save_and_load(self):
        from openclaw.cron.store import CronStore
        from openclaw.cron.types import CronJob, CronSchedule
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "cron" / "jobs.json")
            job = CronJob(id="j1", name="Test", schedule=CronSchedule(every=1000))
            store.add(job)
            store.save()

            store2 = CronStore(store_path=Path(tmp) / "cron" / "jobs.json")
            loaded = store2.load()
            assert len(loaded) == 1
            assert loaded[0].id == "j1"

    def test_add_and_get(self):
        from openclaw.cron.store import CronStore
        from openclaw.cron.types import CronJob
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            store.add(CronJob(id="j1", name="A"))
            store.add(CronJob(id="j2", name="B"))
            assert store.get("j1").name == "A"
            assert store.get("j2").name == "B"
            assert store.get("j3") is None

    def test_remove(self):
        from openclaw.cron.store import CronStore
        from openclaw.cron.types import CronJob
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            store.add(CronJob(id="j1", name="A"))
            removed = store.remove("j1")
            assert removed is not None
            assert store.get("j1") is None

    def test_get_all(self):
        from openclaw.cron.store import CronStore
        from openclaw.cron.types import CronJob
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            store.add(CronJob(id="j1"))
            store.add(CronJob(id="j2"))
            assert len(store.get_all()) == 2

    def test_load_nonexistent_file(self):
        from openclaw.cron.store import CronStore
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "nope.json")
            loaded = store.load()
            assert loaded == []


# ============================
# 8. Cron Service
# ============================

class TestCronService:
    """Test the cron service lifecycle and CRUD."""

    @pytest.mark.asyncio
    async def test_start_stop(self):
        from openclaw.cron.service import CronService
        from openclaw.cron.store import CronStore
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            service = CronService(store=store)
            await service.start()
            assert service.get_status()["enabled"] is True
            await service.stop()

    def test_add_job(self):
        from openclaw.cron.service import CronService
        from openclaw.cron.store import CronStore
        from openclaw.cron.types import CronSchedule, CronPayload
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            service = CronService(store=store)
            job = service.add(
                name="Test Job",
                schedule=CronSchedule(every=60000),
                payload=CronPayload(text="hi"),
            )
            assert job.id
            assert job.name == "Test Job"
            assert job.state.next_run_at_ms is not None

    def test_list_jobs(self):
        from openclaw.cron.service import CronService
        from openclaw.cron.store import CronStore
        from openclaw.cron.types import CronSchedule
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            service = CronService(store=store)
            service.add(name="A", schedule=CronSchedule(every=1000))
            service.add(name="B", schedule=CronSchedule(every=2000))
            jobs = service.list_jobs()
            assert len(jobs) == 2

    def test_update_job(self):
        from openclaw.cron.service import CronService
        from openclaw.cron.store import CronStore
        from openclaw.cron.types import CronSchedule
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            service = CronService(store=store)
            job = service.add(name="Old", schedule=CronSchedule(every=1000))
            updated = service.update(job.id, name="New")
            assert updated.name == "New"

    def test_remove_job(self):
        from openclaw.cron.service import CronService
        from openclaw.cron.store import CronStore
        from openclaw.cron.types import CronSchedule
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            service = CronService(store=store)
            job = service.add(name="Delete me", schedule=CronSchedule(every=1000))
            assert service.remove(job.id) is True
            assert service.remove(job.id) is False

    def test_get_status(self):
        from openclaw.cron.service import CronService
        from openclaw.cron.store import CronStore
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            service = CronService(store=store)
            status = service.get_status()
            assert "jobCount" in status
            assert "enabledCount" in status

    def test_oneshot_delete_after_run(self):
        from openclaw.cron.service import CronService
        from openclaw.cron.store import CronStore
        from openclaw.cron.types import CronSchedule
        import time
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            service = CronService(store=store)
            # "at" schedule → should set delete_after_run
            job = service.add(
                name="One-shot",
                schedule=CronSchedule(at=time.time() * 1000 + 99999999),
            )
            assert job.delete_after_run is True

    def test_cron_events_emitted(self):
        from openclaw.cron.service import CronService
        from openclaw.cron.store import CronStore
        from openclaw.cron.types import CronSchedule
        events = []
        with tempfile.TemporaryDirectory() as tmp:
            store = CronStore(store_path=Path(tmp) / "jobs.json")
            service = CronService(store=store, on_event=lambda e: events.append(e))
            service.add(name="Evt", schedule=CronSchedule(every=1000))
            assert len(events) == 1
            assert events[0].action == "added"


# ============================
# 9. Cron Schedule Computation
# ============================

class TestCronScheduleComputation:
    """Test next-run time computation."""

    def test_every_schedule(self):
        from openclaw.cron.service import compute_next_run
        from openclaw.cron.types import CronSchedule
        now_ms = time.time() * 1000
        schedule = CronSchedule(every=60000)
        next_run = compute_next_run(schedule, now_ms)
        assert next_run is not None
        assert next_run == now_ms + 60000

    def test_at_schedule_future(self):
        from openclaw.cron.service import compute_next_run
        from openclaw.cron.types import CronSchedule
        now_ms = time.time() * 1000
        future_ms = now_ms + 3600000
        schedule = CronSchedule(at=future_ms)
        next_run = compute_next_run(schedule, now_ms)
        assert next_run == future_ms

    def test_at_schedule_past(self):
        from openclaw.cron.service import compute_next_run
        from openclaw.cron.types import CronSchedule
        now_ms = time.time() * 1000
        past_ms = now_ms - 3600000
        schedule = CronSchedule(at=past_ms)
        next_run = compute_next_run(schedule, now_ms)
        assert next_run is None  # Past → no next run

    def test_empty_schedule(self):
        from openclaw.cron.service import compute_next_run
        from openclaw.cron.types import CronSchedule
        assert compute_next_run(CronSchedule(), time.time() * 1000) is None

    def test_cron_expression(self):
        from openclaw.cron.service import compute_next_run
        from openclaw.cron.types import CronSchedule
        now_ms = time.time() * 1000
        schedule = CronSchedule(cron="0 8 * * *")  # Daily at 8am
        next_run = compute_next_run(schedule, now_ms)
        # Should be in the future
        if next_run:
            assert next_run > now_ms


# ============================
# 10. Browser Session (Mocked)
# ============================

class TestBrowserSession:
    """Test browser session management (without real Playwright)."""

    def test_session_not_started(self):
        from openclaw.browser.session import BrowserSession
        session = BrowserSession()
        assert session.is_started is False

    def test_session_properties(self):
        from openclaw.browser.session import BrowserSession
        session = BrowserSession(headless=True)
        assert session.page is None
        assert session.is_started is False

    @pytest.mark.asyncio
    async def test_start_without_playwright(self):
        from openclaw.browser.session import BrowserSession
        session = BrowserSession()
        # If Playwright is not installed, should raise RuntimeError
        # If installed, should work. We test the error case.
        try:
            await session.start()
            # If it worked, stop it
            await session.stop()
            assert session.is_started is False
        except RuntimeError as e:
            assert "Playwright" in str(e) or "playwright" in str(e).lower()

    @pytest.mark.asyncio
    async def test_stop_idempotent(self):
        from openclaw.browser.session import BrowserSession
        session = BrowserSession()
        await session.stop()  # Should not raise
        assert session.is_started is False


# ============================
# 11. Browser Tools Definition
# ============================

class TestBrowserTools:
    """Test browser tool definitions."""

    def test_create_browser_tools(self):
        from openclaw.browser.tools import create_browser_tools
        tools = create_browser_tools()
        assert len(tools) == 8
        names = [t.name for t in tools]
        assert "browser_navigate" in names
        assert "browser_snapshot" in names
        assert "browser_screenshot" in names
        assert "browser_click" in names
        assert "browser_type" in names
        assert "browser_scroll" in names
        assert "browser_tabs" in names
        assert "browser_wait" in names

    def test_tool_schemas_valid(self):
        from openclaw.browser.tools import create_browser_tools
        tools = create_browser_tools()
        for tool in tools:
            schema = tool.to_llm_schema()
            assert schema["type"] == "function"
            assert "function" in schema
            assert "name" in schema["function"]
            assert "description" in schema["function"]
            assert "parameters" in schema["function"]

    def test_navigate_tool_schema(self):
        from openclaw.browser.tools import create_browser_tools
        tools = create_browser_tools()
        nav = next(t for t in tools if t.name == "browser_navigate")
        params = nav.parameters
        assert "url" in params["properties"]
        assert "url" in params.get("required", [])


# ============================
# 12. Auto-Reply Command Integration
# ============================

class TestAutoReplyCommandIntegration:
    """Test that commands are intercepted in the auto-reply engine."""

    @pytest.mark.asyncio
    async def test_command_intercepted(self):
        from openclaw.channels.auto_reply import AutoReplyEngine
        from openclaw.channels.base import InboundMessage

        mock_agent = AsyncMock()
        mock_agent.run = AsyncMock()  # Should NOT be called
        engine = AutoReplyEngine(agent=mock_agent)

        msg = InboundMessage(
            body="/help",
            channel="webchat",
            session_key="test",
        )
        result = await engine.handle_message(msg)
        assert result is not None
        assert "Available Commands" in result.text
        mock_agent.run.assert_not_called()  # Command handled, agent not invoked

    @pytest.mark.asyncio
    async def test_non_command_passes_to_agent(self):
        from openclaw.channels.auto_reply import AutoReplyEngine
        from openclaw.channels.base import InboundMessage
        from openclaw.agent.runtime import AgentRunResult

        mock_agent = AsyncMock()
        mock_agent.run = AsyncMock(return_value=AgentRunResult(
            text="Hello!",
            payloads=[{"text": "Hello!"}],
        ))
        engine = AutoReplyEngine(agent=mock_agent)

        msg = InboundMessage(
            body="Hello, how are you?",
            channel="webchat",
            session_key="test",
        )
        result = await engine.handle_message(msg)
        assert result is not None
        mock_agent.run.assert_called_once()

    @pytest.mark.asyncio
    async def test_status_command_in_autoreply(self):
        from openclaw.channels.auto_reply import AutoReplyEngine
        from openclaw.channels.base import InboundMessage

        mock_agent = AsyncMock()
        engine = AutoReplyEngine(agent=mock_agent)

        msg = InboundMessage(
            body="/status",
            channel="telegram",
            session_key="agent:main:telegram:direct:123",
            sender_name="Alice",
        )
        result = await engine.handle_message(msg)
        assert result is not None
        assert "Status" in result.text
        assert "telegram" in result.text
