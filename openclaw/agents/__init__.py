"""
Multi-Agent: Agent configuration, routing, and sub-agent spawning
===================================================================

Provides:
  - Multiple agent configurations (each with own workspace, model, tools)
  - Channel/peer → agent routing (bindings system)
  - Sub-agent spawning (sessions_spawn tool)
  - Agent-to-agent messaging (sessions_send tool)

Reference:
    reference-repo/src/agents/agent-scope.ts
    reference-repo/src/config/types.agents.ts
    reference-repo/src/agents/subagent-registry.ts
"""

from openclaw.agents.config import AgentConfig, AgentsConfig, AgentBinding
from openclaw.agents.router import AgentRouter, ResolvedRoute
from openclaw.agents.registry import AgentRegistry, get_agent_registry
from openclaw.agents.subagent import SubagentRegistry, SubagentRun

__all__ = [
    "AgentConfig",
    "AgentsConfig",
    "AgentBinding",
    "AgentRouter",
    "ResolvedRoute",
    "AgentRegistry",
    "get_agent_registry",
    "SubagentRegistry",
    "SubagentRun",
]
