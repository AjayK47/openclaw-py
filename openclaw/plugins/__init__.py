"""Plugins package — Extension and plugin management.

Reference: src/plugins/ in the reference repo.

Provides:
  - PluginManifest: Plugin configuration and metadata
  - PluginRegistry: Registration, lifecycle, and discovery
  - PluginApi: API exposed to plugins for registering hooks, channels, tools
"""

from .manifest import PluginManifest, load_plugin_manifest
from .registry import PluginRegistry, get_plugin_registry
from .api import PluginApi

__all__ = [
    "PluginManifest",
    "load_plugin_manifest",
    "PluginRegistry",
    "get_plugin_registry",
    "PluginApi",
]
