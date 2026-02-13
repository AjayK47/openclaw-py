"""
Agent Router: Route messages to the correct agent
====================================================

Uses the bindings system to determine which agent handles
a given message based on channel, peer, guild, team.

Reference:
    reference-repo/src/routing/resolve-route.ts
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from openclaw.agents.config import AgentsConfig, AgentConfig, AgentBinding
from openclaw.session.key import build_session_key
from openclaw.infra import get_logger

log = get_logger("agents.router")


@dataclass
class ResolvedRoute:
    """Result of routing a message to an agent.

    Reference: ResolvedAgentRoute in resolve-route.ts
    """
    agent_id: str
    agent_config: AgentConfig
    session_key: str
    matched_binding: AgentBinding | None = None


class AgentRouter:
    """Routes inbound messages to the correct agent.

    Reference: resolveAgentRoute() in resolve-route.ts

    Resolution priority (highest first):
    1. Peer match (specific user/chat)
    2. Guild/team match
    3. Channel match
    4. Default agent
    """

    def __init__(self, config: AgentsConfig) -> None:
        self._config = config

    def resolve(
        self,
        *,
        channel: str = "",
        peer_kind: str = "direct",
        peer_id: str = "",
        guild_id: str = "",
        team_id: str = "",
    ) -> ResolvedRoute:
        """Resolve which agent should handle a message.

        Reference: resolveAgentRoute() in resolve-route.ts
        """
        best_binding: AgentBinding | None = None
        best_score = 0

        for binding in self._config.bindings:
            score = binding.matches(
                channel=channel,
                peer_kind=peer_kind,
                peer_id=peer_id,
                guild_id=guild_id,
                team_id=team_id,
            )
            if score > best_score:
                best_score = score
                best_binding = binding

        # Determine agent
        if best_binding:
            agent_id = best_binding.agent_id
        else:
            agent_id = self._config.default_agent_id

        # Get agent config
        agent_config = self._config.get_agent(agent_id)
        if agent_config is None:
            agent_config = self._config.get_default()
            agent_id = agent_config.id

        # Build session key
        session_key = build_session_key(
            channel=channel,
            kind=peer_kind,
            peer_id=peer_id,
            agent_id=agent_id,
        )

        log.debug(
            "route_resolved",
            agent_id=agent_id,
            channel=channel,
            peer_id=peer_id,
            matched=best_binding is not None,
        )

        return ResolvedRoute(
            agent_id=agent_id,
            agent_config=agent_config,
            session_key=session_key,
            matched_binding=best_binding,
        )
