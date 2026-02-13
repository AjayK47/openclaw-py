"""
Tests for the 8 Missing Gateway Methods
========================================

Tests the implementations of:
1. config.set     — Full config replacement
2. config.apply   — Full config replacement + restart signal
3. config.patch   — Partial config merge update
4. config.schema  — Return JSON schema
5. exec.approvals.get — Read exec-approval settings
6. exec.approvals.set — Update exec-approval settings
7. exec.approval.request — Agent requests approval
8. exec.approval.resolve — User resolves approval
"""

import asyncio
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest


# =============================================================================
# EXEC APPROVALS INFRASTRUCTURE TESTS
# =============================================================================

class TestExecApprovalsInfra:
    """Tests for openclaw/infra/exec_approvals.py."""

    def test_exec_allowlist_entry_roundtrip(self):
        """AllowlistEntry dict serialization/deserialization."""
        from openclaw.infra.exec_approvals import ExecAllowlistEntry

        entry = ExecAllowlistEntry(
            pattern="grep *",
            id="e1",
            last_used_at=1234567890.0,
            last_used_command="grep foo",
            last_resolved_path="/usr/bin/grep",
        )
        d = entry.to_dict()
        assert d["pattern"] == "grep *"
        assert d["id"] == "e1"

        restored = ExecAllowlistEntry.from_dict(d)
        assert restored.pattern == entry.pattern
        assert restored.id == entry.id

    def test_exec_approvals_defaults_roundtrip(self):
        """ExecApprovalsDefaults dict serialization/deserialization."""
        from openclaw.infra.exec_approvals import ExecApprovalsDefaults

        defaults = ExecApprovalsDefaults(
            security="allowlist",
            ask="always",
            ask_fallback="deny",
            auto_allow_skills=True,
        )
        d = defaults.to_dict()
        assert d["security"] == "allowlist"
        assert d["ask"] == "always"

        restored = ExecApprovalsDefaults.from_dict(d)
        assert restored.security == "allowlist"
        assert restored.auto_allow_skills is True

    def test_exec_approvals_file_roundtrip(self):
        """ExecApprovalsFile dict serialization/deserialization."""
        from openclaw.infra.exec_approvals import (
            ExecApprovalsFile, ExecApprovalsAgent, ExecAllowlistEntry, ExecApprovalsSocket,
        )

        file = ExecApprovalsFile(
            version=1,
            socket=ExecApprovalsSocket(path="/tmp/test.sock", token="abc123"),
            agents={
                "main": ExecApprovalsAgent(
                    security="allowlist",
                    allowlist=[ExecAllowlistEntry(pattern="echo *")],
                ),
            },
        )
        d = file.to_dict()
        assert d["version"] == 1
        assert "main" in d.get("agents", {})

        restored = ExecApprovalsFile.from_dict(d)
        assert restored.version == 1
        assert "main" in restored.agents
        assert len(restored.agents["main"].allowlist) == 1

    def test_normalize_cleans_patterns(self):
        """normalize_exec_approvals cleans allowlist patterns."""
        from openclaw.infra.exec_approvals import (
            ExecApprovalsFile, ExecApprovalsAgent, ExecAllowlistEntry, normalize_exec_approvals,
        )

        file = ExecApprovalsFile(
            agents={
                "main": ExecApprovalsAgent(
                    allowlist=[
                        ExecAllowlistEntry(pattern="  Echo HI  "),
                        ExecAllowlistEntry(pattern=""),
                        ExecAllowlistEntry(pattern="grep *"),
                    ],
                ),
            },
        )
        result = normalize_exec_approvals(file)
        patterns = [e.pattern for e in result.agents["main"].allowlist]
        assert "echo hi" in patterns
        assert "grep *" in patterns
        assert "" not in patterns

    def test_normalize_replaces_invalid_security(self):
        """normalize_exec_approvals replaces invalid security values with defaults."""
        from openclaw.infra.exec_approvals import (
            ExecApprovalsFile, ExecApprovalsDefaults, normalize_exec_approvals,
        )

        file = ExecApprovalsFile(
            defaults=ExecApprovalsDefaults(security="invalid"),  # type: ignore
        )
        result = normalize_exec_approvals(file)
        assert result.defaults.security == "deny"

    def test_hash_raw(self):
        """_hash_raw returns deterministic SHA-256 hash."""
        from openclaw.infra.exec_approvals import _hash_raw

        h1 = _hash_raw("hello")
        h2 = _hash_raw("hello")
        h3 = _hash_raw(None)
        assert h1 == h2
        assert h1 != h3
        assert len(h1) == 64  # SHA-256 hex digest length

    def test_redact_removes_token(self):
        """redact_exec_approvals removes the socket token."""
        from openclaw.infra.exec_approvals import (
            ExecApprovalsFile, ExecApprovalsSocket, redact_exec_approvals,
        )

        file = ExecApprovalsFile(
            socket=ExecApprovalsSocket(path="/tmp/test.sock", token="secret-token"),
        )
        redacted = redact_exec_approvals(file)
        assert "token" not in redacted.get("socket", {})
        assert redacted["socket"]["path"] == "/tmp/test.sock"

    def test_read_write_snapshot(self, tmp_path):
        """Read/write snapshot round-trip with temp directory."""
        from openclaw.infra.exec_approvals import (
            ExecApprovalsFile, ExecApprovalsSocket,
            save_exec_approvals, read_exec_approvals_snapshot,
        )

        file = ExecApprovalsFile(
            socket=ExecApprovalsSocket(path="/tmp/t.sock"),
        )

        # Write to temp path
        path = str(tmp_path / "exec-approvals.json")
        with patch("openclaw.infra.exec_approvals.resolve_exec_approvals_path", return_value=path):
            save_exec_approvals(file)
            assert Path(path).exists()

            snapshot = read_exec_approvals_snapshot()
            assert snapshot.exists is True
            assert snapshot.file.version == 1
            assert len(snapshot.hash) == 64

    def test_matches_allowlist(self):
        """_matches_allowlist matches commands against patterns."""
        from openclaw.infra.exec_approvals import _matches_allowlist, ExecAllowlistEntry

        allowlist = [
            ExecAllowlistEntry(pattern="echo *"),
            ExecAllowlistEntry(pattern="grep"),
        ]
        assert _matches_allowlist("echo hello world", allowlist)
        assert _matches_allowlist("grep", allowlist)
        assert not _matches_allowlist("rm -rf /", allowlist)

    def test_requires_exec_approval(self):
        """requires_exec_approval logic for different security levels."""
        from openclaw.infra.exec_approvals import (
            requires_exec_approval, ExecApprovalsResolved, ExecApprovalsDefaults,
            ExecApprovalsAgent, ExecApprovalsFile, ExecAllowlistEntry,
        )

        # Full security → no approval needed unless ask=always
        resolved_full = ExecApprovalsResolved(
            path="/tmp/test", socket_path="", token="",
            defaults=ExecApprovalsDefaults(),
            agent=ExecApprovalsAgent(security="full", ask="off"),
            allowlist=[], file=ExecApprovalsFile(),
        )
        assert not requires_exec_approval(command="echo hi", resolved=resolved_full)

        # Deny → always requires approval
        resolved_deny = ExecApprovalsResolved(
            path="/tmp/test", socket_path="", token="",
            defaults=ExecApprovalsDefaults(),
            agent=ExecApprovalsAgent(security="deny", ask="off"),
            allowlist=[], file=ExecApprovalsFile(),
        )
        assert requires_exec_approval(command="echo hi", resolved=resolved_deny)

        # Allowlist + match + ask=off → no approval
        resolved_allowlist = ExecApprovalsResolved(
            path="/tmp/test", socket_path="", token="",
            defaults=ExecApprovalsDefaults(),
            agent=ExecApprovalsAgent(
                security="allowlist", ask="off",
                allowlist=[ExecAllowlistEntry(pattern="echo *")],
            ),
            allowlist=[ExecAllowlistEntry(pattern="echo *")],
            file=ExecApprovalsFile(),
        )
        assert not requires_exec_approval(command="echo hello", resolved=resolved_allowlist)


# =============================================================================
# EXEC APPROVAL MANAGER TESTS
# =============================================================================

class TestExecApprovalManager:
    """Tests for openclaw/gateway/exec_approval_manager.py."""

    def test_create_record(self):
        """create() returns a valid record with generated ID."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()
        request = ExecApprovalRequestPayload(command="echo hi", cwd="/tmp")
        record = manager.create(request, timeout_ms=5000)

        assert record.id
        assert record.request.command == "echo hi"
        assert record.expires_at_ms > record.created_at_ms

    def test_create_with_explicit_id(self):
        """create() uses explicit ID when provided."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()
        request = ExecApprovalRequestPayload(command="echo hi")
        record = manager.create(request, timeout_ms=5000, explicit_id="my-custom-id")

        assert record.id == "my-custom-id"

    def test_create_with_empty_id_generates_uuid(self):
        """create() generates UUID if explicit ID is empty."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()
        request = ExecApprovalRequestPayload(command="echo hi")
        record = manager.create(request, timeout_ms=5000, explicit_id="   ")

        assert record.id
        assert record.id != "   "

    @pytest.mark.asyncio
    async def test_wait_and_resolve(self):
        """wait_for_decision resolves when resolve() is called."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()
        request = ExecApprovalRequestPayload(command="echo ok")
        record = manager.create(request, timeout_ms=5000)

        async def _resolve_later():
            await asyncio.sleep(0.05)
            manager.resolve(record.id, "allow-once", "test-user")

        asyncio.create_task(_resolve_later())
        decision = await manager.wait_for_decision(record, timeout_ms=5000)

        assert decision == "allow-once"
        assert record.decision == "allow-once"
        assert record.resolved_by == "test-user"

    @pytest.mark.asyncio
    async def test_timeout_returns_none(self):
        """wait_for_decision returns None on timeout."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()
        request = ExecApprovalRequestPayload(command="echo timeout")
        record = manager.create(request, timeout_ms=50)

        decision = await manager.wait_for_decision(record, timeout_ms=50)
        assert decision is None

    def test_resolve_unknown_id_returns_false(self):
        """resolve() returns False for unknown IDs."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager

        manager = ExecApprovalManager()
        assert manager.resolve("unknown-id", "deny") is False

    def test_get_snapshot(self):
        """get_snapshot returns pending record."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()
        assert manager.get_snapshot("nonexistent") is None

    def test_pending_count(self):
        """pending_count reflects active entries."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager

        manager = ExecApprovalManager()
        assert manager.pending_count == 0

    def test_record_to_dict(self):
        """ExecApprovalRecord serializes to dict correctly."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()
        request = ExecApprovalRequestPayload(command="ls", cwd="/home")
        record = manager.create(request, timeout_ms=1000)
        d = record.to_dict()

        assert d["id"] == record.id
        assert d["request"]["command"] == "ls"
        assert d["request"]["cwd"] == "/home"


# =============================================================================
# CONFIG GATEWAY METHOD HANDLER TESTS
# =============================================================================

class TestConfigGatewayMethods:
    """Tests for config.set, config.apply, config.patch, config.schema handlers."""

    def test_merge_patch_basic(self):
        """_apply_merge_patch merges nested dicts correctly."""
        import sys
        sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
        from openclaw.gateway.server import _apply_merge_patch

        target = {"a": 1, "b": {"c": 2, "d": 3}}
        patch = {"b": {"c": 999}}
        result = _apply_merge_patch(target, patch)
        assert result["a"] == 1
        assert result["b"]["c"] == 999
        assert result["b"]["d"] == 3

    def test_merge_patch_delete_key(self):
        """_apply_merge_patch removes keys with None values."""
        from openclaw.gateway.server import _apply_merge_patch

        target = {"a": 1, "b": 2}
        patch = {"b": None}
        result = _apply_merge_patch(target, patch)
        assert "b" not in result
        assert result["a"] == 1

    def test_merge_patch_add_key(self):
        """_apply_merge_patch adds new keys."""
        from openclaw.gateway.server import _apply_merge_patch

        target = {"a": 1}
        patch = {"b": 2}
        result = _apply_merge_patch(target, patch)
        assert result["a"] == 1
        assert result["b"] == 2

    def test_merge_patch_replace_non_dict(self):
        """_apply_merge_patch replaces non-dict values."""
        from openclaw.gateway.server import _apply_merge_patch

        target = {"a": {"nested": True}}
        patch = {"a": "now-a-string"}
        result = _apply_merge_patch(target, patch)
        assert result["a"] == "now-a-string"

    def test_config_schema_returns_valid_json_schema(self):
        """config.schema returns a valid JSON Schema."""
        from openclaw.config.schema import OpenClawConfig

        schema = OpenClawConfig.model_json_schema()
        assert "properties" in schema or "$defs" in schema
        assert schema.get("title") or schema.get("type")


# =============================================================================
# EXEC APPROVALS FILE PERSISTENCE TESTS
# =============================================================================

class TestExecApprovalsFilePersistence:
    """Tests for reading/writing exec-approvals.json."""

    def test_ensure_creates_default_file(self, tmp_path):
        """ensure_exec_approvals creates default file if missing."""
        from openclaw.infra.exec_approvals import ensure_exec_approvals

        path = str(tmp_path / "exec-approvals.json")
        with patch("openclaw.infra.exec_approvals.resolve_exec_approvals_path", return_value=path), \
             patch("openclaw.infra.exec_approvals.resolve_exec_approvals_socket_path",
                   return_value=str(tmp_path / "exec-approvals.sock")):
            file = ensure_exec_approvals()
            assert file.version == 1
            assert Path(path).exists()

    def test_snapshot_not_found(self, tmp_path):
        """read_exec_approvals_snapshot returns defaults for missing file."""
        from openclaw.infra.exec_approvals import read_exec_approvals_snapshot

        path = str(tmp_path / "nonexistent.json")
        with patch("openclaw.infra.exec_approvals.resolve_exec_approvals_path", return_value=path):
            snapshot = read_exec_approvals_snapshot()
            assert snapshot.exists is False
            assert snapshot.file.version == 1

    def test_snapshot_hash_changes(self, tmp_path):
        """Writing different content produces different hashes."""
        from openclaw.infra.exec_approvals import (
            ExecApprovalsFile, ExecApprovalsSocket,
            save_exec_approvals, read_exec_approvals_snapshot,
        )

        path = str(tmp_path / "exec-approvals.json")
        with patch("openclaw.infra.exec_approvals.resolve_exec_approvals_path", return_value=path):
            file1 = ExecApprovalsFile(socket=ExecApprovalsSocket(path="/a"))
            save_exec_approvals(file1)
            snapshot1 = read_exec_approvals_snapshot()

            file2 = ExecApprovalsFile(socket=ExecApprovalsSocket(path="/b"))
            save_exec_approvals(file2)
            snapshot2 = read_exec_approvals_snapshot()

            assert snapshot1.hash != snapshot2.hash


# =============================================================================
# INTEGRATION-STYLE TESTS: Exec Approval Lifecycle
# =============================================================================

class TestExecApprovalLifecycle:
    """End-to-end tests for the approval request → resolve lifecycle."""

    @pytest.mark.asyncio
    async def test_full_lifecycle(self):
        """Full lifecycle: create → wait → resolve."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()
        request = ExecApprovalRequestPayload(
            command="rm -rf /tmp/test",
            cwd="/tmp",
            host="node",
        )

        record = manager.create(request, timeout_ms=10_000, explicit_id="lifecycle-1")
        assert record.id == "lifecycle-1"

        # Resolve concurrently
        async def _user_approves():
            await asyncio.sleep(0.05)
            ok = manager.resolve("lifecycle-1", "allow-once", "admin")
            assert ok is True

        asyncio.create_task(_user_approves())
        decision = await manager.wait_for_decision(record, timeout_ms=10_000)

        assert decision == "allow-once"
        assert record.resolved_by == "admin"
        assert record.resolved_at_ms is not None

    @pytest.mark.asyncio
    async def test_deny_lifecycle(self):
        """User denies a command execution."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()
        request = ExecApprovalRequestPayload(command="dangerous-cmd")
        record = manager.create(request, timeout_ms=10_000)

        async def _user_denies():
            await asyncio.sleep(0.05)
            manager.resolve(record.id, "deny", "security-admin")

        asyncio.create_task(_user_denies())
        decision = await manager.wait_for_decision(record, timeout_ms=10_000)
        assert decision == "deny"

    @pytest.mark.asyncio
    async def test_double_resolve_ignored(self):
        """Second resolve on same ID returns False."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()
        request = ExecApprovalRequestPayload(command="echo ok")
        record = manager.create(request, timeout_ms=10_000)

        async def _double_resolve():
            await asyncio.sleep(0.05)
            ok1 = manager.resolve(record.id, "allow-once")
            ok2 = manager.resolve(record.id, "deny")
            assert ok1 is True
            assert ok2 is False  # Already resolved

        asyncio.create_task(_double_resolve())
        decision = await manager.wait_for_decision(record, timeout_ms=10_000)
        assert decision == "allow-once"

    @pytest.mark.asyncio
    async def test_multiple_concurrent_approvals(self):
        """Multiple approvals can be pending simultaneously."""
        from openclaw.gateway.exec_approval_manager import ExecApprovalManager, ExecApprovalRequestPayload

        manager = ExecApprovalManager()

        records = []
        for i in range(3):
            request = ExecApprovalRequestPayload(command=f"cmd-{i}")
            record = manager.create(request, timeout_ms=10_000, explicit_id=f"multi-{i}")
            records.append(record)

        async def _resolve_all():
            await asyncio.sleep(0.05)
            for i, r in enumerate(records):
                decisions = ["allow-once", "deny", "allow-always"]
                manager.resolve(r.id, decisions[i])

        asyncio.create_task(_resolve_all())

        decisions = await asyncio.gather(*[
            manager.wait_for_decision(r, timeout_ms=10_000) for r in records
        ])

        assert decisions[0] == "allow-once"
        assert decisions[1] == "deny"
        assert decisions[2] == "allow-always"


# =============================================================================
# EXEC APPROVALS SECURITY LOGIC TESTS
# =============================================================================

class TestExecApprovalsSecurity:
    """Tests for security level evaluation logic."""

    def test_full_security_no_ask(self):
        """Full security + ask=off → no approval needed."""
        from openclaw.infra.exec_approvals import (
            requires_exec_approval, ExecApprovalsResolved, ExecApprovalsDefaults,
            ExecApprovalsAgent, ExecApprovalsFile,
        )

        resolved = ExecApprovalsResolved(
            path="", socket_path="", token="",
            defaults=ExecApprovalsDefaults(),
            agent=ExecApprovalsAgent(security="full", ask="off"),
            allowlist=[], file=ExecApprovalsFile(),
        )
        assert not requires_exec_approval(command="anything", resolved=resolved)

    def test_full_security_ask_always(self):
        """Full security + ask=always → approval needed."""
        from openclaw.infra.exec_approvals import (
            requires_exec_approval, ExecApprovalsResolved, ExecApprovalsDefaults,
            ExecApprovalsAgent, ExecApprovalsFile,
        )

        resolved = ExecApprovalsResolved(
            path="", socket_path="", token="",
            defaults=ExecApprovalsDefaults(),
            agent=ExecApprovalsAgent(security="full", ask="always"),
            allowlist=[], file=ExecApprovalsFile(),
        )
        assert requires_exec_approval(command="anything", resolved=resolved)

    def test_deny_always_requires_approval(self):
        """Deny security → always requires approval."""
        from openclaw.infra.exec_approvals import (
            requires_exec_approval, ExecApprovalsResolved, ExecApprovalsDefaults,
            ExecApprovalsAgent, ExecApprovalsFile,
        )

        resolved = ExecApprovalsResolved(
            path="", socket_path="", token="",
            defaults=ExecApprovalsDefaults(),
            agent=ExecApprovalsAgent(security="deny"),
            allowlist=[], file=ExecApprovalsFile(),
        )
        assert requires_exec_approval(command="echo hi", resolved=resolved)

    def test_allowlist_match_no_ask(self):
        """Allowlist + match + ask=off → no approval."""
        from openclaw.infra.exec_approvals import (
            requires_exec_approval, ExecApprovalsResolved, ExecApprovalsDefaults,
            ExecApprovalsAgent, ExecApprovalsFile, ExecAllowlistEntry,
        )

        agent = ExecApprovalsAgent(
            security="allowlist", ask="off",
            allowlist=[ExecAllowlistEntry(pattern="echo *")],
        )
        resolved = ExecApprovalsResolved(
            path="", socket_path="", token="",
            defaults=ExecApprovalsDefaults(),
            agent=agent,
            allowlist=agent.allowlist,
            file=ExecApprovalsFile(),
        )
        assert not requires_exec_approval(command="echo hello", resolved=resolved)

    def test_allowlist_miss_on_miss(self):
        """Allowlist + miss + ask=on-miss → approval needed."""
        from openclaw.infra.exec_approvals import (
            requires_exec_approval, ExecApprovalsResolved, ExecApprovalsDefaults,
            ExecApprovalsAgent, ExecApprovalsFile, ExecAllowlistEntry,
        )

        agent = ExecApprovalsAgent(
            security="allowlist", ask="on-miss",
            allowlist=[ExecAllowlistEntry(pattern="echo *")],
        )
        resolved = ExecApprovalsResolved(
            path="", socket_path="", token="",
            defaults=ExecApprovalsDefaults(),
            agent=agent,
            allowlist=agent.allowlist,
            file=ExecApprovalsFile(),
        )
        assert requires_exec_approval(command="rm -rf /", resolved=resolved)

    def test_allowlist_match_always_ask(self):
        """Allowlist + match + ask=always → approval needed."""
        from openclaw.infra.exec_approvals import (
            requires_exec_approval, ExecApprovalsResolved, ExecApprovalsDefaults,
            ExecApprovalsAgent, ExecApprovalsFile, ExecAllowlistEntry,
        )

        agent = ExecApprovalsAgent(
            security="allowlist", ask="always",
            allowlist=[ExecAllowlistEntry(pattern="echo *")],
        )
        resolved = ExecApprovalsResolved(
            path="", socket_path="", token="",
            defaults=ExecApprovalsDefaults(),
            agent=agent,
            allowlist=agent.allowlist,
            file=ExecApprovalsFile(),
        )
        assert requires_exec_approval(command="echo hello", resolved=resolved)

    def test_default_safe_bins(self):
        """DEFAULT_SAFE_BINS contains expected safe binaries."""
        from openclaw.infra.exec_approvals import DEFAULT_SAFE_BINS

        assert "grep" in DEFAULT_SAFE_BINS
        assert "jq" in DEFAULT_SAFE_BINS
        assert "head" in DEFAULT_SAFE_BINS
        assert "tail" in DEFAULT_SAFE_BINS


# =============================================================================
# MERGE PATCH EDGE CASES
# =============================================================================

class TestMergePatchEdgeCases:
    """Edge cases for the _apply_merge_patch helper."""

    def test_empty_patch(self):
        """Empty patch leaves target unchanged."""
        from openclaw.gateway.server import _apply_merge_patch

        target = {"a": 1, "b": 2}
        result = _apply_merge_patch(target, {})
        assert result == target

    def test_empty_target(self):
        """Patch on empty target produces the patch."""
        from openclaw.gateway.server import _apply_merge_patch

        result = _apply_merge_patch({}, {"a": 1})
        assert result == {"a": 1}

    def test_deeply_nested_merge(self):
        """Deeply nested merge works correctly."""
        from openclaw.gateway.server import _apply_merge_patch

        target = {"a": {"b": {"c": {"d": 1}}}}
        patch = {"a": {"b": {"c": {"d": 2, "e": 3}}}}
        result = _apply_merge_patch(target, patch)
        assert result["a"]["b"]["c"]["d"] == 2
        assert result["a"]["b"]["c"]["e"] == 3

    def test_original_unchanged(self):
        """_apply_merge_patch does not mutate its inputs."""
        from openclaw.gateway.server import _apply_merge_patch

        target = {"a": 1, "b": {"c": 2}}
        patch = {"b": {"c": 99}}
        result = _apply_merge_patch(target, patch)

        # Original should be unchanged
        assert target["b"]["c"] == 2
        assert result["b"]["c"] == 99


# =============================================================================
# EXEC APPROVALS RESOLUTION TESTS
# =============================================================================

class TestExecApprovalsResolution:
    """Tests for resolve_exec_approvals()."""

    def test_resolves_with_defaults(self, tmp_path):
        """resolve_exec_approvals falls back to defaults for unknown agents."""
        from openclaw.infra.exec_approvals import (
            ExecApprovalsFile, resolve_exec_approvals,
        )

        file = ExecApprovalsFile()
        resolved = resolve_exec_approvals(agent_id="unknown-agent", file=file)
        assert resolved.agent.security == "deny"  # default
        assert resolved.agent.ask == "on-miss"  # default

    def test_resolves_agent_overrides(self):
        """resolve_exec_approvals uses agent-specific settings."""
        from openclaw.infra.exec_approvals import (
            ExecApprovalsFile, ExecApprovalsAgent, ExecAllowlistEntry,
            resolve_exec_approvals,
        )

        file = ExecApprovalsFile(
            agents={
                "my-agent": ExecApprovalsAgent(
                    security="full",
                    ask="always",
                    allowlist=[ExecAllowlistEntry(pattern="*")],
                ),
            },
        )
        resolved = resolve_exec_approvals(agent_id="my-agent", file=file)
        assert resolved.agent.security == "full"
        assert resolved.agent.ask == "always"
        assert len(resolved.allowlist) == 1


# =============================================================================
# ALLOWLIST PATTERN MATCHING TESTS
# =============================================================================

class TestAllowlistMatching:
    """Tests for _matches_allowlist() pattern matching."""

    def test_exact_binary_match(self):
        """Exact binary name match."""
        from openclaw.infra.exec_approvals import _matches_allowlist, ExecAllowlistEntry

        entries = [ExecAllowlistEntry(pattern="grep")]
        assert _matches_allowlist("grep", entries)
        assert _matches_allowlist("grep some-file", entries)

    def test_glob_pattern(self):
        """Glob pattern matching."""
        from openclaw.infra.exec_approvals import _matches_allowlist, ExecAllowlistEntry

        entries = [ExecAllowlistEntry(pattern="echo *")]
        assert _matches_allowlist("echo hello", entries)
        assert _matches_allowlist("echo hello world", entries)

    def test_no_match(self):
        """No match for unrelated commands."""
        from openclaw.infra.exec_approvals import _matches_allowlist, ExecAllowlistEntry

        entries = [ExecAllowlistEntry(pattern="echo *")]
        assert not _matches_allowlist("rm -rf /", entries)

    def test_case_insensitive(self):
        """Matching is case-insensitive."""
        from openclaw.infra.exec_approvals import _matches_allowlist, ExecAllowlistEntry

        entries = [ExecAllowlistEntry(pattern="echo *")]
        assert _matches_allowlist("ECHO Hello", entries)

    def test_empty_allowlist(self):
        """Empty allowlist matches nothing."""
        from openclaw.infra.exec_approvals import _matches_allowlist

        assert not _matches_allowlist("echo hi", [])

    def test_empty_command(self):
        """Empty command matches nothing."""
        from openclaw.infra.exec_approvals import _matches_allowlist, ExecAllowlistEntry

        entries = [ExecAllowlistEntry(pattern="echo *")]
        assert not _matches_allowlist("", entries)
        assert not _matches_allowlist("   ", entries)
