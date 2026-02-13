"""
Agent Configuration: Multi-agent config schema
=================================================

Reference:
    reference-repo/src/config/types.agents.ts
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class AgentModelConfig:
    """Model configuration for an agent.

    Reference: AgentModelConfig in config/types.agents.ts
    """
    primary: str = ""                    # e.g., "anthropic/claude-sonnet-4-20250514"
    fallbacks: list[str] = field(default_factory=list)


@dataclass
class AgentSubagentsConfig:
    """Sub-agent spawning configuration.

    Reference: SubagentsConfig in config/types.agent-defaults.ts
    """
    allow_agents: list[str] = field(default_factory=list)  # Allowlist of target agent IDs
    model: str = ""              # Override model for sub-agents
    max_concurrent: int = 1      # Max concurrent sub-agent runs


@dataclass
class AgentBinding:
    """Routing rule: channel/peer → agent.

    Reference: AgentBinding in config/types.agents.ts
    """
    agent_id: str
    channel: str = ""           # Channel name (e.g., "telegram", "discord")
    account_id: str = ""        # Account on channel
    peer_kind: str = ""         # "direct", "group", "channel"
    peer_id: str = ""           # Specific peer ID
    guild_id: str = ""          # Discord guild
    team_id: str = ""           # Slack team

    def matches(
        self,
        *,
        channel: str = "",
        peer_kind: str = "",
        peer_id: str = "",
        guild_id: str = "",
        team_id: str = "",
    ) -> int:
        """Check if this binding matches the given context.

        Returns a priority score (higher = more specific match).
        Returns 0 if no match.

        Reference: Routing resolution in resolve-route.ts
        """
        score = 0

        # Channel must match
        if self.channel and self.channel != channel:
            return 0
        if self.channel:
            score += 1

        # Most specific: peer match
        if self.peer_id and self.peer_kind:
            if peer_id == self.peer_id and peer_kind == self.peer_kind:
                score += 100
            else:
                return 0

        # Guild match
        if self.guild_id:
            if guild_id == self.guild_id:
                score += 50
            else:
                return 0

        # Team match
        if self.team_id:
            if team_id == self.team_id:
                score += 50
            else:
                return 0

        # Account match
        if self.account_id:
            score += 10

        return score if score > 0 else 1  # Minimum 1 if channel matched


@dataclass
class AgentConfig:
    """Configuration for a single agent.

    Reference: AgentConfig in config/types.agents.ts
    """
    id: str = "main"
    name: str = ""
    default: bool = False
    workspace: str = ""              # Per-agent working directory
    agent_dir: str = ""              # Per-agent state directory
    model: AgentModelConfig = field(default_factory=AgentModelConfig)
    skills: list[str] | None = None  # Skill allowlist (None = all)
    subagents: AgentSubagentsConfig = field(default_factory=AgentSubagentsConfig)
    tools_allow: list[str] = field(default_factory=list)
    tools_deny: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name or self.id,
            "default": self.default,
            "workspace": self.workspace,
            "model": self.model.primary,
        }


@dataclass
class AgentsConfig:
    """Top-level multi-agent configuration.

    Reference: AgentsConfig in config/types.agents.ts
    """
    agents: list[AgentConfig] = field(default_factory=lambda: [])
    bindings: list[AgentBinding] = field(default_factory=lambda: [])
    default_agent_id: str = "main"

    # Alias for backward-compat: cfg.list → cfg.agents
    @property
    def list(self) -> list[AgentConfig]:  # noqa: A003
        return self.agents

    def get_agent(self, agent_id: str) -> AgentConfig | None:
        """Get agent config by ID."""
        for agent in self.agents:
            if agent.id == agent_id:
                return agent
        return None

    def get_default(self) -> AgentConfig:
        """Get the default agent."""
        for agent in self.agents:
            if agent.default:
                return agent
        if self.agents:
            return self.agents[0]
        return AgentConfig(id="main", default=True)
