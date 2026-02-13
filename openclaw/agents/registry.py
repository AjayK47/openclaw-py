"""
Agent Registry: Central management for multiple agents
=========================================================

Tracks all configured agents, their runtime state,
and provides lookup/routing.

Reference:
    reference-repo/src/agents/agent-scope.ts
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openclaw.agents.config import AgentsConfig, AgentConfig
from openclaw.agents.router import AgentRouter
from openclaw.config.paths import get_state_dir
from openclaw.infra import get_logger

log = get_logger("agents.registry")

_registry: AgentRegistry | None = None


class AgentRegistry:
    """Central registry for all configured agents.

    Reference: Agent scope management in agent-scope.ts
    """

    def __init__(self, config: AgentsConfig | None = None) -> None:
        self._config = config or AgentsConfig()
        self._router = AgentRouter(self._config)
        self._runtimes: dict[str, Any] = {}  # agent_id → AgentRuntime

    @property
    def config(self) -> AgentsConfig:
        return self._config

    @property
    def router(self) -> AgentRouter:
        return self._router

    def load(self, config: AgentsConfig) -> None:
        """Load/reload agent configuration."""
        self._config = config
        self._router = AgentRouter(config)

        # Ensure default agent exists
        if not config.agents:
            config.agents.append(AgentConfig(id="main", default=True))

        log.info("agent_registry_loaded", count=len(config.agents))

    def get_agent(self, agent_id: str) -> AgentConfig | None:
        """Get agent config by ID."""
        return self._config.get_agent(agent_id)

    def get_default(self) -> AgentConfig:
        """Get the default agent."""
        return self._config.get_default()

    def list_agents(self) -> list[AgentConfig]:
        """List all configured agents."""
        return list(self._config.agents)

    def resolve_workspace(self, agent_id: str) -> str:
        """Resolve the workspace directory for an agent.

        Reference: resolveAgentWorkspaceDir() in agent-scope.ts
        """
        agent = self._config.get_agent(agent_id)
        if agent and agent.workspace:
            return agent.workspace

        default = self._config.get_default()
        if default.workspace:
            return default.workspace

        # Auto-generate isolated workspace
        return str(get_state_dir() / "workspace" / agent_id)

    def resolve_agent_dir(self, agent_id: str) -> str:
        """Resolve the agent state directory.

        Reference: resolveAgentDir() in agent-scope.ts
        """
        agent = self._config.get_agent(agent_id)
        if agent and agent.agent_dir:
            return agent.agent_dir
        return str(get_state_dir() / "agents" / agent_id / "agent")

    def set_runtime(self, agent_id: str, runtime: Any) -> None:
        """Register an agent runtime instance."""
        self._runtimes[agent_id] = runtime

    def get_runtime(self, agent_id: str) -> Any | None:
        """Get agent runtime by ID."""
        return self._runtimes.get(agent_id)

    def status(self) -> dict[str, Any]:
        """Get registry status."""
        return {
            "agents": [a.to_dict() for a in self._config.list],
            "defaultAgentId": self._config.default_agent_id,
            "bindingsCount": len(self._config.bindings),
            "runtimesActive": len(self._runtimes),
        }


def get_agent_registry() -> AgentRegistry:
    """Get or create the global agent registry singleton."""
    global _registry
    if _registry is None:
        _registry = AgentRegistry()
    return _registry
