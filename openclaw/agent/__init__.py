"""Agent package — AI agent runtime (Phase 2).

Provides:
    - LLMProvider: Universal LLM caller via LiteLLM
    - AgentRuntime: Core agent loop (prompt → LLM → tools → respond)
    - Session compaction and model failover
    - System prompt builder
    - Workspace management
"""


def __getattr__(name: str):
    """Lazy imports to prevent circular dependencies."""
    if name == "LLMProvider":
        from openclaw.agent.models import LLMProvider
        return LLMProvider
    if name == "AgentRuntime":
        from openclaw.agent.runtime import AgentRuntime
        return AgentRuntime
    if name == "SessionManager":
        from openclaw.session.manager import SessionManager
        return SessionManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
