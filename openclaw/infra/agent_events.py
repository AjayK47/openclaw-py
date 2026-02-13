"""
Agent Events: Global pub/sub system for real-time agent event broadcasting
============================================================================

When the agent processes a message, it emits events in real-time:
  - lifecycle: start, end, error (agent run lifecycle)
  - assistant: text deltas (streaming LLM output)
  - tool: tool call start/end/result
  - error: runtime errors

Gateway clients (WebChat, Control UI) subscribe to these events to get
streaming updates. The gateway broadcasts them as "agent" and "chat"
WebSocket events.

Reference:
    reference-repo/src/infra/agent-events.ts → emitAgentEvent()
    reference-repo/src/gateway/server-chat.ts → createAgentEventHandler()
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

from openclaw.infra import get_logger

log = get_logger("agent-events")


# =============================================================================
# EVENT TYPES
# =============================================================================

@dataclass
class AgentEventPayload:
    """A single agent event.

    Reference: AgentEventPayload in agent-events.ts
    """
    run_id: str
    stream: str  # "lifecycle" | "assistant" | "tool" | "error"
    data: dict[str, Any] = field(default_factory=dict)
    session_key: str | None = None
    seq: int = 0
    ts: int = 0


# Listener callback type: receives an AgentEventPayload
AgentEventListener = Callable[[AgentEventPayload], Any]

# Async listener callback type
AsyncAgentEventListener = Callable[[AgentEventPayload], Awaitable[Any]]


# =============================================================================
# AGENT EVENT BUS (singleton)
# =============================================================================

class AgentEventBus:
    """Global event bus for agent events.

    Reference: listeners Set + emitAgentEvent() in agent-events.ts

    This is a simple pub/sub system:
    - The agent runtime emits events during processing
    - The gateway subscribes to broadcast them to WS clients
    - Supports both sync and async listeners
    """

    def __init__(self) -> None:
        self._listeners: list[AgentEventListener] = []
        self._async_listeners: list[AsyncAgentEventListener] = []
        self._seq_by_run: dict[str, int] = {}
        self._run_contexts: dict[str, dict[str, Any]] = {}
        # Track active runs for abort/status checking
        self._active_runs: dict[str, _ActiveRun] = {}

    # --- Run context registration ---
    # Reference: registerAgentRunContext() / getAgentRunContext()

    def register_run_context(self, run_id: str, context: dict[str, Any]) -> None:
        """Register context for a run (session_key, etc.)."""
        self._run_contexts[run_id] = context

    def get_run_context(self, run_id: str) -> dict[str, Any] | None:
        return self._run_contexts.get(run_id)

    def clear_run_context(self, run_id: str) -> None:
        self._run_contexts.pop(run_id, None)
        self._seq_by_run.pop(run_id, None)

    # --- Active run tracking ---
    # Reference: ACTIVE_EMBEDDED_RUNS in runs.ts

    def register_active_run(
        self,
        run_id: str,
        session_key: str,
        abort_event: asyncio.Event | None = None,
    ) -> None:
        """Register an active agent run."""
        self._active_runs[run_id] = _ActiveRun(
            run_id=run_id,
            session_key=session_key,
            abort_event=abort_event or asyncio.Event(),
            started_at=time.time(),
        )

    def deregister_active_run(self, run_id: str) -> None:
        """Remove a completed/aborted run."""
        self._active_runs.pop(run_id, None)

    def is_run_active(self, run_id: str) -> bool:
        return run_id in self._active_runs

    def get_active_run(self, run_id: str) -> _ActiveRun | None:
        return self._active_runs.get(run_id)

    def get_active_runs_for_session(self, session_key: str) -> list[_ActiveRun]:
        """Get all active runs for a session key."""
        return [
            r for r in self._active_runs.values()
            if r.session_key == session_key
        ]

    def abort_runs_for_session(self, session_key: str) -> list[str]:
        """Abort all active runs for a session. Returns list of aborted run IDs."""
        aborted = []
        for run in self.get_active_runs_for_session(session_key):
            run.abort_event.set()
            aborted.append(run.run_id)
        return aborted

    def abort_run(self, run_id: str) -> bool:
        """Abort a specific run. Returns True if found."""
        run = self._active_runs.get(run_id)
        if run:
            run.abort_event.set()
            return True
        return False

    # --- Listener management ---

    def add_listener(self, listener: AgentEventListener) -> None:
        """Subscribe to agent events (sync callback)."""
        self._listeners.append(listener)

    def remove_listener(self, listener: AgentEventListener) -> None:
        """Unsubscribe from agent events."""
        try:
            self._listeners.remove(listener)
        except ValueError:
            pass

    def add_async_listener(self, listener: AsyncAgentEventListener) -> None:
        """Subscribe to agent events (async callback)."""
        self._async_listeners.append(listener)

    def remove_async_listener(self, listener: AsyncAgentEventListener) -> None:
        try:
            self._async_listeners.remove(listener)
        except ValueError:
            pass

    # --- Event emission ---
    # Reference: emitAgentEvent() in agent-events.ts

    def emit(
        self,
        run_id: str,
        stream: str,
        data: dict[str, Any] | None = None,
        session_key: str | None = None,
    ) -> AgentEventPayload:
        """Emit an agent event to all listeners.

        Args:
            run_id: Unique ID for this agent run
            stream: Event stream type (lifecycle, assistant, tool, error)
            data: Event-specific data
            session_key: Session this run belongs to

        Returns:
            The enriched event payload
        """
        # Auto-increment sequence per run
        next_seq = (self._seq_by_run.get(run_id) or 0) + 1
        self._seq_by_run[run_id] = next_seq

        # Resolve session_key from run context if not provided
        if not session_key:
            ctx = self._run_contexts.get(run_id)
            if ctx:
                session_key = ctx.get("session_key")

        event = AgentEventPayload(
            run_id=run_id,
            stream=stream,
            data=data or {},
            session_key=session_key,
            seq=next_seq,
            ts=int(time.time() * 1000),
        )

        # Notify sync listeners
        for listener in self._listeners:
            try:
                listener(event)
            except Exception as e:
                log.error("agent_event_listener_error", error=str(e))

        # Schedule async listeners
        for async_listener in self._async_listeners:
            try:
                asyncio.ensure_future(async_listener(event))
            except Exception as e:
                log.error("agent_event_async_listener_error", error=str(e))

        return event

    # --- Convenience emitters ---

    def emit_lifecycle_start(self, run_id: str, session_key: str | None = None, **extra: Any) -> None:
        self.emit(run_id, "lifecycle", {"phase": "start", **extra}, session_key)

    def emit_lifecycle_end(self, run_id: str, session_key: str | None = None, **extra: Any) -> None:
        self.emit(run_id, "lifecycle", {"phase": "end", **extra}, session_key)

    def emit_lifecycle_error(self, run_id: str, error: str, session_key: str | None = None) -> None:
        self.emit(run_id, "lifecycle", {"phase": "error", "error": error}, session_key)

    def emit_assistant_text(self, run_id: str, text: str, session_key: str | None = None) -> None:
        self.emit(run_id, "assistant", {"text": text}, session_key)

    def emit_tool_start(self, run_id: str, tool_name: str, tool_call_id: str, session_key: str | None = None) -> None:
        self.emit(run_id, "tool", {"phase": "start", "tool": tool_name, "toolCallId": tool_call_id}, session_key)

    def emit_tool_end(self, run_id: str, tool_name: str, tool_call_id: str, session_key: str | None = None) -> None:
        self.emit(run_id, "tool", {"phase": "end", "tool": tool_name, "toolCallId": tool_call_id}, session_key)

    def emit_error(self, run_id: str, error: str, session_key: str | None = None) -> None:
        self.emit(run_id, "error", {"message": error}, session_key)


@dataclass
class _ActiveRun:
    """Tracks an active agent run."""
    run_id: str
    session_key: str
    abort_event: asyncio.Event
    started_at: float = 0.0
    is_streaming: bool = False


# =============================================================================
# SINGLETON
# =============================================================================

_event_bus: AgentEventBus | None = None


def get_event_bus() -> AgentEventBus:
    """Get the global agent event bus singleton."""
    global _event_bus
    if _event_bus is None:
        _event_bus = AgentEventBus()
    return _event_bus
