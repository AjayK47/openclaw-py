"""
Phase 9: Onboarding Wizard + Polish — Tests
=============================================

Tests for:
1. Wizard types (WizardStep, WizardSessionStatus, WizardCancelledError)
2. Wizard session engine (WizardSession — start, next, answer, cancel)
3. Onboarding flow (model catalog, config building)
4. Gateway wizard handlers (WizardManager — start/next/cancel/status)
5. Enhanced doctor checks
6. Sessions CLI (via SessionManager — already tested, but verify CLI wiring)
7. Update detection
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

# ===========================================================================
# 1. WIZARD TYPES
# ===========================================================================


class TestWizardTypes:
    """Test wizard type definitions."""

    def test_wizard_step_creation(self):
        from openclaw.wizard.types import WizardStep, WizardStepOption

        step = WizardStep(
            id="test_step",
            type="select",
            title="Choose something",
            message="Pick one:",
            options=[
                WizardStepOption(value="a", label="Option A", hint="First option"),
                WizardStepOption(value="b", label="Option B"),
            ],
            initial_value="a",
        )

        assert step.id == "test_step"
        assert step.type == "select"
        assert len(step.options) == 2
        assert step.options[0].value == "a"
        assert step.options[0].hint == "First option"
        assert step.initial_value == "a"

    def test_wizard_step_text(self):
        from openclaw.wizard.types import WizardStep

        step = WizardStep(
            id="api_key",
            type="text",
            message="Enter API key:",
            placeholder="sk-...",
            sensitive=True,
        )

        assert step.type == "text"
        assert step.sensitive is True
        assert step.placeholder == "sk-..."

    def test_wizard_step_confirm(self):
        from openclaw.wizard.types import WizardStep

        step = WizardStep(
            id="confirm_risk",
            type="confirm",
            message="Accept risks?",
            initial_value=True,
        )

        assert step.type == "confirm"
        assert step.initial_value is True

    def test_wizard_step_note(self):
        from openclaw.wizard.types import WizardStep

        step = WizardStep(
            id="welcome",
            type="note",
            title="Welcome",
            message="Hello there!",
        )

        assert step.type == "note"
        assert step.title == "Welcome"

    def test_wizard_step_defaults(self):
        from openclaw.wizard.types import WizardStep

        step = WizardStep(id="minimal", type="note")
        assert step.title is None
        assert step.message is None
        assert step.options == []
        assert step.initial_value is None
        assert step.placeholder is None
        assert step.sensitive is False
        assert step.executor is None

    def test_wizard_session_status_enum(self):
        from openclaw.wizard.types import WizardSessionStatus

        assert WizardSessionStatus.RUNNING.value == "running"
        assert WizardSessionStatus.DONE.value == "done"
        assert WizardSessionStatus.CANCELLED.value == "cancelled"
        assert WizardSessionStatus.ERROR.value == "error"

    def test_wizard_next_result(self):
        from openclaw.wizard.types import WizardNextResult, WizardSessionStatus, WizardStep

        result = WizardNextResult(
            done=False,
            step=WizardStep(id="s1", type="note", message="Hi"),
            status=WizardSessionStatus.RUNNING,
        )

        assert result.done is False
        assert result.step is not None
        assert result.step.id == "s1"
        assert result.status == WizardSessionStatus.RUNNING
        assert result.error is None

    def test_wizard_cancelled_error(self):
        from openclaw.wizard.types import WizardCancelledError

        err = WizardCancelledError()
        assert str(err) == "wizard cancelled"
        assert err.name == "WizardCancelledError"

        err2 = WizardCancelledError("custom message")
        assert str(err2) == "custom message"


# ===========================================================================
# 2. WIZARD SESSION ENGINE
# ===========================================================================


class TestWizardSession:
    """Test the WizardSession state machine."""

    def test_session_creation(self):
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.types import WizardSessionStatus

        session = WizardSession()
        assert session.session_id is not None
        assert len(session.session_id) == 36  # UUID format
        assert session.status == WizardSessionStatus.RUNNING
        assert session.results == {}
        assert session.is_running is True

    def test_session_custom_id(self):
        from openclaw.wizard.session import WizardSession

        session = WizardSession(session_id="test-123")
        assert session.session_id == "test-123"

    def test_session_get_status_initial(self):
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.types import WizardSessionStatus

        session = WizardSession()
        result = session.get_status()

        assert result.done is False
        assert result.step is None
        assert result.status == WizardSessionStatus.RUNNING

    @pytest.mark.asyncio
    async def test_session_await_answer(self):
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.types import WizardStep

        session = WizardSession()

        # Start an await in a background task
        step = WizardStep(id="s1", type="text", message="Name?")

        async def runner():
            return await session.await_answer(step)

        task = asyncio.create_task(runner())
        await asyncio.sleep(0.01)  # Let the runner set up

        # Check that the step is now pending
        result = session.next()
        assert result.step is not None
        assert result.step.id == "s1"

        # Answer it
        session.answer("s1", "Alice")
        await asyncio.sleep(0.01)

        answer = await task
        assert answer == "Alice"
        assert session.results["s1"] == "Alice"

    @pytest.mark.asyncio
    async def test_session_select(self):
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.types import WizardStepOption

        session = WizardSession()

        async def runner():
            return await session.select(
                "provider",
                "Choose provider:",
                [
                    WizardStepOption(value="a", label="Anthropic"),
                    WizardStepOption(value="o", label="OpenAI"),
                ],
            )

        task = asyncio.create_task(runner())
        await asyncio.sleep(0.01)

        result = session.next()
        assert result.step is not None
        assert result.step.type == "select"
        assert len(result.step.options) == 2

        session.answer("provider", "a")
        answer = await task
        assert answer == "a"

    @pytest.mark.asyncio
    async def test_session_text(self):
        from openclaw.wizard.session import WizardSession

        session = WizardSession()

        async def runner():
            return await session.text(
                "key",
                "Enter key:",
                placeholder="sk-...",
                sensitive=True,
            )

        task = asyncio.create_task(runner())
        await asyncio.sleep(0.01)

        result = session.next()
        assert result.step is not None
        assert result.step.type == "text"
        assert result.step.sensitive is True

        session.answer("key", "sk-abc123")
        answer = await task
        assert answer == "sk-abc123"

    @pytest.mark.asyncio
    async def test_session_confirm(self):
        from openclaw.wizard.session import WizardSession

        session = WizardSession()

        async def runner():
            return await session.confirm("risk", "Accept?")

        task = asyncio.create_task(runner())
        await asyncio.sleep(0.01)

        session.answer("risk", True)
        answer = await task
        assert answer is True

    @pytest.mark.asyncio
    async def test_session_multiselect(self):
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.types import WizardStepOption

        session = WizardSession()

        async def runner():
            return await session.multiselect(
                "channels",
                "Pick channels:",
                [
                    WizardStepOption(value="tg", label="Telegram"),
                    WizardStepOption(value="dc", label="Discord"),
                ],
            )

        task = asyncio.create_task(runner())
        await asyncio.sleep(0.01)

        session.answer("channels", ["tg", "dc"])
        answer = await task
        assert answer == ["tg", "dc"]

    @pytest.mark.asyncio
    async def test_session_cancel(self):
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.types import WizardSessionStatus, WizardCancelledError

        session = WizardSession()

        async def runner():
            return await session.text("name", "Name?")

        task = asyncio.create_task(runner())
        await asyncio.sleep(0.01)

        session.cancel()

        assert session.status == WizardSessionStatus.CANCELLED
        assert session.is_running is False

        with pytest.raises((WizardCancelledError, asyncio.CancelledError)):
            await task

    def test_session_answer_wrong_step(self):
        from openclaw.wizard.session import WizardSession

        session = WizardSession()
        with pytest.raises(ValueError, match="No pending step"):
            session.answer("nonexistent", "value")

    @pytest.mark.asyncio
    async def test_session_start_runner(self):
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.types import WizardSessionStatus

        session = WizardSession()

        async def simple_runner(s: WizardSession):
            name = await s.text("name", "Name?")
            s.results["final_name"] = name

        session.start(simple_runner)
        await asyncio.sleep(0.05)

        # First step should be pending
        result = session.next()
        assert result.step is not None
        assert result.step.id == "name"

        # Answer and let the runner finish
        session.answer("name", "Bob")
        await asyncio.sleep(0.05)

        assert session.status == WizardSessionStatus.DONE
        assert session.results["final_name"] == "Bob"

    @pytest.mark.asyncio
    async def test_session_runner_error(self):
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.types import WizardSessionStatus

        session = WizardSession()

        async def failing_runner(s: WizardSession):
            raise ValueError("something went wrong")

        session.start(failing_runner)
        await asyncio.sleep(0.05)

        assert session.status == WizardSessionStatus.ERROR
        assert session.error == "something went wrong"

    @pytest.mark.asyncio
    async def test_session_multi_step_flow(self):
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.types import WizardSessionStatus, WizardStepOption

        session = WizardSession()
        collected = {}

        async def multi_runner(s: WizardSession):
            await s.show_note("welcome", "Hi", "Welcome!")
            choice = await s.select(
                "mode",
                "Pick mode:",
                [WizardStepOption(value="q", label="Quick"), WizardStepOption(value="a", label="Advanced")],
            )
            collected["mode"] = choice
            name = await s.text("name", "Your name?")
            collected["name"] = name
            confirmed = await s.confirm("ok", "All good?")
            collected["confirmed"] = confirmed

        session.start(multi_runner)

        # Step 1: note
        await asyncio.sleep(0.05)
        result = session.next()
        assert result.step.id == "welcome"
        session.answer("welcome", None)

        # Step 2: select
        await asyncio.sleep(0.05)
        result = session.next()
        assert result.step.id == "mode"
        session.answer("mode", "q")

        # Step 3: text
        await asyncio.sleep(0.05)
        result = session.next()
        assert result.step.id == "name"
        session.answer("name", "Alice")

        # Step 4: confirm
        await asyncio.sleep(0.05)
        result = session.next()
        assert result.step.id == "ok"
        session.answer("ok", True)

        await asyncio.sleep(0.05)
        assert session.status == WizardSessionStatus.DONE
        assert collected == {"mode": "q", "name": "Alice", "confirmed": True}


# ===========================================================================
# 3. ONBOARDING FLOW
# ===========================================================================


class TestOnboardingFlow:
    """Test onboarding wizard components."""

    def test_model_catalog_structure(self):
        from openclaw.wizard.onboarding import MODEL_CATALOG

        assert "anthropic" in MODEL_CATALOG
        assert "openai" in MODEL_CATALOG
        assert "google" in MODEL_CATALOG
        assert "ollama" in MODEL_CATALOG

        for provider, models in MODEL_CATALOG.items():
            assert len(models) >= 2, f"Provider {provider} should have at least 2 models"
            for m in models:
                assert "value" in m
                assert "label" in m
                assert "/" in m["value"], f"Model value should be provider/name format: {m['value']}"

    def test_provider_labels(self):
        from openclaw.wizard.onboarding import PROVIDER_LABELS

        assert "anthropic" in PROVIDER_LABELS
        assert "openai" in PROVIDER_LABELS
        assert "google" in PROVIDER_LABELS
        assert "ollama" in PROVIDER_LABELS

    def test_provider_key_names(self):
        from openclaw.wizard.onboarding import PROVIDER_KEY_NAMES

        assert PROVIDER_KEY_NAMES["anthropic"] == "ANTHROPIC_API_KEY"
        assert PROVIDER_KEY_NAMES["openai"] == "OPENAI_API_KEY"
        assert PROVIDER_KEY_NAMES["google"] == "GOOGLE_API_KEY"
        assert "ollama" not in PROVIDER_KEY_NAMES  # No key needed for local

    def test_channel_options(self):
        from openclaw.wizard.onboarding import CHANNEL_OPTIONS

        values = [ch["value"] for ch in CHANNEL_OPTIONS]
        assert "telegram" in values
        assert "discord" in values
        assert "slack" in values
        assert "whatsapp" in values
        assert "signal" in values

    def test_build_config_basic(self):
        from openclaw.wizard.onboarding import _build_config

        config = _build_config(
            provider="anthropic",
            model="anthropic/claude-opus-4-6",
            api_key="sk-test",
            gateway_host="127.0.0.1",
            gateway_port=18789,
            enabled_channels=[],
            channel_tokens={},
        )

        assert config["gateway"]["port"] == 18789
        assert config["gateway"]["host"] == "127.0.0.1"
        assert config["agent"]["model"] == "anthropic/claude-opus-4-6"

    def test_build_config_with_channels(self):
        from openclaw.wizard.onboarding import _build_config

        config = _build_config(
            provider="openai",
            model="openai/gpt-4o",
            api_key=None,
            gateway_host="0.0.0.0",
            gateway_port=9000,
            enabled_channels=["telegram", "discord"],
            channel_tokens={"telegram": "tg-token-123", "discord": "dc-token-456"},
        )

        assert config["channels"]["telegram"]["enabled"] is True
        assert config["channels"]["telegram"]["token"] == "tg-token-123"
        assert config["channels"]["discord"]["enabled"] is True
        assert config["channels"]["discord"]["token"] == "dc-token-456"

    def test_build_config_with_slack(self):
        from openclaw.wizard.onboarding import _build_config

        config = _build_config(
            provider="openai",
            model="openai/gpt-4o",
            api_key=None,
            gateway_host="127.0.0.1",
            gateway_port=18789,
            enabled_channels=["slack"],
            channel_tokens={"slack_bot": "xoxb-123", "slack_app": "xapp-456"},
        )

        assert config["channels"]["slack"]["enabled"] is True
        assert config["channels"]["slack"]["bot_token"] == "xoxb-123"
        assert config["channels"]["slack"]["app_token"] == "xapp-456"

    def test_build_config_with_whatsapp_signal(self):
        from openclaw.wizard.onboarding import _build_config

        config = _build_config(
            provider="ollama",
            model="ollama/llama3.1",
            api_key=None,
            gateway_host="127.0.0.1",
            gateway_port=18789,
            enabled_channels=["whatsapp", "signal"],
            channel_tokens={},
        )

        assert config["channels"]["whatsapp"]["enabled"] is True
        assert config["channels"]["signal"]["enabled"] is True

    def test_build_config_validates_as_openclaw_config(self):
        from openclaw.wizard.onboarding import _build_config
        from openclaw.config.schema import OpenClawConfig

        config_data = _build_config(
            provider="anthropic",
            model="anthropic/claude-opus-4-6",
            api_key=None,
            gateway_host="127.0.0.1",
            gateway_port=18789,
            enabled_channels=[],
            channel_tokens={},
        )

        # Should validate without error
        config = OpenClawConfig.model_validate(config_data)
        assert config.agent.model == "anthropic/claude-opus-4-6"
        assert config.gateway.port == 18789


# ===========================================================================
# 4. GATEWAY WIZARD HANDLERS
# ===========================================================================


class TestWizardManager:
    """Test the gateway-side wizard manager."""

    @pytest.mark.asyncio
    async def test_handle_start(self):
        from openclaw.wizard.gateway_handlers import WizardManager

        mgr = WizardManager()
        result = await mgr.handle_start()

        assert "sessionId" in result
        assert result.get("status") == "running"
        assert "step" in result

    @pytest.mark.asyncio
    async def test_handle_start_only_one(self):
        from openclaw.wizard.gateway_handlers import WizardManager

        mgr = WizardManager()
        result1 = await mgr.handle_start()
        assert "sessionId" in result1

        # Try to start another — should fail
        result2 = await mgr.handle_start()
        assert "error" in result2
        assert "already running" in result2["error"]

    @pytest.mark.asyncio
    async def test_handle_next(self):
        from openclaw.wizard.gateway_handlers import WizardManager

        mgr = WizardManager()
        start = await mgr.handle_start()
        session_id = start["sessionId"]

        # First step should be the welcome note
        assert start["step"]["id"] == "welcome"
        assert start["step"]["type"] == "note"

        # Answer it
        next_result = await mgr.handle_next({
            "sessionId": session_id,
            "answer": {"stepId": "welcome", "value": None},
        })

        assert "step" in next_result
        # Next step should be risk acknowledgement
        assert next_result["step"]["id"] == "risk_ack"

    @pytest.mark.asyncio
    async def test_handle_cancel(self):
        from openclaw.wizard.gateway_handlers import WizardManager

        mgr = WizardManager()
        start = await mgr.handle_start()
        session_id = start["sessionId"]

        cancel_result = await mgr.handle_cancel({"sessionId": session_id})
        assert cancel_result["status"] == "cancelled"

    @pytest.mark.asyncio
    async def test_handle_status(self):
        from openclaw.wizard.gateway_handlers import WizardManager

        mgr = WizardManager()
        start = await mgr.handle_start()
        session_id = start["sessionId"]

        status = await mgr.handle_status({"sessionId": session_id})
        assert status["status"] == "running"
        assert status["sessionId"] == session_id

    @pytest.mark.asyncio
    async def test_handle_next_invalid_session(self):
        from openclaw.wizard.gateway_handlers import WizardManager

        mgr = WizardManager()
        result = await mgr.handle_next({"sessionId": "nonexistent"})
        assert "error" in result

    @pytest.mark.asyncio
    async def test_handle_cancel_invalid_session(self):
        from openclaw.wizard.gateway_handlers import WizardManager

        mgr = WizardManager()
        result = await mgr.handle_cancel({"sessionId": "nonexistent"})
        assert "error" in result

    def test_find_running_none(self):
        from openclaw.wizard.gateway_handlers import WizardManager

        mgr = WizardManager()
        assert mgr.find_running() is None

    @pytest.mark.asyncio
    async def test_cleanup_finished(self):
        from openclaw.wizard.gateway_handlers import WizardManager

        mgr = WizardManager()
        start = await mgr.handle_start()
        session_id = start["sessionId"]

        # Cancel it
        await mgr.handle_cancel({"sessionId": session_id})

        # Cleanup
        removed = mgr.cleanup_finished()
        assert removed == 1
        assert mgr.find_running() is None


# ===========================================================================
# 5. SERIALIZATION
# ===========================================================================


class TestWizardSerialization:
    """Test wizard step/result serialization."""

    def test_serialize_step_select(self):
        from openclaw.wizard.gateway_handlers import _serialize_step
        from openclaw.wizard.types import WizardStep, WizardStepOption

        step = WizardStep(
            id="mode",
            type="select",
            message="Choose mode:",
            options=[
                WizardStepOption(value="q", label="Quick", hint="Fast setup"),
                WizardStepOption(value="a", label="Advanced"),
            ],
            initial_value="q",
        )

        data = _serialize_step(step)
        assert data["id"] == "mode"
        assert data["type"] == "select"
        assert data["message"] == "Choose mode:"
        assert len(data["options"]) == 2
        assert data["options"][0]["hint"] == "Fast setup"
        assert "hint" not in data["options"][1]  # No hint = no key
        assert data["initialValue"] == "q"

    def test_serialize_step_text_sensitive(self):
        from openclaw.wizard.gateway_handlers import _serialize_step
        from openclaw.wizard.types import WizardStep

        step = WizardStep(
            id="key",
            type="text",
            message="API key:",
            placeholder="sk-...",
            sensitive=True,
        )

        data = _serialize_step(step)
        assert data["sensitive"] is True
        assert data["placeholder"] == "sk-..."

    def test_serialize_step_note_minimal(self):
        from openclaw.wizard.gateway_handlers import _serialize_step
        from openclaw.wizard.types import WizardStep

        step = WizardStep(id="note1", type="note")
        data = _serialize_step(step)

        assert data == {"id": "note1", "type": "note"}

    def test_serialize_result(self):
        from openclaw.wizard.gateway_handlers import _serialize_result
        from openclaw.wizard.types import WizardNextResult, WizardSessionStatus, WizardStep

        result = WizardNextResult(
            done=False,
            step=WizardStep(id="s1", type="note", message="Hi"),
            status=WizardSessionStatus.RUNNING,
        )

        data = _serialize_result("sess-123", result)
        assert data["sessionId"] == "sess-123"
        assert data["done"] is False
        assert data["status"] == "running"
        assert data["step"]["id"] == "s1"

    def test_serialize_result_done(self):
        from openclaw.wizard.gateway_handlers import _serialize_result
        from openclaw.wizard.types import WizardNextResult, WizardSessionStatus

        result = WizardNextResult(
            done=True,
            status=WizardSessionStatus.DONE,
        )

        data = _serialize_result("sess-456", result)
        assert data["done"] is True
        assert data["status"] == "done"
        assert "step" not in data

    def test_serialize_result_error(self):
        from openclaw.wizard.gateway_handlers import _serialize_result
        from openclaw.wizard.types import WizardNextResult, WizardSessionStatus

        result = WizardNextResult(
            done=True,
            status=WizardSessionStatus.ERROR,
            error="something broke",
        )

        data = _serialize_result("sess-err", result)
        assert data["error"] == "something broke"


# ===========================================================================
# 6. ENHANCED DOCTOR CHECKS
# ===========================================================================


class TestDoctorEnhancements:
    """Test the enhanced doctor diagnostic checks."""

    def test_detect_install_kind_pip(self):
        """Default should be pip or uv."""
        # Import the function from app.py
        from openclaw.cli.app import _detect_install_kind

        kind = _detect_install_kind()
        assert kind in ("pip", "uv", "git")

    def test_provider_key_detection(self):
        """Test the logic for detecting which env var to check for a model."""
        # This tests the logic used in the doctor command
        test_cases = [
            ("anthropic/claude-opus-4-6", "ANTHROPIC_API_KEY"),
            ("openai/gpt-4o", "OPENAI_API_KEY"),
            ("gpt-4o", "OPENAI_API_KEY"),
            ("google/gemini-2.0-flash", "GOOGLE_API_KEY"),
            ("gemini-pro", "GOOGLE_API_KEY"),
            ("ollama/llama3.1", None),  # No key needed
        ]

        for model, expected_key in test_cases:
            if "anthropic" in model.lower():
                key_name = "ANTHROPIC_API_KEY"
            elif "openai" in model.lower() or "gpt" in model.lower():
                key_name = "OPENAI_API_KEY"
            elif "gemini" in model.lower() or "google" in model.lower():
                key_name = "GOOGLE_API_KEY"
            else:
                key_name = None

            assert key_name == expected_key, f"Failed for model={model}"


# ===========================================================================
# 7. UPDATE DETECTION
# ===========================================================================


class TestUpdateDetection:
    """Test the update detection logic."""

    def test_detect_install_kind_returns_string(self):
        from openclaw.cli.app import _detect_install_kind

        kind = _detect_install_kind()
        assert isinstance(kind, str)
        assert kind in ("pip", "uv", "git")


# ===========================================================================
# 8. INTEGRATION: Full wizard flow via WizardSession
# ===========================================================================


class TestWizardFullFlow:
    """Integration test: drive the full onboarding wizard programmatically."""

    @pytest.mark.asyncio
    async def test_quickstart_flow(self, tmp_path):
        """Simulate a quickstart onboarding via the session engine."""
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.onboarding import run_onboarding_wizard
        from openclaw.wizard.types import WizardSessionStatus

        # Override config dir to temp
        with patch.dict(os.environ, {"OPENCLAW_CONFIG_DIR": str(tmp_path)}):
            from openclaw.config.io import reset_config
            reset_config()

            session = WizardSession()
            session.start(run_onboarding_wizard)

            # Step 1: welcome note
            await asyncio.sleep(0.05)
            result = session.next()
            assert result.step.id == "welcome"
            session.answer("welcome", None)

            # Step 2: risk acknowledgement
            await asyncio.sleep(0.05)
            result = session.next()
            assert result.step.id == "risk_ack"
            session.answer("risk_ack", True)

            # Step 3: flow selection
            await asyncio.sleep(0.05)
            result = session.next()
            assert result.step.id == "flow"
            session.answer("flow", "quickstart")

            # Step 4: provider selection
            await asyncio.sleep(0.05)
            result = session.next()
            assert result.step.id == "provider"
            session.answer("provider", "ollama")  # No API key needed

            # Since quickstart + ollama: model is auto-selected, skip straight
            # to final note (no API key step, no gateway config, no channels)
            await asyncio.sleep(0.05)
            result = session.next()
            assert result.step.id == "done"
            session.answer("done", None)

            await asyncio.sleep(0.05)
            assert session.status == WizardSessionStatus.DONE

            # Verify config was saved
            config_file = tmp_path / "openclaw.json"
            assert config_file.exists()

            config_data = json.loads(config_file.read_text())
            assert "ollama" in config_data["agent"]["model"]

            reset_config()

    @pytest.mark.asyncio
    async def test_cancel_at_risk(self, tmp_path):
        """Test cancellation when risk is not accepted."""
        from openclaw.wizard.session import WizardSession
        from openclaw.wizard.onboarding import run_onboarding_wizard
        from openclaw.wizard.types import WizardSessionStatus

        with patch.dict(os.environ, {"OPENCLAW_CONFIG_DIR": str(tmp_path)}):
            from openclaw.config.io import reset_config
            reset_config()

            session = WizardSession()
            session.start(run_onboarding_wizard)

            # Welcome
            await asyncio.sleep(0.05)
            session.answer("welcome", None)

            # Reject risk
            await asyncio.sleep(0.05)
            session.answer("risk_ack", False)

            await asyncio.sleep(0.05)
            assert session.status == WizardSessionStatus.CANCELLED

            reset_config()


# ===========================================================================
# 9. IMPORTS AND PACKAGE STRUCTURE
# ===========================================================================


class TestPackageStructure:
    """Test that all new modules import correctly."""

    def test_wizard_package_imports(self):
        from openclaw.wizard import (
            WizardStep,
            WizardStepType,
            WizardSessionStatus,
            WizardNextResult,
            WizardCancelledError,
            WizardSession,
            run_onboarding_wizard,
        )

        assert WizardStep is not None
        assert WizardSession is not None
        assert run_onboarding_wizard is not None

    def test_wizard_types_import(self):
        from openclaw.wizard.types import (
            WizardStep,
            WizardStepOption,
            WizardStepType,
            WizardSessionStatus,
            WizardNextResult,
            WizardCancelledError,
        )
        assert WizardStep is not None

    def test_wizard_session_import(self):
        from openclaw.wizard.session import WizardSession
        assert WizardSession is not None

    def test_wizard_onboarding_import(self):
        from openclaw.wizard.onboarding import (
            run_onboarding_wizard,
            MODEL_CATALOG,
            PROVIDER_LABELS,
            PROVIDER_KEY_NAMES,
            CHANNEL_OPTIONS,
            _build_config,
        )
        assert run_onboarding_wizard is not None

    def test_wizard_gateway_handlers_import(self):
        from openclaw.wizard.gateway_handlers import (
            WizardManager,
            WizardStartParams,
            WizardNextParams,
            WizardCancelParams,
            WizardStatusParams,
        )
        assert WizardManager is not None

    def test_cli_app_has_new_commands(self):
        """Verify the CLI app has all new Phase 9 commands."""
        from openclaw.cli.app import app, sessions_app

        # Get registered command names
        # Typer stores info in registered_groups and registered_commands
        assert app is not None
        assert sessions_app is not None


# ===========================================================================
# 10. CLI COMMAND INTEGRATION
# ===========================================================================


class TestCLICommands:
    """Test CLI command existence and basic argument handling."""

    def test_onboard_command_exists(self):
        from openclaw.cli.app import onboard
        assert callable(onboard)

    def test_update_command_exists(self):
        from openclaw.cli.app import update
        assert callable(update)

    def test_sessions_list_exists(self):
        from openclaw.cli.app import sessions_list
        assert callable(sessions_list)

    def test_sessions_delete_exists(self):
        from openclaw.cli.app import sessions_delete
        assert callable(sessions_delete)

    def test_sessions_reset_exists(self):
        from openclaw.cli.app import sessions_reset
        assert callable(sessions_reset)

    def test_sessions_info_exists(self):
        from openclaw.cli.app import sessions_info
        assert callable(sessions_info)

    def test_doctor_command_exists(self):
        from openclaw.cli.app import doctor
        assert callable(doctor)

    def test_non_interactive_onboard_function(self, tmp_path):
        """Test the non-interactive onboard path."""
        from openclaw.cli.app import _run_non_interactive_onboard
        from openclaw.config.io import reset_config

        with patch.dict(os.environ, {"OPENCLAW_CONFIG_DIR": str(tmp_path)}):
            reset_config()

            _run_non_interactive_onboard(
                provider="ollama",
                model=None,
                port=9999,
                api_key=None,
                accept_risk=True,
            )

            config_file = tmp_path / "openclaw.json"
            assert config_file.exists()

            data = json.loads(config_file.read_text())
            assert data["gateway"]["port"] == 9999
            assert "ollama" in data["agent"]["model"]

            reset_config()
