"""Plugin manifest — Definition and loading of plugin manifests.

Reference: src/plugins/manifest.ts → PluginManifest

Each plugin/extension has an openclaw.plugin.json or similar manifest
describing its identity, config schema, and capabilities.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

MANIFEST_FILENAME = "openclaw.plugin.json"
PYPROJECT_PLUGIN_KEY = "tool.openclaw.plugin"


@dataclass
class PluginManifest:
    """Plugin manifest with configuration schema and capabilities.

    Reference: PluginManifest in src/plugins/manifest.ts
    """
    id: str
    name: str = ""
    description: str = ""
    version: str = "0.0.0"
    kind: str = "extension"  # "extension" | "channel" | "provider" | "tool"
    config_schema: dict[str, Any] = field(default_factory=dict)
    channels: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    entry_point: str = ""  # Python module path or file path
    ui_hints: dict[str, Any] = field(default_factory=dict)
    # Channel-specific metadata
    channel_meta: dict[str, Any] = field(default_factory=dict)
    # Install info
    install_info: dict[str, Any] = field(default_factory=dict)


def load_plugin_manifest(directory: str) -> PluginManifest | None:
    """Load a plugin manifest from a directory.

    Looks for:
      1. openclaw.plugin.json (primary)
      2. pyproject.toml [tool.openclaw.plugin] section (fallback)
      3. plugin.json (legacy)
    """
    # Primary: openclaw.plugin.json
    manifest_path = os.path.join(directory, MANIFEST_FILENAME)
    if os.path.isfile(manifest_path):
        return _load_json_manifest(manifest_path, directory)

    # Legacy: plugin.json
    legacy_path = os.path.join(directory, "plugin.json")
    if os.path.isfile(legacy_path):
        return _load_json_manifest(legacy_path, directory)

    # Fallback: pyproject.toml
    pyproject_path = os.path.join(directory, "pyproject.toml")
    if os.path.isfile(pyproject_path):
        return _load_pyproject_manifest(pyproject_path, directory)

    return None


def _load_json_manifest(path: str, directory: str) -> PluginManifest | None:
    """Parse a JSON manifest file."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        if not isinstance(data, dict) or "id" not in data:
            log.warning("plugin_manifest_invalid", extra={"path": path})
            return None

        return PluginManifest(
            id=data["id"],
            name=data.get("name", data["id"]),
            description=data.get("description", ""),
            version=data.get("version", "0.0.0"),
            kind=data.get("kind", "extension"),
            config_schema=data.get("configSchema", {}),
            channels=data.get("channels", []),
            providers=data.get("providers", []),
            skills=data.get("skills", []),
            entry_point=data.get("entryPoint", data.get("entry_point", "")),
            ui_hints=data.get("uiHints", {}),
            channel_meta=data.get("channel", {}),
            install_info=data.get("install", {}),
        )
    except (json.JSONDecodeError, OSError) as exc:
        log.error("plugin_manifest_load_error", extra={"path": path, "error": str(exc)})
        return None


def _load_pyproject_manifest(path: str, directory: str) -> PluginManifest | None:
    """Parse plugin info from pyproject.toml."""
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ImportError:
            return None

    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)

        plugin_data = data.get("tool", {}).get("openclaw", {}).get("plugin")
        if not isinstance(plugin_data, dict) or "id" not in plugin_data:
            return None

        return PluginManifest(
            id=plugin_data["id"],
            name=plugin_data.get("name", plugin_data["id"]),
            description=plugin_data.get("description", ""),
            version=plugin_data.get("version", "0.0.0"),
            kind=plugin_data.get("kind", "extension"),
            entry_point=plugin_data.get("entry_point", ""),
            channels=plugin_data.get("channels", []),
        )
    except Exception as exc:
        log.error("pyproject_manifest_error", extra={"path": path, "error": str(exc)})
        return None


def save_plugin_manifest(manifest: PluginManifest, directory: str) -> str:
    """Save a plugin manifest as openclaw.plugin.json."""
    path = os.path.join(directory, MANIFEST_FILENAME)
    data = {
        "id": manifest.id,
        "name": manifest.name,
        "description": manifest.description,
        "version": manifest.version,
        "kind": manifest.kind,
        "configSchema": manifest.config_schema,
    }
    if manifest.channels:
        data["channels"] = manifest.channels
    if manifest.providers:
        data["providers"] = manifest.providers
    if manifest.entry_point:
        data["entryPoint"] = manifest.entry_point

    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

    return path
