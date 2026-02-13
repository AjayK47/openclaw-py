"""Hooks package — Event-driven hook system for extensibility.

Reference: src/hooks/ in the reference repo.

Provides two hook systems:
  1. Internal hooks — Simple event-driven hooks (command, session, agent, gateway)
  2. Plugin hooks — Typed lifecycle hooks (before_agent_start, message_received, etc.)
"""

from .types import (
    InternalHookEvent,
    InternalHookHandler,
    PluginHookName,
    PluginHookRegistration,
    PLUGIN_HOOK_NAMES,
)
from .registry import (
    register_internal_hook,
    unregister_internal_hook,
    trigger_internal_hook,
    clear_internal_hooks,
    get_hook_runner,
    HookRunner,
)

__all__ = [
    "InternalHookEvent",
    "InternalHookHandler",
    "PluginHookName",
    "PluginHookRegistration",
    "PLUGIN_HOOK_NAMES",
    "register_internal_hook",
    "unregister_internal_hook",
    "trigger_internal_hook",
    "clear_internal_hooks",
    "get_hook_runner",
    "HookRunner",
]
