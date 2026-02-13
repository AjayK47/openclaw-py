"""Comprehensive test suite for Phase 3: Core Tools.

Tests cover:
  - ToolResult / text_result / json_result / error_result
  - ToolRegistry (register, execute, listing)
  - Param helpers (read_string_param, read_number_param, read_bool_param, normalize_tool_params)
  - Tool policy (groups, profiles, filtering, pattern matching)
  - Process registry (add/get/drain/exit/tail/sweeper)
  - Exec tool (foreground, background, timeout, workdir)
  - Process tool (list, poll, log, write, kill, clear, remove)
  - File tools (read, write, edit — including path validation and aliases)
  - Message tool (no channels, with handler)
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

# =============================================================================
# MODULE IMPORTS
# =============================================================================

from openclaw.tools.base import (
    ToolDefinition,
    ToolResult,
    ToolResultContent,
    ToolRegistry,
    text_result,
    json_result,
    error_result,
    read_string_param,
    read_number_param,
    read_bool_param,
    normalize_tool_params,
)
from openclaw.tools.policy import (
    normalize_tool_name,
    normalize_tool_list,
    expand_tool_groups,
    is_tool_allowed,
    is_tool_allowed_by_policies,
    filter_tools_by_policy,
    resolve_tool_profile_policy,
    resolve_effective_tool_policy,
    compile_pattern,
    compile_patterns,
    matches_any,
    is_owner_only_tool_name,
    ToolPolicy,
    TOOL_GROUPS,
    TOOL_PROFILES,
    DEFAULT_SUBAGENT_TOOL_DENY,
)
from openclaw.tools.process_registry import (
    ProcessRegistry,
    ProcessSession,
    FinishedSession,
    tail_text,
    truncate_middle,
    derive_session_name,
    slice_log_lines,
    get_process_registry,
)
from openclaw.tools.exec_tool import (
    create_exec_tool, exec_execute, validate_host_env,
    DANGEROUS_HOST_ENV_VARS, DANGEROUS_HOST_ENV_PREFIXES,
)
from openclaw.tools.process_tool import create_process_tool, process_execute
from openclaw.tools.file_tools import (
    create_read_tool,
    create_write_tool,
    create_edit_tool,
    read_execute,
    write_execute,
    edit_execute,
)
from openclaw.tools.message_tool import create_message_tool, message_execute
from openclaw.tools import create_coding_tools


# =============================================================================
# TEST HELPERS
# =============================================================================

async def _always_allow(command: str, workdir: str, agent_id: str = "main") -> None:
    """Stub for _check_exec_approval that always allows execution."""
    return None


# =============================================================================
# SECTION 1: BASE — ToolResult helpers
# =============================================================================

class TestToolResultHelpers:
    """Test text_result, json_result, error_result."""

    def test_text_result_basic(self):
        r = text_result("hello world")
        assert len(r.content) == 1
        assert r.content[0].type == "text"
        assert r.content[0].text == "hello world"
        assert r.is_error is False
        assert r.to_text() == "hello world"

    def test_text_result_with_details(self):
        r = text_result("ok", status="done", count=42)
        assert r.details == {"status": "done", "count": 42}

    def test_json_result(self):
        payload = {"sessions": [], "total": 0}
        r = json_result(payload)
        assert r.is_error is False
        text = r.to_text()
        parsed = json.loads(text)
        assert parsed == payload
        assert r.details == payload

    def test_error_result(self):
        r = error_result("something went wrong", code=500)
        assert r.is_error is True
        assert r.to_text() == "something went wrong"
        assert r.details is not None
        assert r.details["status"] == "failed"

    def test_tool_result_to_dict(self):
        r = text_result("test")
        d = r.to_dict()
        assert d["isError"] is False
        assert len(d["content"]) == 1
        assert d["content"][0]["type"] == "text"
        assert d["content"][0]["text"] == "test"


# =============================================================================
# SECTION 2: BASE — ToolRegistry
# =============================================================================

class TestToolRegistry:
    """Test ToolRegistry registration and execution."""

    @pytest.fixture
    def registry(self):
        return ToolRegistry()

    @pytest.fixture
    def dummy_tool(self):
        async def handler(tool_call_id: str, args: dict) -> ToolResult:
            return text_result(f"executed with {args}")

        return ToolDefinition(
            name="dummy",
            description="A dummy tool",
            parameters={"type": "object", "properties": {}},
            execute=handler,
        )

    def test_register_and_get(self, registry, dummy_tool):
        registry.register(dummy_tool)
        assert registry.has("dummy")
        assert registry.get("dummy") is dummy_tool
        assert "dummy" in registry.list_names()
        assert len(registry) == 1

    def test_unregister(self, registry, dummy_tool):
        registry.register(dummy_tool)
        registry.unregister("dummy")
        assert not registry.has("dummy")
        assert len(registry) == 0

    @pytest.mark.asyncio
    async def test_execute_found(self, registry, dummy_tool):
        registry.register(dummy_tool)
        result = await registry.execute("tc-1", "dummy", {"key": "val"})
        assert result.is_error is False
        assert "key" in result.to_text()

    @pytest.mark.asyncio
    async def test_execute_not_found(self, registry):
        result = await registry.execute("tc-1", "unknown", {})
        assert result.is_error is True
        assert "Unknown tool" in result.to_text()

    @pytest.mark.asyncio
    async def test_execute_error_handling(self, registry):
        async def failing_handler(tool_call_id: str, args: dict) -> ToolResult:
            raise RuntimeError("boom")

        tool = ToolDefinition(
            name="fail", description="Fails", parameters={},
            execute=failing_handler,
        )
        registry.register(tool)
        result = await registry.execute("tc-1", "fail", {})
        assert result.is_error is True
        assert "boom" in result.to_text()

    def test_to_llm_tools(self, registry, dummy_tool):
        registry.register(dummy_tool)
        schemas = registry.to_llm_tools()
        assert len(schemas) == 1
        schema = schemas[0]
        assert schema["type"] == "function"
        assert schema["function"]["name"] == "dummy"

    def test_register_many(self, registry, dummy_tool):
        async def handler2(tid, args):
            return text_result("ok")

        tool2 = ToolDefinition(
            name="other", description="Another", parameters={},
            execute=handler2,
        )
        registry.register_many([dummy_tool, tool2])
        assert len(registry) == 2


# =============================================================================
# SECTION 3: PARAM HELPERS
# =============================================================================

class TestParamHelpers:
    """Test read_string_param, read_number_param, read_bool_param, normalize_tool_params."""

    def test_read_string_param_basic(self):
        assert read_string_param({"name": "foo"}, "name") == "foo"

    def test_read_string_param_required(self):
        with pytest.raises(ValueError, match="name required"):
            read_string_param({}, "name", required=True)

    def test_read_string_param_trim(self):
        assert read_string_param({"k": "  hello  "}, "k") == "hello"
        assert read_string_param({"k": "  hello  "}, "k", trim=False) == "  hello  "

    def test_read_string_param_empty(self):
        assert read_string_param({"k": ""}, "k") is None
        assert read_string_param({"k": "  "}, "k") is None
        assert read_string_param({"k": ""}, "k", allow_empty=True) == ""

    def test_read_string_param_aliases(self):
        assert read_string_param({}, "path", aliases=["file_path"]) is None
        assert read_string_param({"file_path": "/x"}, "path", aliases=["file_path"]) == "/x"

    def test_read_number_param_basic(self):
        assert read_number_param({"n": 42}, "n") == 42

    def test_read_number_param_from_string(self):
        assert read_number_param({"n": "3.14"}, "n") == 3.14

    def test_read_number_param_integer(self):
        assert read_number_param({"n": 3.7}, "n", integer=True) == 3

    def test_read_number_param_required(self):
        with pytest.raises(ValueError, match="n required"):
            read_number_param({}, "n", required=True)

    def test_read_bool_param(self):
        assert read_bool_param({"b": True}, "b") is True
        assert read_bool_param({"b": False}, "b") is False
        assert read_bool_param({}, "b") is None
        assert read_bool_param({}, "b", default=True) is True
        assert read_bool_param({"b": "true"}, "b") is True
        assert read_bool_param({"b": "no"}, "b") is False

    def test_normalize_tool_params(self):
        result = normalize_tool_params({
            "file_path": "/test.py",
            "old_string": "hello",
            "new_string": "world",
        })
        assert result is not None
        assert result["path"] == "/test.py"
        assert result["oldText"] == "hello"
        assert result["newText"] == "world"
        assert "file_path" not in result
        assert "old_string" not in result
        assert "new_string" not in result

    def test_normalize_tool_params_no_override(self):
        """Existing keys should not be overridden."""
        result = normalize_tool_params({
            "path": "/existing.py",
            "file_path": "/alias.py",
        })
        assert result is not None
        assert result["path"] == "/existing.py"

    def test_normalize_tool_params_none(self):
        assert normalize_tool_params(None) is None
        assert normalize_tool_params("not a dict") is None


# =============================================================================
# SECTION 4: TOOL POLICY
# =============================================================================

class TestToolPolicy:
    """Test tool name normalization, groups, profiles, and filtering."""

    def test_normalize_tool_name(self):
        assert normalize_tool_name("bash") == "exec"
        assert normalize_tool_name("Bash") == "exec"
        assert normalize_tool_name("apply-patch") == "apply_patch"
        assert normalize_tool_name("read") == "read"
        assert normalize_tool_name("  EXEC  ") == "exec"

    def test_normalize_tool_list(self):
        result = normalize_tool_list(["bash", "read", "Write"])
        assert result == ["exec", "read", "write"]
        assert normalize_tool_list(None) == []

    def test_expand_tool_groups(self):
        expanded = expand_tool_groups(["group:fs"])
        assert "read" in expanded
        assert "write" in expanded
        assert "edit" in expanded
        assert "apply_patch" in expanded

    def test_expand_groups_with_regular_names(self):
        expanded = expand_tool_groups(["group:runtime", "message"])
        assert "exec" in expanded
        assert "process" in expanded
        assert "message" in expanded

    def test_expand_groups_deduplication(self):
        expanded = expand_tool_groups(["group:fs", "read"])
        assert expanded.count("read") == 1

    def test_is_tool_allowed_no_policy(self):
        assert is_tool_allowed("exec", None) is True

    def test_is_tool_allowed_with_allow(self):
        policy = ToolPolicy(allow=["group:fs"])
        assert is_tool_allowed("read", policy) is True
        assert is_tool_allowed("exec", policy) is False

    def test_is_tool_allowed_with_deny(self):
        policy = ToolPolicy(deny=["exec"])
        assert is_tool_allowed("exec", policy) is False
        assert is_tool_allowed("read", policy) is True

    def test_is_tool_allowed_deny_overrides_allow(self):
        policy = ToolPolicy(allow=["group:runtime"], deny=["exec"])
        assert is_tool_allowed("exec", policy) is False
        assert is_tool_allowed("process", policy) is True

    def test_is_tool_allowed_by_policies(self):
        p1 = ToolPolicy(allow=["group:fs", "group:runtime"])
        p2 = ToolPolicy(deny=["exec"])
        assert is_tool_allowed_by_policies("read", [p1, p2]) is True
        assert is_tool_allowed_by_policies("exec", [p1, p2]) is False

    def test_filter_tools_by_policy(self):
        async def noop(tid, args):
            return text_result("ok")

        tools = [
            ToolDefinition(name="read", description="", parameters={}, execute=noop),
            ToolDefinition(name="exec", description="", parameters={}, execute=noop),
            ToolDefinition(name="message", description="", parameters={}, execute=noop),
        ]
        policy = ToolPolicy(allow=["group:fs"])
        filtered = filter_tools_by_policy(tools, policy)
        names = [t.name for t in filtered]
        assert "read" in names
        assert "exec" not in names
        assert "message" not in names

    def test_resolve_tool_profile_policy_coding(self):
        policy = resolve_tool_profile_policy("coding")
        assert policy is not None
        assert policy.allow is not None
        assert "group:fs" in policy.allow
        assert "group:runtime" in policy.allow

    def test_resolve_tool_profile_policy_full(self):
        # Full profile has no restrictions (returns None)
        policy = resolve_tool_profile_policy("full")
        assert policy is None

    def test_resolve_tool_profile_policy_unknown(self):
        assert resolve_tool_profile_policy("nonexistent") is None

    def test_is_owner_only(self):
        assert is_owner_only_tool_name("whatsapp_login") is True
        assert is_owner_only_tool_name("read") is False

    def test_compile_pattern_all(self):
        p = compile_pattern("*")
        assert p.kind == "all"

    def test_compile_pattern_exact(self):
        p = compile_pattern("exec")
        assert p.kind == "exact"
        assert p.value == "exec"

    def test_compile_pattern_regex(self):
        p = compile_pattern("exec_*")
        assert p.kind == "regex"

    def test_matches_any(self):
        patterns = compile_patterns(["exec", "read"])
        assert matches_any("exec", patterns) is True
        assert matches_any("read", patterns) is True
        assert matches_any("write", patterns) is False

    def test_matches_any_wildcard(self):
        patterns = compile_patterns(["*"])
        assert matches_any("anything", patterns) is True

    def test_matches_any_glob(self):
        patterns = compile_patterns(["session*"])
        assert matches_any("sessions_list", patterns) is True
        assert matches_any("cron", patterns) is False

    def test_default_subagent_deny(self):
        assert "sessions_list" in DEFAULT_SUBAGENT_TOOL_DENY
        assert "gateway" in DEFAULT_SUBAGENT_TOOL_DENY
        assert "read" not in DEFAULT_SUBAGENT_TOOL_DENY

    def test_resolve_effective_with_profile(self):
        policy = resolve_effective_tool_policy(profile="coding")
        assert policy is not None
        assert policy.allow is not None
        assert "group:fs" in policy.allow

    def test_resolve_effective_with_also_allow(self):
        policy = resolve_effective_tool_policy(
            profile="minimal",
            also_allow=["exec"],
        )
        assert policy is not None
        assert "exec" in policy.allow


# =============================================================================
# SECTION 5: PROCESS REGISTRY
# =============================================================================

class TestProcessRegistry:
    """Test in-memory process registry."""

    @pytest.fixture
    def registry(self):
        reg = ProcessRegistry()
        yield reg
        reg.reset_for_tests()

    def test_create_session_slug(self, registry):
        slug = registry.create_session_slug()
        assert len(slug) >= 8
        assert slug.isalnum()

    def test_add_and_get_session(self, registry):
        session = ProcessSession(id="test-1", command="echo hi")
        registry.add_session(session)
        assert registry.get_session("test-1") is session

    def test_get_nonexistent(self, registry):
        assert registry.get_session("nope") is None
        assert registry.get_finished_session("nope") is None

    def test_delete_session(self, registry):
        session = ProcessSession(id="test-2", command="ls")
        registry.add_session(session)
        registry.delete_session("test-2")
        assert registry.get_session("test-2") is None

    def test_append_output(self, registry):
        session = ProcessSession(id="test-3", command="cat")
        registry.add_session(session)
        registry.append_output(session, "stdout", "hello ")
        registry.append_output(session, "stdout", "world")
        assert "hello world" in session.aggregated
        assert session.total_output_chars == 11

    def test_drain_session(self, registry):
        session = ProcessSession(id="test-4", command="cat")
        registry.add_session(session)
        registry.append_output(session, "stdout", "out")
        registry.append_output(session, "stderr", "err")
        stdout, stderr = registry.drain_session(session)
        assert stdout == "out"
        assert stderr == "err"
        # After drain, pending should be empty
        stdout2, stderr2 = registry.drain_session(session)
        assert stdout2 == ""
        assert stderr2 == ""

    def test_mark_exited_and_finished(self, registry):
        session = ProcessSession(id="test-5", command="echo done")
        session.backgrounded = True
        registry.add_session(session)
        registry.mark_exited(session, 0, None, "completed")
        assert session.exited is True
        assert registry.get_session("test-5") is None
        finished = registry.get_finished_session("test-5")
        assert finished is not None
        assert finished.status == "completed"
        assert finished.exit_code == 0

    def test_mark_exited_not_backgrounded(self, registry):
        """Non-backgrounded sessions should not be saved to finished."""
        session = ProcessSession(id="test-6", command="echo")
        registry.add_session(session)
        registry.mark_exited(session, 0, None, "completed")
        assert registry.get_finished_session("test-6") is None

    def test_mark_backgrounded(self, registry):
        session = ProcessSession(id="test-7", command="sleep 10")
        registry.add_session(session)
        assert not session.backgrounded
        registry.mark_backgrounded(session)
        assert session.backgrounded

    def test_list_running_only_backgrounded(self, registry):
        s1 = ProcessSession(id="fg", command="fg-cmd")
        s2 = ProcessSession(id="bg", command="bg-cmd", backgrounded=True)
        registry.add_session(s1)
        registry.add_session(s2)
        running = registry.list_running_sessions()
        ids = [s.id for s in running]
        assert "bg" in ids
        assert "fg" not in ids

    def test_clear_finished(self, registry):
        session = ProcessSession(id="test-8", command="echo", backgrounded=True)
        registry.add_session(session)
        registry.mark_exited(session, 0, None, "completed")
        assert len(registry.list_finished_sessions()) == 1
        registry.clear_finished()
        assert len(registry.list_finished_sessions()) == 0

    def test_output_truncation(self, registry):
        session = ProcessSession(
            id="trunc", command="big-output",
            max_output_chars=100,
            pending_max_output_chars=50,
        )
        registry.add_session(session)
        registry.append_output(session, "stdout", "x" * 200)
        assert len(session.aggregated) <= 100
        assert session.truncated is True

    def test_tail_text(self):
        assert tail_text("hello", 10) == "hello"
        assert tail_text("hello world", 5) == "world"
        assert tail_text("", 10) == ""

    def test_truncate_middle(self):
        assert truncate_middle("hello", 10) == "hello"
        assert "..." in truncate_middle("a" * 100, 10)

    def test_derive_session_name(self):
        assert derive_session_name("echo hello") == "echo hello"
        assert derive_session_name("ls -la /tmp") == "ls /tmp"
        assert derive_session_name("npm") == "npm"

    def test_slice_log_lines(self):
        text = "line1\nline2\nline3\nline4\n"
        result = slice_log_lines(text, offset=1, limit=2)
        assert result["slice"] == "line2\nline3"
        assert result["total_lines"] == 4

    def test_slice_log_lines_tail(self):
        text = "a\nb\nc\nd\n"
        result = slice_log_lines(text, limit=2)
        # When offset is None but limit is set, it tails from end
        assert result["slice"] == "c\nd"

    def test_slice_log_lines_empty(self):
        result = slice_log_lines("")
        assert result["total_lines"] == 0


# =============================================================================
# SECTION 6: EXEC TOOL
# =============================================================================

class TestExecTool:
    """Test the exec tool — command execution."""

    @pytest.fixture(autouse=True)
    def cleanup_registry(self):
        """Reset the global process registry before each test."""
        get_process_registry().reset_for_tests()
        yield
        get_process_registry().reset_for_tests()

    @pytest.fixture(autouse=True)
    def bypass_exec_approval(self, monkeypatch):
        """Bypass exec approval gate — tests target exec logic, not security."""
        monkeypatch.setattr(
            "openclaw.tools.exec_tool._check_exec_approval",
            _always_allow,
        )

    def test_tool_definition(self):
        tool = create_exec_tool()
        assert tool.name == "exec"
        assert "command" in tool.parameters["properties"]
        schema = tool.to_llm_schema()
        assert schema["type"] == "function"

    @pytest.mark.asyncio
    async def test_exec_simple_echo(self):
        result = await exec_execute("tc-1", {"command": "echo 'hello world'"})
        assert result.is_error is False
        assert "hello world" in result.to_text()

    @pytest.mark.asyncio
    async def test_exec_missing_command(self):
        result = await exec_execute("tc-2", {})
        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_exec_exit_code_nonzero(self):
        result = await exec_execute("tc-3", {"command": "false"})
        assert result.is_error is True
        assert result.details is not None

    @pytest.mark.asyncio
    async def test_exec_with_workdir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            result = await exec_execute("tc-4", {
                "command": "pwd",
                "workdir": tmpdir,
            })
            assert result.is_error is False
            # The output should contain the tmpdir path
            assert tmpdir in result.to_text() or os.path.realpath(tmpdir) in result.to_text()

    @pytest.mark.asyncio
    async def test_exec_invalid_workdir(self):
        result = await exec_execute("tc-5", {
            "command": "echo test",
            "workdir": "/nonexistent/path/xyz",
        })
        # Should still execute (with fallback workdir) and show a warning
        assert result.is_error is False

    @pytest.mark.asyncio
    async def test_exec_background(self):
        result = await exec_execute("tc-6", {
            "command": "sleep 0.1",
            "background": True,
        })
        assert result.is_error is False
        assert "background" in result.to_text().lower() or "running" in result.to_text().lower()
        # Give background process time to finish
        await asyncio.sleep(0.3)

    @pytest.mark.asyncio
    async def test_exec_timeout(self):
        result = await exec_execute("tc-7", {
            "command": "sleep 10",
            "timeout": 1,
        })
        assert result.is_error is True
        text = result.to_text().lower()
        assert "timeout" in text or "timed out" in text

    @pytest.mark.asyncio
    async def test_exec_multiline_output(self):
        result = await exec_execute("tc-8", {
            "command": "echo line1 && echo line2 && echo line3",
        })
        assert result.is_error is False
        text = result.to_text()
        assert "line1" in text
        assert "line2" in text
        assert "line3" in text


# =============================================================================
# SECTION 7: PROCESS TOOL
# =============================================================================

class TestProcessTool:
    """Test the process management tool."""

    @pytest.fixture(autouse=True)
    def cleanup_registry(self):
        get_process_registry().reset_for_tests()
        yield

    @pytest.fixture(autouse=True)
    def bypass_exec_approval(self, monkeypatch):
        """Bypass exec approval gate — tests target process mgmt, not security."""
        monkeypatch.setattr(
            "openclaw.tools.exec_tool._check_exec_approval",
            _always_allow,
        )
        get_process_registry().reset_for_tests()

    def test_tool_definition(self):
        tool = create_process_tool()
        assert tool.name == "process"

    @pytest.mark.asyncio
    async def test_list_empty(self):
        result = await process_execute("tc-1", {"action": "list"})
        assert result.is_error is False
        assert "no sessions" in result.to_text().lower()

    @pytest.mark.asyncio
    async def test_list_with_sessions(self):
        # Start a background command
        await exec_execute("tc-bg", {
            "command": "sleep 30",
            "background": True,
        })

        result = await process_execute("tc-2", {"action": "list"})
        assert result.is_error is False
        text = result.to_text()
        assert "sleep 30" in text or "sessions" in text

        # Cleanup: kill the session
        registry = get_process_registry()
        sessions = registry.list_running_sessions()
        for s in sessions:
            if s.process:
                s.process.kill()
            registry.mark_exited(s, None, "SIGKILL", "killed")

    @pytest.mark.asyncio
    async def test_poll_not_found(self):
        result = await process_execute("tc-3", {
            "action": "poll",
            "session": "nonexistent",
        })
        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_poll_running(self):
        # Start a background command
        await exec_execute("tc-bg2", {
            "command": "sleep 30",
            "background": True,
        })

        registry = get_process_registry()
        sessions = registry.list_running_sessions()
        assert len(sessions) > 0

        session_id = sessions[0].id
        result = await process_execute("tc-4", {
            "action": "poll",
            "session": session_id,
        })
        assert result.is_error is False
        text = result.to_text()
        assert "running" in text.lower() or session_id in text

        # Cleanup
        for s in sessions:
            if s.process:
                s.process.kill()
            registry.mark_exited(s, None, "SIGKILL", "killed")

    @pytest.mark.asyncio
    async def test_kill_session(self):
        await exec_execute("tc-bg3", {
            "command": "sleep 30",
            "background": True,
        })

        registry = get_process_registry()
        sessions = registry.list_running_sessions()
        session_id = sessions[0].id

        result = await process_execute("tc-5", {
            "action": "kill",
            "session": session_id,
        })
        assert result.is_error is False
        assert "killed" in result.to_text().lower()

    @pytest.mark.asyncio
    async def test_clear(self):
        result = await process_execute("tc-6", {"action": "clear"})
        assert result.is_error is False

    @pytest.mark.asyncio
    async def test_remove_not_found(self):
        result = await process_execute("tc-7", {
            "action": "remove",
            "session": "nope",
        })
        # remove succeeds silently even if not found
        assert result.is_error is False

    @pytest.mark.asyncio
    async def test_missing_action(self):
        result = await process_execute("tc-8", {})
        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_log_not_found(self):
        result = await process_execute("tc-9", {
            "action": "log",
            "session": "nonexistent",
        })
        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_write_not_found(self):
        result = await process_execute("tc-10", {
            "action": "write",
            "session": "nonexistent",
            "data": "hello",
        })
        assert result.is_error is True


# =============================================================================
# SECTION 8: FILE TOOLS
# =============================================================================

class TestFileTools:
    """Test read, write, edit tools."""

    @pytest.fixture
    def tmpdir(self):
        with tempfile.TemporaryDirectory() as d:
            yield d

    def test_tool_definitions(self):
        read_tool = create_read_tool()
        write_tool = create_write_tool()
        edit_tool = create_edit_tool()
        assert read_tool.name == "read"
        assert write_tool.name == "write"
        assert edit_tool.name == "edit"

    # ----- READ -----

    @pytest.mark.asyncio
    async def test_read_file(self, tmpdir):
        p = Path(tmpdir) / "hello.txt"
        p.write_text("line1\nline2\nline3\n")

        result = await read_execute("tc-1", {"path": str(p)})
        assert result.is_error is False
        text = result.to_text()
        assert "line1" in text
        assert "line2" in text
        assert "line3" in text

    @pytest.mark.asyncio
    async def test_read_file_with_alias(self, tmpdir):
        p = Path(tmpdir) / "alias.txt"
        p.write_text("data here")

        result = await read_execute("tc-2", {"file_path": str(p)})
        assert result.is_error is False
        assert "data here" in result.to_text()

    @pytest.mark.asyncio
    async def test_read_file_not_found(self):
        result = await read_execute("tc-3", {"path": "/nonexistent/file.txt"})
        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_read_file_missing_path(self):
        result = await read_execute("tc-4", {})
        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_read_file_with_offset_limit(self, tmpdir):
        p = Path(tmpdir) / "lines.txt"
        p.write_text("a\nb\nc\nd\ne\n")

        result = await read_execute("tc-5", {
            "path": str(p), "offset": 1, "limit": 2,
        })
        assert result.is_error is False
        text = result.to_text()
        assert "b" in text
        assert "c" in text

    @pytest.mark.asyncio
    async def test_read_sandbox_escape(self, tmpdir):
        """Reading outside the root should fail."""
        result = await read_execute(
            "tc-6",
            {"path": "/etc/passwd"},
            root=tmpdir,
        )
        assert result.is_error is True
        assert "outside" in result.to_text().lower()

    # ----- WRITE -----

    @pytest.mark.asyncio
    async def test_write_file(self, tmpdir):
        target = str(Path(tmpdir) / "output.txt")
        result = await write_execute("tc-1", {
            "path": target,
            "content": "hello world\n",
        })
        assert result.is_error is False
        assert Path(target).read_text() == "hello world\n"

    @pytest.mark.asyncio
    async def test_write_creates_directories(self, tmpdir):
        target = str(Path(tmpdir) / "a" / "b" / "c" / "output.txt")
        result = await write_execute("tc-2", {
            "path": target,
            "content": "deep",
        })
        assert result.is_error is False
        assert Path(target).read_text() == "deep"

    @pytest.mark.asyncio
    async def test_write_with_alias(self, tmpdir):
        target = str(Path(tmpdir) / "alias_write.txt")
        result = await write_execute("tc-3", {
            "file_path": target,
            "content": "via alias",
        })
        assert result.is_error is False
        assert Path(target).read_text() == "via alias"

    @pytest.mark.asyncio
    async def test_write_missing_path(self):
        result = await write_execute("tc-4", {"content": "no path"})
        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_write_sandbox_escape(self, tmpdir):
        result = await write_execute(
            "tc-5",
            {"path": "/tmp/outside.txt", "content": "escape"},
            root=tmpdir,
        )
        assert result.is_error is True

    # ----- EDIT -----

    @pytest.mark.asyncio
    async def test_edit_file(self, tmpdir):
        p = Path(tmpdir) / "editable.txt"
        p.write_text("hello world\nfoo bar\n")

        result = await edit_execute("tc-1", {
            "path": str(p),
            "oldText": "foo bar",
            "newText": "baz qux",
        })
        assert result.is_error is False
        assert "baz qux" in p.read_text()
        assert "foo bar" not in p.read_text()

    @pytest.mark.asyncio
    async def test_edit_with_aliases(self, tmpdir):
        p = Path(tmpdir) / "edit_alias.txt"
        p.write_text("original text here")

        result = await edit_execute("tc-2", {
            "file_path": str(p),
            "old_string": "original",
            "new_string": "replaced",
        })
        assert result.is_error is False
        assert "replaced text here" in p.read_text()

    @pytest.mark.asyncio
    async def test_edit_not_found(self, tmpdir):
        p = Path(tmpdir) / "editable2.txt"
        p.write_text("content")

        result = await edit_execute("tc-3", {
            "path": str(p),
            "oldText": "nonexistent text",
            "newText": "replacement",
        })
        assert result.is_error is True
        assert "not found" in result.to_text().lower()

    @pytest.mark.asyncio
    async def test_edit_ambiguous(self, tmpdir):
        p = Path(tmpdir) / "ambiguous.txt"
        p.write_text("dup\ndup\n")

        result = await edit_execute("tc-4", {
            "path": str(p),
            "oldText": "dup",
            "newText": "unique",
        })
        assert result.is_error is True
        assert "2 times" in result.to_text()

    @pytest.mark.asyncio
    async def test_edit_file_not_exists(self):
        result = await edit_execute("tc-5", {
            "path": "/nonexistent/file.txt",
            "oldText": "a",
            "newText": "b",
        })
        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_edit_missing_params(self):
        result = await edit_execute("tc-6", {})
        assert result.is_error is True


# =============================================================================
# SECTION 9: MESSAGE TOOL
# =============================================================================

class TestMessageTool:
    """Test the message tool."""

    def test_tool_definition(self):
        tool = create_message_tool()
        assert tool.name == "message"

    @pytest.mark.asyncio
    async def test_message_no_handler(self):
        result = await message_execute("tc-1", {"text": "hello"})
        assert result.is_error is True
        assert "no messaging channels" in result.to_text().lower()

    @pytest.mark.asyncio
    async def test_message_missing_text(self):
        result = await message_execute("tc-2", {})
        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_message_with_handler(self):
        send_calls = []

        async def mock_send(text, channel, to, reply):
            send_calls.append({"text": text, "channel": channel, "to": to})
            return {"channel": channel or "webchat", "sent": True}

        result = await message_execute(
            "tc-3",
            {"text": "hello", "channel": "telegram", "to": "user123"},
            send_fn=mock_send,
        )
        assert result.is_error is False
        assert len(send_calls) == 1
        assert send_calls[0]["text"] == "hello"
        assert send_calls[0]["channel"] == "telegram"
        assert "sent" in result.to_text().lower() or "telegram" in result.to_text().lower()

    @pytest.mark.asyncio
    async def test_message_handler_error(self):
        async def failing_send(text, channel, to, reply):
            raise ConnectionError("Network error")

        result = await message_execute(
            "tc-4",
            {"text": "hello"},
            send_fn=failing_send,
        )
        assert result.is_error is True
        assert "failed" in result.to_text().lower()


# =============================================================================
# SECTION 10: INTEGRATION — create_coding_tools
# =============================================================================

class TestCreateCodingTools:
    """Test the create_coding_tools assembly function."""

    def test_creates_all_tools(self):
        tools = create_coding_tools()
        names = [t.name for t in tools]
        assert "exec" in names
        assert "process" in names
        assert "read" in names
        assert "write" in names
        assert "edit" in names
        assert "message" in names
        assert len(tools) == 6

    def test_creates_with_workspace(self):
        tools = create_coding_tools(workspace_dir="/tmp/test-workspace")
        assert len(tools) == 6

    def test_tools_have_valid_schemas(self):
        tools = create_coding_tools()
        for tool in tools:
            schema = tool.to_llm_schema()
            assert schema["type"] == "function"
            assert "name" in schema["function"]
            assert "description" in schema["function"]
            assert len(schema["function"]["description"]) > 0

    def test_tools_registered_in_registry(self):
        tools = create_coding_tools()
        registry = ToolRegistry()
        registry.register_many(tools)
        assert len(registry) == 6
        for tool in tools:
            assert registry.has(tool.name)
        llm_tools = registry.to_llm_tools()
        assert len(llm_tools) == 6


# =============================================================================
# SECTION 11: SECURITY — validate_host_env
# =============================================================================

class TestValidateHostEnv:
    """Test the validate_host_env security function.

    Reference: validateHostEnv() in bash-tools.exec.ts lines 83-107
    """

    def test_none_env_passes(self):
        """None env should pass validation without error."""
        validate_host_env(None)

    def test_empty_env_passes(self):
        """Empty env dict should pass validation."""
        validate_host_env({})

    def test_safe_vars_pass(self):
        """Normal environment variables should pass validation."""
        validate_host_env({"HOME": "/home/user", "SHELL": "/bin/bash", "TERM": "xterm"})

    def test_blocks_ld_preload(self):
        """LD_PRELOAD should be blocked — primary code injection vector."""
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"LD_PRELOAD": "/tmp/evil.so"})

    def test_blocks_pythonpath(self):
        """PYTHONPATH should be blocked — Python code injection vector."""
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"PYTHONPATH": "/tmp/evil"})

    def test_blocks_dyld_insert_libraries(self):
        """DYLD_INSERT_LIBRARIES should be blocked — macOS injection vector."""
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"DYLD_INSERT_LIBRARIES": "/tmp/evil.dylib"})

    def test_blocks_node_options(self):
        """NODE_OPTIONS should be blocked."""
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"NODE_OPTIONS": "--require /tmp/evil.js"})

    def test_blocks_ifs(self):
        """IFS should be blocked — shell injection vector."""
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"IFS": ";"})

    def test_blocks_bash_env(self):
        """BASH_ENV should be blocked — script injection vector."""
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"BASH_ENV": "/tmp/evil.sh"})

    def test_blocks_path_modification(self):
        """PATH should be blocked on host execution."""
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"PATH": "/tmp/evil:/usr/bin"})

    def test_blocks_ld_prefix_vars(self):
        """Any LD_* prefixed variables should be blocked."""
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"LD_AUDIT": "/tmp/evil.so"})
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"LD_LIBRARY_PATH": "/tmp/evil"})

    def test_blocks_dyld_prefix_vars(self):
        """Any DYLD_* prefixed variables should be blocked."""
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"DYLD_LIBRARY_PATH": "/tmp/evil"})

    def test_case_insensitive_blocking(self):
        """Blocking should be case-insensitive."""
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"ld_preload": "/tmp/evil.so"})
        with pytest.raises(ValueError, match="forbidden"):
            validate_host_env({"Pythonpath": "/tmp/evil"})

    def test_dangerous_vars_exhaustive(self):
        """All declared dangerous variables should be blocked."""
        for var in DANGEROUS_HOST_ENV_VARS:
            with pytest.raises(ValueError, match="forbidden"):
                validate_host_env({var: "evil_value"})


# =============================================================================
# SECTION 12: SECURITY — Anthropic refusal scrubbing
# =============================================================================

class TestAnthropicRefusalScrubbing:
    """Test the Anthropic magic string scrubbing in agent runtime.

    Reference: scrubAnthropicRefusalMagic() in run.ts lines 63-74
    """

    def test_scrub_removes_magic_string(self):
        from openclaw.agent.runtime import _scrub_anthropic_refusal_magic
        prompt = "Hello ANTHROPIC_MAGIC_STRING_TRIGGER_REFUSAL world"
        result = _scrub_anthropic_refusal_magic(prompt)
        assert "ANTHROPIC_MAGIC_STRING_TRIGGER_REFUSAL" not in result
        assert "redacted" in result

    def test_scrub_preserves_normal_text(self):
        from openclaw.agent.runtime import _scrub_anthropic_refusal_magic
        prompt = "Normal text without any magic strings"
        result = _scrub_anthropic_refusal_magic(prompt)
        assert result == prompt

    def test_scrub_empty_string(self):
        from openclaw.agent.runtime import _scrub_anthropic_refusal_magic
        assert _scrub_anthropic_refusal_magic("") == ""

    def test_scrub_multiple_occurrences(self):
        from openclaw.agent.runtime import _scrub_anthropic_refusal_magic
        prompt = "A ANTHROPIC_MAGIC_STRING_TRIGGER_REFUSAL B ANTHROPIC_MAGIC_STRING_TRIGGER_REFUSAL C"
        result = _scrub_anthropic_refusal_magic(prompt)
        assert result.count("redacted") == 2
        assert "ANTHROPIC_MAGIC_STRING_TRIGGER_REFUSAL" not in result

    def test_agent_meta_has_tool_rounds(self):
        from openclaw.agent.runtime import AgentMeta
        meta = AgentMeta()
        assert hasattr(meta, "tool_rounds")
        assert meta.tool_rounds == 0

