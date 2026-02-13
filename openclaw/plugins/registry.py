"""Plugin registry — Discovery, loading, lifecycle management.

Reference: src/plugins/registry.ts, src/plugins/loader.ts

Manages:
  - Plugin discovery from directories
  - Manifest loading and validation
  - Plugin lifecycle (load, enable, disable, unload)
  - Collected registrations (channels, tools, routes) from plugins
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

from .manifest import PluginManifest, load_plugin_manifest
from .api import PluginApi

log = logging.getLogger(__name__)


@dataclass
class LoadedPlugin:
    """A loaded and registered plugin."""
    manifest: PluginManifest
    api: PluginApi
    module: Any = None
    enabled: bool = True
    directory: str = ""
    error: str = ""


class PluginRegistry:
    """Central registry for managing plugins.

    Reference: PluginRegistry in src/plugins/registry.ts
    """

    def __init__(self) -> None:
        self._plugins: dict[str, LoadedPlugin] = {}
        self._channel_plugins: dict[str, Any] = {}
        self._plugin_tools: dict[str, Any] = {}
        self._plugin_routes: list[dict[str, Any]] = []
        self._plugin_configs: dict[str, dict[str, Any]] = {}
        self._search_dirs: list[str] = []

    # ---- Discovery ----

    def add_search_directory(self, directory: str) -> None:
        """Add a directory to search for plugins."""
        if directory not in self._search_dirs and os.path.isdir(directory):
            self._search_dirs.append(directory)

    def discover(self) -> list[PluginManifest]:
        """Discover available plugins from search directories.

        Returns list of manifests found (not yet loaded).
        """
        manifests: list[PluginManifest] = []

        for search_dir in self._search_dirs:
            if not os.path.isdir(search_dir):
                continue

            for entry in os.listdir(search_dir):
                plugin_dir = os.path.join(search_dir, entry)
                if not os.path.isdir(plugin_dir):
                    continue

                manifest = load_plugin_manifest(plugin_dir)
                if manifest:
                    manifests.append(manifest)
                    log.debug("plugin_discovered", extra={
                        "id": manifest.id,
                        "dir": plugin_dir,
                    })

        return manifests

    # ---- Loading ----

    def load_plugin(
        self,
        directory: str,
        *,
        config: dict[str, Any] | None = None,
    ) -> LoadedPlugin:
        """Load a plugin from a directory.

        1. Loads the manifest
        2. Creates a PluginApi
        3. Imports the entry point module
        4. Calls the module's register(api) function

        Returns the LoadedPlugin.
        """
        manifest = load_plugin_manifest(directory)
        if manifest is None:
            plugin = LoadedPlugin(
                manifest=PluginManifest(id="unknown"),
                api=PluginApi("unknown"),
                directory=directory,
                enabled=False,
                error=f"No valid manifest found in {directory}",
            )
            return plugin

        # Store config
        if config:
            self._plugin_configs[manifest.id] = config

        # Create API
        api = PluginApi(manifest.id)

        # Load the module
        module = None
        error = ""
        try:
            module = self._import_plugin_module(manifest, directory)
            if module and hasattr(module, "register"):
                module.register(api)
                log.info("plugin_registered", extra={
                    "id": manifest.id,
                    "summary": api.summary(),
                })
            elif module and hasattr(module, "plugin"):
                # Alternative: module exports a plugin definition dict
                defn = module.plugin
                if isinstance(defn, dict) and "register" in defn:
                    defn["register"](api)
        except Exception as exc:
            error = str(exc)
            log.error("plugin_load_error", extra={
                "id": manifest.id,
                "error": error,
            })

        plugin = LoadedPlugin(
            manifest=manifest,
            api=api,
            module=module,
            enabled=not error,
            directory=directory,
            error=error,
        )
        self._plugins[manifest.id] = plugin
        return plugin

    def _import_plugin_module(
        self, manifest: PluginManifest, directory: str
    ) -> Any:
        """Import the plugin's entry point module."""
        entry = manifest.entry_point

        # If entry_point is a Python module path (e.g., "openclaw.plugins.msteams")
        if entry and "." in entry and not entry.endswith(".py"):
            try:
                return importlib.import_module(entry)
            except ImportError:
                pass

        # If entry_point is a file path
        if entry:
            module_path = os.path.join(directory, entry)
        else:
            # Try common entry points
            for candidate in ["__init__.py", "plugin.py", "index.py"]:
                candidate_path = os.path.join(directory, candidate)
                if os.path.isfile(candidate_path):
                    module_path = candidate_path
                    break
            else:
                return None

        if not os.path.isfile(module_path):
            return None

        module_name = f"openclaw_plugin_{manifest.id}"
        spec = importlib.util.spec_from_file_location(module_name, module_path)
        if spec is None or spec.loader is None:
            return None

        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module

    # ---- Lifecycle ----

    def enable_plugin(self, plugin_id: str) -> bool:
        """Enable a loaded plugin."""
        if plugin_id in self._plugins:
            self._plugins[plugin_id].enabled = True
            return True
        return False

    def disable_plugin(self, plugin_id: str) -> bool:
        """Disable a loaded plugin."""
        if plugin_id in self._plugins:
            self._plugins[plugin_id].enabled = False
            return True
        return False

    def unload_plugin(self, plugin_id: str) -> bool:
        """Unload a plugin completely."""
        if plugin_id not in self._plugins:
            return False

        plugin = self._plugins[plugin_id]

        # Clean up registered hooks
        from openclaw.hooks.registry import get_hook_runner
        runner = get_hook_runner()
        runner.unregister(plugin_id)

        # Remove channel registrations
        self._channel_plugins.pop(plugin_id, None)

        # Remove tool registrations
        tools_to_remove = [
            name for name, defn in self._plugin_tools.items()
            if defn.get("plugin_id") == plugin_id
        ]
        for name in tools_to_remove:
            self._plugin_tools.pop(name, None)

        # Remove routes
        self._plugin_routes = [
            r for r in self._plugin_routes if r.get("plugin_id") != plugin_id
        ]

        # Remove config
        self._plugin_configs.pop(plugin_id, None)

        # Remove from registry
        del self._plugins[plugin_id]

        log.info("plugin_unloaded", extra={"id": plugin_id})
        return True

    # ---- Query ----

    def get_plugin(self, plugin_id: str) -> LoadedPlugin | None:
        """Get a loaded plugin by ID."""
        return self._plugins.get(plugin_id)

    def list_plugins(self) -> list[LoadedPlugin]:
        """List all loaded plugins."""
        return list(self._plugins.values())

    def get_channel_plugins(self) -> dict[str, Any]:
        """Get all registered channel plugins."""
        return dict(self._channel_plugins)

    def get_plugin_tools(self) -> dict[str, Any]:
        """Get all registered plugin tools."""
        return dict(self._plugin_tools)

    def get_plugin_routes(self) -> list[dict[str, Any]]:
        """Get all registered plugin HTTP routes."""
        return list(self._plugin_routes)

    # ---- Bulk Operations ----

    def load_all_from_directory(
        self,
        directory: str,
        *,
        configs: dict[str, dict[str, Any]] | None = None,
    ) -> list[LoadedPlugin]:
        """Load all plugins from a directory.

        Args:
            directory: Directory containing plugin subdirectories
            configs: Optional per-plugin configs keyed by plugin ID
        """
        loaded: list[LoadedPlugin] = []
        configs = configs or {}

        if not os.path.isdir(directory):
            return loaded

        for entry in sorted(os.listdir(directory)):
            plugin_dir = os.path.join(directory, entry)
            if not os.path.isdir(plugin_dir):
                continue

            manifest = load_plugin_manifest(plugin_dir)
            if manifest:
                config = configs.get(manifest.id, {})
                plugin = self.load_plugin(plugin_dir, config=config)
                loaded.append(plugin)

        return loaded

    def clear(self) -> None:
        """Clear all registrations (for testing)."""
        self._plugins.clear()
        self._channel_plugins.clear()
        self._plugin_tools.clear()
        self._plugin_routes.clear()
        self._plugin_configs.clear()


# =============================================================================
# MODULE-LEVEL SINGLETON
# =============================================================================

_plugin_registry: PluginRegistry | None = None


def get_plugin_registry() -> PluginRegistry:
    """Get or create the global PluginRegistry singleton."""
    global _plugin_registry
    if _plugin_registry is None:
        _plugin_registry = PluginRegistry()
    return _plugin_registry


def reset_plugin_registry() -> None:
    """Reset the global PluginRegistry (for testing)."""
    global _plugin_registry
    if _plugin_registry:
        _plugin_registry.clear()
    _plugin_registry = None
