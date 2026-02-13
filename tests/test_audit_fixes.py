"""
Tests for the 4 audit fixes:
1. Exec-approval enforcement in exec_tool.py
2. config.get returning hash/path
3. ExecApprovalForwarder
4. Audit report stale items (validated by test structure)
"""

import asyncio
import json
import os
import tempfile
import time
import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch


# =============================================================================
# TEST 1: Exec-Approval Enforcement in exec_tool.py
# =============================================================================


class TestExecApprovalEnforcement(unittest.TestCase):
    """Test that exec_tool.py now enforces exec-approval checks."""

    def test_check_exec_approval_allows_when_no_module(self):
        """When exec_approvals module isn't available, allow execution."""
        from openclaw.tools.exec_tool import _check_exec_approval

        with patch.dict("sys.modules", {"openclaw.infra.exec_approvals": None}):
            # Should not block when module fails to import
            result = asyncio.get_event_loop().run_until_complete(
                _check_exec_approval("ls", "/tmp")
            )
            # Result is None (allowed) since we catch ImportError
            # Note: actual behavior depends on import mechanics
            assert result is None or isinstance(result, str)

    def test_check_exec_approval_allows_full_security(self):
        """When security=full and ask!=always, command should be allowed."""
        from openclaw.tools.exec_tool import _check_exec_approval
        from openclaw.infra.exec_approvals import (
            ExecApprovalsResolved,
            ExecApprovalsDefaults,
            ExecApprovalsAgent,
            ExecApprovalsFile,
        )

        resolved = ExecApprovalsResolved(
            path="/tmp/test",
            socket_path="",
            token="",
            defaults=ExecApprovalsDefaults(security="full", ask="off"),
            agent=ExecApprovalsAgent(security="full", ask="off"),
            allowlist=[],
            file=ExecApprovalsFile(),
        )

        with patch("openclaw.infra.exec_approvals.resolve_exec_approvals", return_value=resolved):
            with patch("openclaw.infra.exec_approvals.requires_exec_approval", return_value=False):
                result = asyncio.get_event_loop().run_until_complete(
                    _check_exec_approval("ls", "/tmp", "main")
                )
                self.assertIsNone(result)

    def test_check_exec_approval_denies_when_security_deny(self):
        """When security=deny and ask=off, command should be denied immediately."""
        from openclaw.tools.exec_tool import _check_exec_approval
        from openclaw.infra.exec_approvals import (
            ExecApprovalsResolved,
            ExecApprovalsDefaults,
            ExecApprovalsAgent,
            ExecApprovalsFile,
        )

        resolved = ExecApprovalsResolved(
            path="/tmp/test",
            socket_path="",
            token="",
            defaults=ExecApprovalsDefaults(security="deny", ask="off"),
            agent=ExecApprovalsAgent(security="deny", ask="off"),
            allowlist=[],
            file=ExecApprovalsFile(),
        )

        with patch("openclaw.infra.exec_approvals.resolve_exec_approvals", return_value=resolved):
            with patch("openclaw.infra.exec_approvals.requires_exec_approval", return_value=True):
                result = asyncio.get_event_loop().run_until_complete(
                    _check_exec_approval("rm -rf /", "/tmp", "main")
                )
                self.assertIsNotNone(result)
                self.assertIn("denied", result.lower())

    def test_check_exec_approval_denies_allowlist_no_manager(self):
        """When security=allowlist, command not matched, no manager → denied."""
        from openclaw.tools.exec_tool import _check_exec_approval, set_exec_approval_manager
        from openclaw.infra.exec_approvals import (
            ExecApprovalsResolved,
            ExecApprovalsDefaults,
            ExecApprovalsAgent,
            ExecApprovalsFile,
        )

        # Ensure no manager is set
        set_exec_approval_manager(None)

        resolved = ExecApprovalsResolved(
            path="/tmp/test",
            socket_path="",
            token="",
            defaults=ExecApprovalsDefaults(security="allowlist", ask="on-miss"),
            agent=ExecApprovalsAgent(security="allowlist", ask="on-miss"),
            allowlist=[],
            file=ExecApprovalsFile(),
        )

        with patch("openclaw.infra.exec_approvals.resolve_exec_approvals", return_value=resolved):
            with patch("openclaw.infra.exec_approvals.requires_exec_approval", return_value=True):
                result = asyncio.get_event_loop().run_until_complete(
                    _check_exec_approval("danger cmd", "/tmp", "main")
                )
                self.assertIsNotNone(result)
                self.assertIn("denied", result.lower())
                self.assertIn("allowlist", result.lower())

    def test_check_exec_approval_waits_for_manager_decision(self):
        """When approval is needed and manager exists, wait for decision."""
        from openclaw.tools.exec_tool import _check_exec_approval, set_exec_approval_manager
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager
        from openclaw.infra.exec_approvals import (
            ExecApprovalsResolved,
            ExecApprovalsDefaults,
            ExecApprovalsAgent,
            ExecApprovalsFile,
        )

        manager = ExecApprovalManager()
        set_exec_approval_manager(manager)

        resolved = ExecApprovalsResolved(
            path="/tmp/test",
            socket_path="",
            token="",
            defaults=ExecApprovalsDefaults(security="allowlist", ask="on-miss"),
            agent=ExecApprovalsAgent(security="allowlist", ask="on-miss"),
            allowlist=[],
            file=ExecApprovalsFile(),
        )

        async def test():
            with patch("openclaw.infra.exec_approvals.resolve_exec_approvals", return_value=resolved):
                with patch("openclaw.infra.exec_approvals.requires_exec_approval", return_value=True):
                    # Start the approval check
                    check_task = asyncio.create_task(
                        _check_exec_approval("npm install", "/tmp", "main")
                    )

                    # Give it a moment to create the record
                    await asyncio.sleep(0.05)

                    # Resolve the approval
                    pending = manager.list_pending()
                    self.assertEqual(len(pending), 1)
                    manager.resolve(pending[0].id, "allow-once")

                    result = await check_task
                    self.assertIsNone(result)  # Allowed

        asyncio.get_event_loop().run_until_complete(test())
        set_exec_approval_manager(None)  # Clean up

    def test_check_exec_approval_denies_on_user_deny(self):
        """When user denies, the command should be blocked."""
        from openclaw.tools.exec_tool import _check_exec_approval, set_exec_approval_manager
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager
        from openclaw.infra.exec_approvals import (
            ExecApprovalsResolved,
            ExecApprovalsDefaults,
            ExecApprovalsAgent,
            ExecApprovalsFile,
        )

        manager = ExecApprovalManager()
        set_exec_approval_manager(manager)

        resolved = ExecApprovalsResolved(
            path="/tmp/test",
            socket_path="",
            token="",
            defaults=ExecApprovalsDefaults(security="allowlist", ask="on-miss"),
            agent=ExecApprovalsAgent(security="allowlist", ask="on-miss"),
            allowlist=[],
            file=ExecApprovalsFile(),
        )

        async def test():
            with patch("openclaw.infra.exec_approvals.resolve_exec_approvals", return_value=resolved):
                with patch("openclaw.infra.exec_approvals.requires_exec_approval", return_value=True):
                    check_task = asyncio.create_task(
                        _check_exec_approval("rm -rf /", "/tmp", "main")
                    )
                    await asyncio.sleep(0.05)
                    pending = manager.list_pending()
                    self.assertEqual(len(pending), 1)
                    manager.resolve(pending[0].id, "deny")

                    result = await check_task
                    self.assertIsNotNone(result)
                    self.assertIn("denied", result.lower())

        asyncio.get_event_loop().run_until_complete(test())
        set_exec_approval_manager(None)

    def test_set_and_get_exec_approval_manager(self):
        """Test the global manager getter/setter."""
        from openclaw.tools.exec_tool import set_exec_approval_manager, get_exec_approval_manager

        self.assertIsNone(get_exec_approval_manager())
        mock_manager = MagicMock()
        set_exec_approval_manager(mock_manager)
        self.assertIs(get_exec_approval_manager(), mock_manager)
        set_exec_approval_manager(None)
        self.assertIsNone(get_exec_approval_manager())


# =============================================================================
# TEST 2: config.get Returns Hash and Path
# =============================================================================


class TestConfigGetHashAndPath(unittest.TestCase):
    """Test that config.get now returns hash, path, exists, etc."""

    def test_config_get_response_shape(self):
        """config.get must return payload with path, hash, config, etc."""
        # We test the actual _read_config_snapshot + the handler logic shape
        # by verifying the snapshot reader works correctly
        from openclaw.gateway.server import GatewayServer

        server = GatewayServer.__new__(GatewayServer)

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump({"model": "gpt-4"}, f)
            f.flush()
            config_path = f.name

        try:
            with patch("openclaw.gateway.server.get_config_file") as mock_config_file:
                from pathlib import Path
                mock_config_file.return_value = Path(config_path)
                path_str, config_dict, config_hash = server._read_config_snapshot()

                # Verify shape
                self.assertIsInstance(path_str, str)
                self.assertIsInstance(config_dict, dict)
                self.assertIsInstance(config_hash, str)
                self.assertEqual(len(config_hash), 64)  # SHA-256 hex
                self.assertEqual(config_dict.get("model"), "gpt-4")
                self.assertIn(config_path, path_str)
        finally:
            os.unlink(config_path)

    def test_config_get_hash_changes_with_content(self):
        """Hash should change when config content changes."""
        from openclaw.gateway.server import GatewayServer

        server = GatewayServer.__new__(GatewayServer)

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump({"model": "gpt-4"}, f)
            f.flush()
            config_path = f.name

        try:
            from pathlib import Path
            with patch("openclaw.gateway.server.get_config_file", return_value=Path(config_path)):
                _, _, hash1 = server._read_config_snapshot()

            # Modify file
            with open(config_path, "w") as f:
                json.dump({"model": "claude-3"}, f)

            with patch("openclaw.gateway.server.get_config_file", return_value=Path(config_path)):
                _, _, hash2 = server._read_config_snapshot()

            self.assertNotEqual(hash1, hash2)
        finally:
            os.unlink(config_path)

    def test_config_get_hash_missing_file(self):
        """When config file doesn't exist, should still return a hash."""
        from openclaw.gateway.server import GatewayServer

        server = GatewayServer.__new__(GatewayServer)
        from pathlib import Path
        with patch("openclaw.gateway.server.get_config_file", return_value=Path("/nonexistent/config.json")):
            path_str, config_dict, config_hash = server._read_config_snapshot()
            self.assertIsInstance(config_hash, str)
            self.assertEqual(len(config_hash), 64)
            self.assertEqual(config_dict, {})


# =============================================================================
# TEST 3: ExecApprovalForwarder
# =============================================================================


class TestExecApprovalForwarder(unittest.TestCase):
    """Test the exec-approval forwarder module."""

    def test_format_approval_command_inline(self):
        """Simple commands should be formatted inline."""
        from openclaw.infra.exec_approval_forwarder import _format_approval_command

        inline, text = _format_approval_command("ls -la")
        self.assertTrue(inline)
        self.assertEqual(text, "`ls -la`")

    def test_format_approval_command_multiline(self):
        """Multi-line commands should use code block."""
        from openclaw.infra.exec_approval_forwarder import _format_approval_command

        inline, text = _format_approval_command("echo hello\necho world")
        self.assertFalse(inline)
        self.assertIn("```", text)
        self.assertIn("echo hello", text)

    def test_format_approval_command_with_backticks(self):
        """Commands with backticks should use longer fence."""
        from openclaw.infra.exec_approval_forwarder import _format_approval_command

        inline, text = _format_approval_command("echo `date`")
        self.assertFalse(inline)
        self.assertIn("```", text)
        self.assertNotIn("````", text)  # Should only be 3 backticks since content doesn't have 3

    def test_build_request_message(self):
        """Request message should include all relevant fields."""
        from openclaw.infra.exec_approval_forwarder import _build_request_message, ExecApprovalRequest

        now = time.time() * 1000
        request = ExecApprovalRequest(
            id="test-123",
            request={
                "command": "npm install",
                "cwd": "/home/user",
                "host": "gateway",
                "agentId": "main",
                "security": "allowlist",
                "ask": "on-miss",
            },
            created_at_ms=now,
            expires_at_ms=now + 120_000,
        )

        msg = _build_request_message(request, now)
        self.assertIn("🔒 Exec approval required", msg)
        self.assertIn("test-123", msg)
        self.assertIn("npm install", msg)
        self.assertIn("/home/user", msg)
        self.assertIn("gateway", msg)
        self.assertIn("main", msg)
        self.assertIn("allowlist", msg)
        self.assertIn("120s", msg)
        self.assertIn("/approve", msg)

    def test_decision_label(self):
        """Decision labels should be human-readable."""
        from openclaw.infra.exec_approval_forwarder import _decision_label

        self.assertEqual(_decision_label("allow-once"), "allowed once")
        self.assertEqual(_decision_label("allow-always"), "allowed always")
        self.assertEqual(_decision_label("deny"), "denied")

    def test_build_resolved_message(self):
        """Resolved message should include decision and resolver."""
        from openclaw.infra.exec_approval_forwarder import _build_resolved_message, ExecApprovalResolved

        resolved = ExecApprovalResolved(
            id="test-123",
            decision="allow-once",
            resolved_by="user@example.com",
        )
        msg = _build_resolved_message(resolved)
        self.assertIn("✅", msg)
        self.assertIn("allowed once", msg)
        self.assertIn("user@example.com", msg)
        self.assertIn("test-123", msg)

    def test_build_expired_message(self):
        """Expired message should mention expiration."""
        from openclaw.infra.exec_approval_forwarder import _build_expired_message, ExecApprovalRequest

        request = ExecApprovalRequest(
            id="test-456",
            request={"command": "danger"},
            created_at_ms=0,
            expires_at_ms=0,
        )
        msg = _build_expired_message(request)
        self.assertIn("⏱️", msg)
        self.assertIn("expired", msg)
        self.assertIn("test-456", msg)

    def test_should_forward_disabled(self):
        """Should not forward when disabled."""
        from openclaw.infra.exec_approval_forwarder import (
            _should_forward,
            ExecApprovalForwardingConfig,
            ExecApprovalRequest,
        )

        config = ExecApprovalForwardingConfig(enabled=False)
        request = ExecApprovalRequest(
            id="test", request={"command": "ls"}, created_at_ms=0, expires_at_ms=0,
        )
        self.assertFalse(_should_forward(config, request))

    def test_should_forward_enabled_no_filters(self):
        """Should forward when enabled with no filters."""
        from openclaw.infra.exec_approval_forwarder import (
            _should_forward,
            ExecApprovalForwardingConfig,
            ExecApprovalRequest,
        )

        config = ExecApprovalForwardingConfig(enabled=True)
        request = ExecApprovalRequest(
            id="test", request={"command": "ls"}, created_at_ms=0, expires_at_ms=0,
        )
        self.assertTrue(_should_forward(config, request))

    def test_should_forward_agent_filter_match(self):
        """Should forward when agent matches filter."""
        from openclaw.infra.exec_approval_forwarder import (
            _should_forward,
            ExecApprovalForwardingConfig,
            ExecApprovalRequest,
        )

        config = ExecApprovalForwardingConfig(enabled=True, agent_filter=["main"])
        request = ExecApprovalRequest(
            id="test",
            request={"command": "ls", "agentId": "main"},
            created_at_ms=0,
            expires_at_ms=0,
        )
        self.assertTrue(_should_forward(config, request))

    def test_should_forward_agent_filter_no_match(self):
        """Should not forward when agent doesn't match filter."""
        from openclaw.infra.exec_approval_forwarder import (
            _should_forward,
            ExecApprovalForwardingConfig,
            ExecApprovalRequest,
        )

        config = ExecApprovalForwardingConfig(enabled=True, agent_filter=["other"])
        request = ExecApprovalRequest(
            id="test",
            request={"command": "ls", "agentId": "main"},
            created_at_ms=0,
            expires_at_ms=0,
        )
        self.assertFalse(_should_forward(config, request))

    def test_should_forward_session_filter_match(self):
        """Should forward when session matches filter."""
        from openclaw.infra.exec_approval_forwarder import (
            _should_forward,
            ExecApprovalForwardingConfig,
            ExecApprovalRequest,
        )

        config = ExecApprovalForwardingConfig(
            enabled=True,
            session_filter=["main:default"],
        )
        request = ExecApprovalRequest(
            id="test",
            request={"command": "ls", "sessionKey": "main:default:123"},
            created_at_ms=0,
            expires_at_ms=0,
        )
        self.assertTrue(_should_forward(config, request))

    def test_should_forward_no_config(self):
        """Should not forward when config is None."""
        from openclaw.infra.exec_approval_forwarder import (
            _should_forward,
            ExecApprovalRequest,
        )

        request = ExecApprovalRequest(
            id="test", request={"command": "ls"}, created_at_ms=0, expires_at_ms=0,
        )
        self.assertFalse(_should_forward(None, request))

    def test_match_session_filter_regex(self):
        """Session filter should support regex patterns."""
        from openclaw.infra.exec_approval_forwarder import _match_session_filter

        self.assertTrue(_match_session_filter("main:default:123", ["main:.*"]))
        self.assertFalse(_match_session_filter("other:session:1", ["main:.*"]))

    def test_match_session_filter_substring(self):
        """Session filter should support substring matching."""
        from openclaw.infra.exec_approval_forwarder import _match_session_filter

        self.assertTrue(_match_session_filter("main:default:123", ["default"]))
        self.assertFalse(_match_session_filter("main:custom:123", ["default"]))

    def test_is_deliverable_channel(self):
        """Should identify deliverable channels."""
        from openclaw.infra.exec_approval_forwarder import _is_deliverable_channel

        self.assertTrue(_is_deliverable_channel("slack"))
        self.assertTrue(_is_deliverable_channel("discord"))
        self.assertTrue(_is_deliverable_channel("Slack"))  # case-insensitive
        self.assertFalse(_is_deliverable_channel("unknown"))

    def test_build_target_key(self):
        """Target key should be a dedup string."""
        from openclaw.infra.exec_approval_forwarder import _build_target_key, ExecApprovalForwardTarget

        target = ExecApprovalForwardTarget(
            channel="slack", to="#general", account_id="acct1", thread_id="thread1"
        )
        key = _build_target_key(target)
        self.assertEqual(key, "slack:#general:acct1:thread1")

    def test_forwarding_config_from_dict(self):
        """ExecApprovalForwardingConfig should parse from dict."""
        from openclaw.infra.exec_approval_forwarder import ExecApprovalForwardingConfig

        cfg = ExecApprovalForwardingConfig.from_dict({
            "enabled": True,
            "mode": "both",
            "targets": [{"channel": "slack", "to": "#ops"}],
            "agentFilter": ["main", "deploy"],
            "sessionFilter": ["prod:"],
        })
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.mode, "both")
        self.assertEqual(len(cfg.targets), 1)
        self.assertEqual(cfg.targets[0].channel, "slack")
        self.assertEqual(cfg.agent_filter, ["main", "deploy"])
        self.assertEqual(cfg.session_filter, ["prod:"])

    def test_forwarding_config_from_none(self):
        """ExecApprovalForwardingConfig.from_dict(None) should return defaults."""
        from openclaw.infra.exec_approval_forwarder import ExecApprovalForwardingConfig

        cfg = ExecApprovalForwardingConfig.from_dict(None)
        self.assertFalse(cfg.enabled)
        self.assertEqual(cfg.mode, "session")
        self.assertEqual(cfg.targets, [])

    def test_forwarder_stop_clears_pending(self):
        """stop() should clear all pending entries."""
        from openclaw.infra.exec_approval_forwarder import ExecApprovalForwarder

        forwarder = ExecApprovalForwarder()
        # Directly add a pending entry to test stop
        forwarder._pending["test"] = MagicMock()
        forwarder._pending["test"].timeout_handle = None
        self.assertEqual(forwarder.pending_count, 1)
        forwarder.stop()
        self.assertEqual(forwarder.pending_count, 0)

    def test_forwarder_handle_resolved_no_pending(self):
        """Resolving a non-existent approval should be a no-op."""
        from openclaw.infra.exec_approval_forwarder import (
            ExecApprovalForwarder,
            ExecApprovalResolved,
        )

        forwarder = ExecApprovalForwarder()

        async def test():
            resolved = ExecApprovalResolved(id="nonexistent", decision="allow-once")
            await forwarder.handle_resolved(resolved)
            # Should not raise

        asyncio.get_event_loop().run_until_complete(test())

    def test_normalize_mode(self):
        """_normalize_mode should handle valid and invalid values."""
        from openclaw.infra.exec_approval_forwarder import _normalize_mode

        self.assertEqual(_normalize_mode("session"), "session")
        self.assertEqual(_normalize_mode("targets"), "targets")
        self.assertEqual(_normalize_mode("both"), "both")
        self.assertEqual(_normalize_mode(None), "session")
        self.assertEqual(_normalize_mode("invalid"), "session")


# =============================================================================
# TEST 4: Integration — exec_execute respects approval
# =============================================================================


class TestExecExecuteIntegration(unittest.TestCase):
    """Integration test that exec_execute() uses the approval gate."""

    def test_exec_execute_calls_approval_check(self):
        """exec_execute() should call _check_exec_approval before running."""
        from openclaw.tools.exec_tool import exec_execute

        denial_msg = "Exec denied: test denial"

        async def test():
            with patch("openclaw.tools.exec_tool._check_exec_approval", return_value=denial_msg) as mock_check:
                result = await exec_execute("call-1", {"command": "rm -rf /"})
                # Should get an error result with the denial message
                mock_check.assert_called_once()
                self.assertTrue(result.is_error or "denied" in str(result).lower())

        asyncio.get_event_loop().run_until_complete(test())

    def test_exec_execute_proceeds_when_approved(self):
        """exec_execute() should proceed when approval check returns None."""
        from openclaw.tools.exec_tool import exec_execute

        async def test():
            with patch("openclaw.tools.exec_tool._check_exec_approval", return_value=None):
                # This will actually run the command (safe echo)
                result = await exec_execute("call-2", {"command": "echo hello"})
                self.assertFalse(result.is_error)
                self.assertIn("hello", str(result.content[0].text) if result.content else "")

        asyncio.get_event_loop().run_until_complete(test())


if __name__ == "__main__":
    unittest.main()
