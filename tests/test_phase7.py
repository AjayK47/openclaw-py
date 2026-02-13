"""
Tests for Phase 7: Sandbox + Multi-Agent
==========================================

Tests cover:
1. Sandbox types and configuration
2. Docker sandbox (container args, context resolution, naming)
3. Tool policy (allow/deny, glob matching, resolution)
4. Agent configuration (multi-agent, model, subagents)
5. Agent bindings and routing
6. Agent registry (load, lookup, workspace resolution)
7. Sub-agent registry (spawn, lifecycle, cleanup)
"""

from __future__ import annotations

import asyncio
import time
import tempfile
import pytest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


# ============================
# 1. Sandbox Types
# ============================

class TestSandboxTypes:
    """Test sandbox configuration types."""

    def test_sandbox_config_defaults(self):
        from openclaw.sandbox.types import SandboxConfig
        cfg = SandboxConfig()
        assert cfg.mode == "off"
        assert cfg.scope == "agent"
        assert cfg.workspace_access == "ro"

    def test_docker_config_defaults(self):
        from openclaw.sandbox.types import SandboxDockerConfig
        docker = SandboxDockerConfig()
        assert docker.image == "openclaw-sandbox:bookworm-slim"
        assert docker.read_only_root is True
        assert docker.network == "none"
        assert "ALL" in docker.cap_drop
        assert "/tmp" in docker.tmpfs

    def test_sandbox_context_to_dict(self):
        from openclaw.sandbox.types import SandboxContext
        ctx = SandboxContext(
            enabled=True,
            session_key="s1",
            container_name="openclaw-sbx-test",
            workspace_access="ro",
        )
        d = ctx.to_dict()
        assert d["enabled"] is True
        assert d["containerName"] == "openclaw-sbx-test"

    def test_tool_policy(self):
        from openclaw.sandbox.types import SandboxToolPolicy
        policy = SandboxToolPolicy(
            allow=["exec", "read", "write"],
            deny=["browser"],
        )
        assert "exec" in policy.allow
        assert "browser" in policy.deny

    def test_prune_config(self):
        from openclaw.sandbox.types import SandboxPruneConfig
        prune = SandboxPruneConfig()
        assert prune.idle_hours == 24
        assert prune.max_age_days == 7


# ============================
# 2. Docker Sandbox
# ============================

class TestDockerSandbox:
    """Test Docker sandbox container management."""

    def test_build_create_args(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig())
        args = sandbox._build_create_args(
            name="test-container",
            workspace_dir="/home/user/project",
            workspace_access="ro",
        )
        assert "--name" in args
        assert "test-container" in args
        assert "--read-only" in args
        assert "--network" in args
        assert "none" in args
        assert "--cap-drop" in args
        assert "ALL" in args
        # Read-only mount
        assert "-v" in args
        mount_idx = args.index("-v")
        assert ":ro" in args[mount_idx + 1]

    def test_build_create_args_rw(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig())
        args = sandbox._build_create_args(
            name="test-rw",
            workspace_dir="/home/user/project",
            workspace_access="rw",
        )
        mount_idx = args.index("-v")
        assert ":ro" not in args[mount_idx + 1]

    def test_build_create_args_no_mount(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig())
        args = sandbox._build_create_args(
            name="test-none",
            workspace_access="none",
        )
        assert "-v" not in args

    def test_container_naming_session_scope(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig(scope="session"))
        name = sandbox._make_container_name(
            session_key="agent:main:telegram:direct:user123",
        )
        assert name.startswith("openclaw-sbx-")
        assert len(name) <= 63

    def test_container_naming_agent_scope(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig(scope="agent"))
        name = sandbox._make_container_name(
            session_key="s1",
            agent_id="alice",
        )
        assert "agent-alice" in name

    def test_container_naming_shared_scope(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig(scope="shared"))
        name = sandbox._make_container_name(session_key="s1")
        assert "shared" in name

    def test_should_sandbox_off(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig(mode="off"))
        assert sandbox.should_sandbox("any:session") is False

    def test_should_sandbox_all(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig(mode="all"))
        assert sandbox.should_sandbox("any:session") is True

    def test_should_sandbox_non_main(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig(mode="non-main"))
        assert sandbox.should_sandbox("agent:main:main") is False
        assert sandbox.should_sandbox("agent:main:subagent:123") is True

    def test_resolve_context_off(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig(mode="off"))
        ctx = sandbox.resolve_context(session_key="s1")
        assert ctx.enabled is False

    def test_resolve_context_all(self):
        from openclaw.sandbox.docker import DockerSandbox
        from openclaw.sandbox.types import SandboxConfig
        sandbox = DockerSandbox(SandboxConfig(mode="all"))
        ctx = sandbox.resolve_context(session_key="s1", workspace_dir="/ws")
        assert ctx.enabled is True
        assert ctx.workspace_dir == "/ws"
        assert ctx.container_name.startswith("openclaw-sbx-")


# ============================
# 3. Tool Policy
# ============================

class TestToolPolicy:
    """Test sandbox tool allow/deny policy."""

    def test_is_allowed_default(self):
        from openclaw.sandbox.tool_policy import is_tool_allowed
        from openclaw.sandbox.types import SandboxToolPolicy
        policy = SandboxToolPolicy()
        assert is_tool_allowed(policy, "exec") is True  # No lists → allowed

    def test_is_allowed_with_allow_list(self):
        from openclaw.sandbox.tool_policy import is_tool_allowed
        from openclaw.sandbox.types import SandboxToolPolicy
        policy = SandboxToolPolicy(allow=["exec", "read"])
        assert is_tool_allowed(policy, "exec") is True
        assert is_tool_allowed(policy, "read") is True
        assert is_tool_allowed(policy, "browser") is False  # Not in allow list

    def test_is_denied(self):
        from openclaw.sandbox.tool_policy import is_tool_allowed
        from openclaw.sandbox.types import SandboxToolPolicy
        policy = SandboxToolPolicy(deny=["browser", "cron"])
        assert is_tool_allowed(policy, "exec") is True
        assert is_tool_allowed(policy, "browser") is False

    def test_deny_takes_priority(self):
        from openclaw.sandbox.tool_policy import is_tool_allowed
        from openclaw.sandbox.types import SandboxToolPolicy
        policy = SandboxToolPolicy(allow=["*"], deny=["browser"])
        assert is_tool_allowed(policy, "exec") is True
        assert is_tool_allowed(policy, "browser") is False

    def test_glob_pattern_allow(self):
        from openclaw.sandbox.tool_policy import is_tool_allowed
        from openclaw.sandbox.types import SandboxToolPolicy
        policy = SandboxToolPolicy(allow=["web_*", "exec"])
        assert is_tool_allowed(policy, "web_fetch") is True
        assert is_tool_allowed(policy, "web_search") is True
        assert is_tool_allowed(policy, "exec") is True
        assert is_tool_allowed(policy, "read") is False

    def test_glob_pattern_deny(self):
        from openclaw.sandbox.tool_policy import is_tool_allowed
        from openclaw.sandbox.types import SandboxToolPolicy
        policy = SandboxToolPolicy(deny=["browser_*"])
        assert is_tool_allowed(policy, "browser_navigate") is False
        assert is_tool_allowed(policy, "exec") is True

    def test_wildcard_allow(self):
        from openclaw.sandbox.tool_policy import is_tool_allowed
        from openclaw.sandbox.types import SandboxToolPolicy
        policy = SandboxToolPolicy(allow=["*"])
        assert is_tool_allowed(policy, "anything") is True

    def test_resolve_tool_policy_defaults(self):
        from openclaw.sandbox.tool_policy import resolve_tool_policy
        policy = resolve_tool_policy()
        assert "exec" in policy.allow
        assert "read" in policy.allow
        assert "browser" in policy.deny

    def test_resolve_tool_policy_override(self):
        from openclaw.sandbox.tool_policy import resolve_tool_policy
        from openclaw.sandbox.types import SandboxToolPolicy
        custom = SandboxToolPolicy(allow=["exec", "read"], deny=["write"])
        policy = resolve_tool_policy(agent_policy=custom)
        assert "exec" in policy.allow
        assert "write" in policy.deny

    def test_filter_tools(self):
        from openclaw.sandbox.tool_policy import filter_tools
        from openclaw.sandbox.types import SandboxToolPolicy
        policy = SandboxToolPolicy(allow=["exec", "read"], deny=["browser"])
        result = filter_tools(["exec", "read", "write", "browser"], policy)
        assert "exec" in result
        assert "read" in result
        assert "write" not in result
        assert "browser" not in result

    def test_case_insensitive(self):
        from openclaw.sandbox.tool_policy import is_tool_allowed
        from openclaw.sandbox.types import SandboxToolPolicy
        policy = SandboxToolPolicy(allow=["Exec", "READ"])
        assert is_tool_allowed(policy, "exec") is True
        assert is_tool_allowed(policy, "READ") is True


# ============================
# 4. Agent Configuration
# ============================

class TestAgentConfig:
    """Test multi-agent configuration types."""

    def test_agent_config_defaults(self):
        from openclaw.agents.config import AgentConfig
        agent = AgentConfig()
        assert agent.id == "main"
        assert agent.default is False

    def test_agent_config_to_dict(self):
        from openclaw.agents.config import AgentConfig, AgentModelConfig
        agent = AgentConfig(
            id="alice",
            name="Alice Bot",
            model=AgentModelConfig(primary="anthropic/claude-sonnet-4-20250514"),
        )
        d = agent.to_dict()
        assert d["id"] == "alice"
        assert d["name"] == "Alice Bot"
        assert "claude" in d["model"]

    def test_agents_config_get(self):
        from openclaw.agents.config import AgentsConfig, AgentConfig
        cfg = AgentsConfig(agents=[
            AgentConfig(id="main", default=True),
            AgentConfig(id="alice"),
            AgentConfig(id="bob"),
        ])
        assert cfg.get_agent("alice").id == "alice"
        assert cfg.get_agent("unknown") is None

    def test_agents_config_default(self):
        from openclaw.agents.config import AgentsConfig, AgentConfig
        cfg = AgentsConfig(agents=[
            AgentConfig(id="alice"),
            AgentConfig(id="bob", default=True),
        ])
        assert cfg.get_default().id == "bob"

    def test_agents_config_default_fallback(self):
        from openclaw.agents.config import AgentsConfig, AgentConfig
        cfg = AgentsConfig(agents=[
            AgentConfig(id="alice"),
            AgentConfig(id="bob"),
        ])
        # No explicit default → first in list
        assert cfg.get_default().id == "alice"


# ============================
# 5. Agent Bindings + Routing
# ============================

class TestAgentRouting:
    """Test agent routing from bindings."""

    def test_binding_matches_channel(self):
        from openclaw.agents.config import AgentBinding
        binding = AgentBinding(agent_id="alice", channel="telegram")
        assert binding.matches(channel="telegram") > 0
        assert binding.matches(channel="discord") == 0

    def test_binding_matches_peer(self):
        from openclaw.agents.config import AgentBinding
        binding = AgentBinding(
            agent_id="alice",
            channel="telegram",
            peer_kind="direct",
            peer_id="user123",
        )
        assert binding.matches(
            channel="telegram", peer_kind="direct", peer_id="user123"
        ) > 50

    def test_binding_peer_mismatch(self):
        from openclaw.agents.config import AgentBinding
        binding = AgentBinding(
            agent_id="alice",
            channel="telegram",
            peer_kind="direct",
            peer_id="user123",
        )
        assert binding.matches(
            channel="telegram", peer_kind="direct", peer_id="user999"
        ) == 0

    def test_router_default_agent(self):
        from openclaw.agents.config import AgentsConfig, AgentConfig
        from openclaw.agents.router import AgentRouter
        cfg = AgentsConfig(
            agents=[AgentConfig(id="main", default=True)],
            default_agent_id="main",
        )
        router = AgentRouter(cfg)
        route = router.resolve(channel="telegram", peer_id="user1")
        assert route.agent_id == "main"

    def test_router_binding_match(self):
        from openclaw.agents.config import AgentsConfig, AgentConfig, AgentBinding
        from openclaw.agents.router import AgentRouter
        cfg = AgentsConfig(
            agents=[
                AgentConfig(id="main", default=True),
                AgentConfig(id="alice"),
            ],
            bindings=[
                AgentBinding(agent_id="alice", channel="telegram"),
            ],
            default_agent_id="main",
        )
        router = AgentRouter(cfg)
        route = router.resolve(channel="telegram", peer_id="anyone")
        assert route.agent_id == "alice"

    def test_router_most_specific_wins(self):
        from openclaw.agents.config import AgentsConfig, AgentConfig, AgentBinding
        from openclaw.agents.router import AgentRouter
        cfg = AgentsConfig(
            agents=[
                AgentConfig(id="main", default=True),
                AgentConfig(id="alice"),
                AgentConfig(id="bob"),
            ],
            bindings=[
                AgentBinding(agent_id="alice", channel="telegram"),
                AgentBinding(
                    agent_id="bob",
                    channel="telegram",
                    peer_kind="direct",
                    peer_id="vip_user",
                ),
            ],
            default_agent_id="main",
        )
        router = AgentRouter(cfg)

        # General telegram → alice
        route1 = router.resolve(channel="telegram", peer_id="random")
        assert route1.agent_id == "alice"

        # Specific VIP user → bob (more specific binding wins)
        route2 = router.resolve(
            channel="telegram", peer_kind="direct", peer_id="vip_user"
        )
        assert route2.agent_id == "bob"

    def test_route_has_session_key(self):
        from openclaw.agents.config import AgentsConfig, AgentConfig
        from openclaw.agents.router import AgentRouter
        cfg = AgentsConfig(
            agents=[AgentConfig(id="main", default=True)],
            default_agent_id="main",
        )
        router = AgentRouter(cfg)
        route = router.resolve(channel="webchat", peer_kind="direct", peer_id="browser1")
        assert "agent:main" in route.session_key


# ============================
# 6. Agent Registry
# ============================

class TestAgentRegistry:
    """Test the agent registry."""

    def test_load_agents(self):
        from openclaw.agents.registry import AgentRegistry
        from openclaw.agents.config import AgentsConfig, AgentConfig
        registry = AgentRegistry()
        registry.load(AgentsConfig(agents=[
            AgentConfig(id="main", default=True),
            AgentConfig(id="alice"),
        ]))
        assert len(registry.list_agents()) == 2
        assert registry.get_agent("alice").id == "alice"

    def test_default_agent_created(self):
        from openclaw.agents.registry import AgentRegistry
        from openclaw.agents.config import AgentsConfig
        registry = AgentRegistry()
        registry.load(AgentsConfig())
        assert len(registry.list_agents()) == 1
        assert registry.get_default().id == "main"

    def test_resolve_workspace(self):
        from openclaw.agents.registry import AgentRegistry
        from openclaw.agents.config import AgentsConfig, AgentConfig
        registry = AgentRegistry()
        registry.load(AgentsConfig(agents=[
            AgentConfig(id="main", workspace="/custom/workspace"),
        ]))
        assert registry.resolve_workspace("main") == "/custom/workspace"

    def test_resolve_workspace_auto(self):
        from openclaw.agents.registry import AgentRegistry
        from openclaw.agents.config import AgentsConfig, AgentConfig
        registry = AgentRegistry()
        registry.load(AgentsConfig(agents=[AgentConfig(id="other")]))
        ws = registry.resolve_workspace("other")
        assert "other" in ws

    def test_status(self):
        from openclaw.agents.registry import AgentRegistry
        from openclaw.agents.config import AgentsConfig, AgentConfig
        registry = AgentRegistry()
        registry.load(AgentsConfig(agents=[
            AgentConfig(id="main", default=True),
        ]))
        status = registry.status()
        assert len(status["agents"]) == 1
        assert status["runtimesActive"] == 0

    def test_set_get_runtime(self):
        from openclaw.agents.registry import AgentRegistry
        from openclaw.agents.config import AgentsConfig, AgentConfig
        registry = AgentRegistry()
        registry.load(AgentsConfig(agents=[AgentConfig(id="main")]))
        mock_runtime = MagicMock()
        registry.set_runtime("main", mock_runtime)
        assert registry.get_runtime("main") is mock_runtime
        assert registry.get_runtime("unknown") is None


# ============================
# 7. Sub-Agent Registry
# ============================

class TestSubagentRegistry:
    """Test sub-agent lifecycle tracking."""

    def test_spawn_subagent(self):
        from openclaw.agents.subagent import SubagentRegistry
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.agents.subagent.get_state_dir", return_value=Path(tmp)):
                reg = SubagentRegistry()
                run = reg.spawn(
                    requester_session_key="agent:main:main",
                    task="Research topic X",
                    agent_id="main",
                )
                assert run.run_id
                assert run.status == "pending"
                assert "subagent:" in run.child_session_key

    def test_mark_started(self):
        from openclaw.agents.subagent import SubagentRegistry
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.agents.subagent.get_state_dir", return_value=Path(tmp)):
                reg = SubagentRegistry()
                run = reg.spawn(
                    requester_session_key="s1",
                    task="test",
                )
                reg.mark_started(run.run_id)
                assert reg.get(run.run_id).status == "running"
                assert reg.get(run.run_id).started_at > 0

    def test_mark_completed(self):
        from openclaw.agents.subagent import SubagentRegistry
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.agents.subagent.get_state_dir", return_value=Path(tmp)):
                reg = SubagentRegistry()
                run = reg.spawn(requester_session_key="s1", task="test")
                reg.mark_completed(run.run_id, result_text="Done!")
                r = reg.get(run.run_id)
                assert r.status == "completed"
                assert r.result_text == "Done!"

    def test_mark_error(self):
        from openclaw.agents.subagent import SubagentRegistry
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.agents.subagent.get_state_dir", return_value=Path(tmp)):
                reg = SubagentRegistry()
                run = reg.spawn(requester_session_key="s1", task="test")
                reg.mark_error(run.run_id, "Something broke")
                assert reg.get(run.run_id).status == "error"
                assert "broke" in reg.get(run.run_id).error

    def test_list_runs(self):
        from openclaw.agents.subagent import SubagentRegistry
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.agents.subagent.get_state_dir", return_value=Path(tmp)):
                reg = SubagentRegistry()
                reg.spawn(requester_session_key="s1", task="A")
                reg.spawn(requester_session_key="s1", task="B")
                reg.spawn(requester_session_key="s2", task="C")
                assert len(reg.list_runs()) == 3
                assert len(reg.list_runs(requester="s1")) == 2

    def test_list_active(self):
        from openclaw.agents.subagent import SubagentRegistry
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.agents.subagent.get_state_dir", return_value=Path(tmp)):
                reg = SubagentRegistry()
                r1 = reg.spawn(requester_session_key="s1", task="A")
                r2 = reg.spawn(requester_session_key="s1", task="B")
                reg.mark_completed(r1.run_id)
                active = reg.list_active()
                assert len(active) == 1
                assert active[0].run_id == r2.run_id

    def test_get_by_session(self):
        from openclaw.agents.subagent import SubagentRegistry
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.agents.subagent.get_state_dir", return_value=Path(tmp)):
                reg = SubagentRegistry()
                run = reg.spawn(requester_session_key="s1", task="test")
                found = reg.get_by_session(run.child_session_key)
                assert found is not None
                assert found.run_id == run.run_id

    def test_cleanup_completed(self):
        from openclaw.agents.subagent import SubagentRegistry
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.agents.subagent.get_state_dir", return_value=Path(tmp)):
                reg = SubagentRegistry()
                r1 = reg.spawn(requester_session_key="s1", task="old")
                reg.mark_completed(r1.run_id)
                # Force old timestamp
                reg.get(r1.run_id).ended_at = time.time() - 100000
                removed = reg.cleanup_completed(max_age_hours=1)
                assert removed == 1

    def test_to_dict(self):
        from openclaw.agents.subagent import SubagentRun
        run = SubagentRun(
            run_id="r1",
            child_session_key="agent:main:subagent:r1",
            requester_session_key="s1",
            task="Do something",
        )
        d = run.to_dict()
        assert d["runId"] == "r1"
        assert d["task"] == "Do something"

    def test_cross_agent_spawn(self):
        from openclaw.agents.subagent import SubagentRegistry
        with tempfile.TemporaryDirectory() as tmp:
            with patch("openclaw.agents.subagent.get_state_dir", return_value=Path(tmp)):
                reg = SubagentRegistry()
                run = reg.spawn(
                    requester_session_key="agent:main:main",
                    task="Ask alice",
                    agent_id="main",
                    target_agent_id="alice",
                )
                assert "alice" in run.child_session_key
                assert run.target_agent_id == "alice"
