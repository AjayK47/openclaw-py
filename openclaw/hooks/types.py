"""Hook types — Event and handler definitions.

Reference:
  - src/hooks/internal-hooks.ts → InternalHookEvent, InternalHookHandler
  - src/hooks/types.ts → Hook, HookEntry
  - src/plugins/types.ts → PluginHookName, PluginHookRegistration
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable, Literal


# =============================================================================
# INTERNAL HOOKS — Simple event-driven system
# =============================================================================

InternalHookEventType = Literal["command", "session", "agent", "gateway"]


@dataclass
class InternalHookEvent:
    """An event dispatched through the internal hook system.

    Reference: InternalHookEvent in internal-hooks.ts
    """
    type: InternalHookEventType
    action: str
    session_key: str = ""
    context: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    messages: list[str] = field(default_factory=list)

    @property
    def event_key(self) -> str:
        """Full event key: 'type:action' (e.g., 'command:new')."""
        return f"{self.type}:{self.action}"


# Handler signature: receives an event, returns nothing
InternalHookHandler = Callable[[InternalHookEvent], Awaitable[None] | None]


# =============================================================================
# HOOK DEFINITION — Loaded from HOOK.md files
# =============================================================================

@dataclass
class HookMetadata:
    """Metadata from a HOOK.md frontmatter.

    Reference: OpenClawHookMetadata in types.ts
    """
    events: list[str] = field(default_factory=list)  # e.g., ["command:new", "session"]
    emoji: str = ""
    requires: dict[str, Any] = field(default_factory=dict)


@dataclass
class HookEntry:
    """A loaded hook entry (from HOOK.md + handler module).

    Reference: HookEntry in types.ts
    """
    name: str
    description: str = ""
    source: str = "openclaw-bundled"
    file_path: str = ""
    base_dir: str = ""
    events: list[str] = field(default_factory=list)
    metadata: HookMetadata = field(default_factory=HookMetadata)
    handler: InternalHookHandler | None = None


# =============================================================================
# PLUGIN HOOKS — Typed lifecycle hooks
# =============================================================================

PLUGIN_HOOK_NAMES = [
    "before_agent_start",
    "agent_end",
    "before_compaction",
    "after_compaction",
    "message_received",
    "message_sending",
    "message_sent",
    "before_tool_call",
    "after_tool_call",
    "tool_result_persist",
    "session_start",
    "session_end",
    "gateway_start",
    "gateway_stop",
]

PluginHookName = Literal[
    "before_agent_start",
    "agent_end",
    "before_compaction",
    "after_compaction",
    "message_received",
    "message_sending",
    "message_sent",
    "before_tool_call",
    "after_tool_call",
    "tool_result_persist",
    "session_start",
    "session_end",
    "gateway_start",
    "gateway_stop",
]

# Plugin hook handler: receives (event_data, context) -> optional modified data
PluginHookHandler = Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any] | None] | dict[str, Any] | None]


@dataclass
class PluginHookRegistration:
    """A registered plugin hook handler.

    Reference: PluginHookRegistration in plugins/types.ts
    """
    plugin_id: str
    hook_name: str  # PluginHookName
    handler: PluginHookHandler
    priority: int = 100  # Lower = runs first
    source: str = ""
