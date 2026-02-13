"""Plugin API — Interface exposed to plugins for registration.

Reference: src/plugins/types.ts → OpenClawPluginApi

Plugins use this API to register hooks, channels, tools, and routes.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Awaitable

from openclaw.hooks.types import (
    InternalHookHandler,
    PluginHookRegistration,
    PluginHookHandler,
)

log = logging.getLogger(__name__)


class PluginApi:
    """API object passed to plugins during registration.

    Reference: OpenClawPluginApi in src/plugins/types.ts

    Provides methods for plugins to register:
      - Internal hooks (event-driven)
      - Plugin hooks (typed lifecycle)
      - Channels
      - Tools
      - HTTP routes
      - Config access
    """

    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id
        self._registered_hooks: list[str] = []
        self._registered_channels: list[str] = []
        self._registered_tools: list[str] = []
        self._registered_routes: list[dict[str, Any]] = []

    # ---- Internal Hooks ----

    def register_hook(
        self,
        events: str | list[str],
        handler: InternalHookHandler,
    ) -> None:
        """Register an internal hook handler for one or more event keys.

        Args:
            events: Event key(s) like 'command:new', 'session:start'
            handler: Async or sync handler function
        """
        from openclaw.hooks.registry import register_internal_hook

        if isinstance(events, str):
            events = [events]

        for event_key in events:
            register_internal_hook(event_key, handler)
            self._registered_hooks.append(event_key)
            log.debug("plugin_api_hook_registered", extra={
                "plugin_id": self.plugin_id,
                "event_key": event_key,
            })

    # ---- Plugin Lifecycle Hooks ----

    def on(
        self,
        hook_name: str,
        handler: PluginHookHandler,
        *,
        priority: int = 100,
    ) -> None:
        """Register a typed plugin lifecycle hook.

        Reference: api.on() in the reference repo

        Args:
            hook_name: One of the PLUGIN_HOOK_NAMES
            handler: Async handler(event_data, context) -> optional modified data
            priority: Lower runs first (default 100)
        """
        from openclaw.hooks.registry import get_hook_runner

        registration = PluginHookRegistration(
            plugin_id=self.plugin_id,
            hook_name=hook_name,
            handler=handler,
            priority=priority,
            source=f"plugin:{self.plugin_id}",
        )
        get_hook_runner().register(registration)

    # ---- Channel Registration ----

    def register_channel(self, channel_config: dict[str, Any]) -> None:
        """Register a channel plugin.

        Args:
            channel_config: Dict with 'plugin' (ChannelPlugin instance) and optional metadata
        """
        channel_id = channel_config.get("id", channel_config.get("plugin_id", self.plugin_id))
        self._registered_channels.append(channel_id)
        log.info("plugin_api_channel_registered", extra={
            "plugin_id": self.plugin_id,
            "channel_id": channel_id,
        })

        # Store for later retrieval by the registry
        from openclaw.plugins.registry import get_plugin_registry
        registry = get_plugin_registry()
        registry._channel_plugins[channel_id] = channel_config

    # ---- Tool Registration ----

    def register_tool(self, tool_definition: dict[str, Any]) -> None:
        """Register a custom tool.

        Args:
            tool_definition: Dict with tool schema, execute function, etc.
        """
        tool_name = tool_definition.get("name", "unknown")
        self._registered_tools.append(tool_name)
        log.info("plugin_api_tool_registered", extra={
            "plugin_id": self.plugin_id,
            "tool_name": tool_name,
        })

        from openclaw.plugins.registry import get_plugin_registry
        registry = get_plugin_registry()
        registry._plugin_tools[tool_name] = tool_definition

    # ---- HTTP Route Registration ----

    def register_route(
        self,
        method: str,
        path: str,
        handler: Callable[..., Awaitable[Any] | Any],
        *,
        description: str = "",
    ) -> None:
        """Register an HTTP route for the plugin.

        These routes are mounted under /plugins/<plugin_id>/ in the gateway.

        Args:
            method: HTTP method (GET, POST, etc.)
            path: Route path (e.g., /webhook, /status)
            handler: Route handler function
            description: Optional description
        """
        route = {
            "method": method.upper(),
            "path": path,
            "handler": handler,
            "description": description,
            "plugin_id": self.plugin_id,
        }
        self._registered_routes.append(route)

        from openclaw.plugins.registry import get_plugin_registry
        registry = get_plugin_registry()
        registry._plugin_routes.append(route)

        log.info("plugin_api_route_registered", extra={
            "plugin_id": self.plugin_id,
            "method": method.upper(),
            "path": path,
        })

    # ---- Config Access ----

    def get_config(self, key: str = "", default: Any = None) -> Any:
        """Get plugin-specific configuration.

        Args:
            key: Dot-notation config key (e.g., 'server.port')
            default: Default value if not found
        """
        from openclaw.plugins.registry import get_plugin_registry
        registry = get_plugin_registry()
        plugin_config = registry._plugin_configs.get(self.plugin_id, {})

        if not key:
            return plugin_config

        # Navigate dot notation
        current = plugin_config
        for part in key.split("."):
            if isinstance(current, dict):
                current = current.get(part, default)
            else:
                return default
        return current

    # ---- Summary ----

    def summary(self) -> dict[str, Any]:
        """Get a summary of what this plugin has registered."""
        return {
            "plugin_id": self.plugin_id,
            "hooks": self._registered_hooks,
            "channels": self._registered_channels,
            "tools": self._registered_tools,
            "routes": [
                {"method": r["method"], "path": r["path"]}
                for r in self._registered_routes
            ],
        }
