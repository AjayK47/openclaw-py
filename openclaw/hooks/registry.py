"""Hook registry — Registration and dispatch for internal and plugin hooks.

Reference:
  - src/hooks/internal-hooks.ts → registerInternalHook, triggerInternalHook
  - src/plugins/hook-runner.ts → HookRunner, runVoidHook, runModifyingHook
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any

from .types import (
    InternalHookEvent,
    InternalHookHandler,
    PluginHookName,
    PluginHookRegistration,
    PluginHookHandler,
    PLUGIN_HOOK_NAMES,
)

log = logging.getLogger(__name__)


# =============================================================================
# INTERNAL HOOKS REGISTRY — Simple Map<event_key, handler[]>
# =============================================================================

_internal_handlers: dict[str, list[InternalHookHandler]] = defaultdict(list)


def register_internal_hook(event_key: str, handler: InternalHookHandler) -> None:
    """Register a handler for an internal hook event.

    Reference: registerInternalHook() in internal-hooks.ts

    Args:
        event_key: Event key like 'command', 'command:new', 'session:start', etc.
        handler: Async or sync callable that receives InternalHookEvent.
    """
    _internal_handlers[event_key].append(handler)
    log.debug("internal_hook_registered", extra={"event_key": event_key})


def unregister_internal_hook(event_key: str, handler: InternalHookHandler) -> None:
    """Remove a specific handler for an event key."""
    if event_key in _internal_handlers:
        _internal_handlers[event_key] = [
            h for h in _internal_handlers[event_key] if h is not handler
        ]


def clear_internal_hooks() -> None:
    """Clear all registered internal hooks (for testing)."""
    _internal_handlers.clear()


async def trigger_internal_hook(event: InternalHookEvent) -> None:
    """Dispatch an internal hook event to all registered handlers.

    Reference: triggerInternalHook() in internal-hooks.ts

    Dispatches to both the general type handlers and specific type:action handlers.
    Handlers are called sequentially; errors are caught and logged.
    """
    # Collect handlers: general type + specific type:action
    type_handlers = _internal_handlers.get(event.type, [])
    specific_handlers = _internal_handlers.get(event.event_key, [])
    all_handlers = [*type_handlers, *specific_handlers]

    if not all_handlers:
        return

    log.debug("trigger_internal_hook", extra={
        "event_key": event.event_key,
        "handler_count": len(all_handlers),
    })

    for handler in all_handlers:
        try:
            result = handler(event)
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:
            log.error("internal_hook_error", extra={
                "event_key": event.event_key,
                "handler": getattr(handler, "__name__", str(handler)),
                "error": str(exc),
            })


# =============================================================================
# PLUGIN HOOK RUNNER — Typed lifecycle hooks with priority
# =============================================================================

class HookRunner:
    """Manages and executes plugin lifecycle hooks.

    Reference: HookRunner in plugins/hook-runner.ts

    Two execution modes:
      - run_void: Fire-and-forget, all handlers in parallel
      - run_modifying: Sequential, each handler can modify the data
    """

    def __init__(self) -> None:
        self._hooks: dict[str, list[PluginHookRegistration]] = defaultdict(list)

    def register(self, registration: PluginHookRegistration) -> None:
        """Register a plugin hook handler."""
        self._hooks[registration.hook_name].append(registration)
        # Keep sorted by priority
        self._hooks[registration.hook_name].sort(key=lambda r: r.priority)
        log.debug("plugin_hook_registered", extra={
            "plugin_id": registration.plugin_id,
            "hook_name": registration.hook_name,
            "priority": registration.priority,
        })

    def unregister(self, plugin_id: str, hook_name: str | None = None) -> int:
        """Remove all hooks for a plugin (optionally filtered by hook name)."""
        removed = 0
        keys = [hook_name] if hook_name else list(self._hooks.keys())
        for key in keys:
            if key in self._hooks:
                before = len(self._hooks[key])
                self._hooks[key] = [r for r in self._hooks[key] if r.plugin_id != plugin_id]
                removed += before - len(self._hooks[key])
        return removed

    def has_hooks(self, hook_name: str) -> bool:
        """Check if any handlers are registered for a hook."""
        return bool(self._hooks.get(hook_name))

    def list_hooks(self, hook_name: str | None = None) -> list[PluginHookRegistration]:
        """List registered hooks, optionally filtered by name."""
        if hook_name:
            return list(self._hooks.get(hook_name, []))
        return [r for regs in self._hooks.values() for r in regs]

    async def run_void(
        self,
        hook_name: str,
        event_data: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        """Run all handlers for a hook in parallel (fire-and-forget).

        Reference: runVoidHook() in hook-runner.ts
        """
        handlers = self._hooks.get(hook_name, [])
        if not handlers:
            return

        data = event_data or {}
        ctx = context or {}

        tasks = []
        for reg in handlers:
            try:
                result = reg.handler(data, ctx)
                if asyncio.iscoroutine(result):
                    tasks.append(asyncio.ensure_future(result))
            except Exception as exc:
                log.error("plugin_hook_void_error", extra={
                    "hook_name": hook_name,
                    "plugin_id": reg.plugin_id,
                    "error": str(exc),
                })

        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for i, r in enumerate(results):
                if isinstance(r, Exception):
                    log.error("plugin_hook_void_task_error", extra={
                        "hook_name": hook_name,
                        "error": str(r),
                    })

    async def run_modifying(
        self,
        hook_name: str,
        event_data: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run handlers sequentially; each can modify the data.

        Reference: runModifyingHook() in hook-runner.ts

        Returns the final (possibly modified) event data.
        """
        handlers = self._hooks.get(hook_name, [])
        if not handlers:
            return event_data

        ctx = context or {}
        current_data = dict(event_data)

        for reg in handlers:
            try:
                result = reg.handler(current_data, ctx)
                if asyncio.iscoroutine(result):
                    result = await result
                if isinstance(result, dict):
                    current_data = result
            except Exception as exc:
                log.error("plugin_hook_modifying_error", extra={
                    "hook_name": hook_name,
                    "plugin_id": reg.plugin_id,
                    "error": str(exc),
                })

        return current_data

    def clear(self) -> None:
        """Clear all registered hooks (for testing)."""
        self._hooks.clear()


# =============================================================================
# MODULE-LEVEL SINGLETON
# =============================================================================

_hook_runner: HookRunner | None = None


def get_hook_runner() -> HookRunner:
    """Get or create the global HookRunner singleton."""
    global _hook_runner
    if _hook_runner is None:
        _hook_runner = HookRunner()
    return _hook_runner


def reset_hook_runner() -> None:
    """Reset the global HookRunner (for testing)."""
    global _hook_runner
    _hook_runner = None
