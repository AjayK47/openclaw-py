"""Legacy config migration — Migrate old config formats to current.

Reference: Config migration from older openclaw versions.

Provides:
  - Version detection of config files
  - Migration from v0.x flat config to v1.x nested config
  - Backup before migration
  - Migration log / audit trail
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

CURRENT_CONFIG_VERSION = 2

# Known legacy config keys that map to current nested paths
LEGACY_KEY_MAP: dict[str, str] = {
    # v0.x flat keys → v1.x nested paths
    "openai_api_key": "providers.openai.api_key",
    "anthropic_api_key": "providers.anthropic.api_key",
    "model": "agent.model",
    "system_prompt": "agent.system_prompt",
    "max_tokens": "agent.max_tokens",
    "temperature": "agent.temperature",
    "telegram_token": "channels.telegram.token",
    "telegram_allowed_users": "channels.telegram.allowed_users",
    "discord_token": "channels.discord.token",
    "discord_allowed_users": "channels.discord.allowed_users",
    "slack_token": "channels.slack.bot_token",
    "slack_app_token": "channels.slack.app_token",
    "whatsapp_verify_token": "channels.whatsapp.verify_token",
    "whatsapp_access_token": "channels.whatsapp.access_token",
    "web_port": "gateway.port",
    "workspace": "agent.workspace",
    "memory_dir": "memory.dir",
    "log_level": "logging.level",
    "skills_dir": "skills.directories",
    "max_turns": "agent.max_turns",
    "approval_mode": "security.exec_approval",
}


@dataclass
class MigrationResult:
    """Result of a config migration."""
    migrated: bool = False
    from_version: int = 0
    to_version: int = CURRENT_CONFIG_VERSION
    changes: list[str] = field(default_factory=list)
    backup_path: str = ""
    errors: list[str] = field(default_factory=list)


def detect_config_version(config: dict[str, Any]) -> int:
    """Detect the config format version."""
    if "config_version" in config:
        return int(config["config_version"])
    if "_version" in config:
        return int(config["_version"])

    # Heuristic: if it has flat keys like 'openai_api_key', it's v0
    flat_keys = set(LEGACY_KEY_MAP.keys())
    if flat_keys & set(config.keys()):
        return 0

    # If it has nested structure with 'providers', 'channels', etc., it's v1+
    if any(k in config for k in ("providers", "channels", "agent", "gateway")):
        return 1

    return 0


def migrate_config(
    config: dict[str, Any],
    *,
    config_path: str = "",
    backup: bool = True,
) -> MigrationResult:
    """Migrate a config dict from any version to current.

    Args:
        config: The config dictionary to migrate
        config_path: Path to config file (for backup)
        backup: Whether to create a backup before migrating

    Returns: MigrationResult
    """
    version = detect_config_version(config)
    result = MigrationResult(from_version=version)

    if version >= CURRENT_CONFIG_VERSION:
        result.migrated = False
        result.changes.append("Config already at current version")
        return result

    # Backup
    if backup and config_path and os.path.isfile(config_path):
        backup_path = f"{config_path}.v{version}.bak.{int(time.time())}"
        try:
            shutil.copy2(config_path, backup_path)
            result.backup_path = backup_path
            result.changes.append(f"Backup created: {backup_path}")
        except Exception as exc:
            result.errors.append(f"Backup failed: {exc}")

    # Apply migrations in order (must mutate the passed dict in-place)
    if version == 0:
        new_cfg = _migrate_v0_to_v1(dict(config), result)
        config.clear()
        config.update(new_cfg)
        version = 1

    if version == 1:
        _migrate_v1_to_v2(config, result)
        version = 2

    config["config_version"] = CURRENT_CONFIG_VERSION
    result.migrated = True
    result.to_version = CURRENT_CONFIG_VERSION

    # Save if path provided
    if config_path:
        try:
            with open(config_path, "w") as f:
                json.dump(config, f, indent=2)
            result.changes.append(f"Config saved to {config_path}")
        except Exception as exc:
            result.errors.append(f"Save failed: {exc}")

    log.info("config_migrated", extra={
        "from_version": result.from_version,
        "to_version": result.to_version,
        "changes": len(result.changes),
    })

    return result


def _migrate_v0_to_v1(config: dict[str, Any], result: MigrationResult) -> dict[str, Any]:
    """Migrate v0 flat config to v1 nested config."""
    new_config: dict[str, Any] = {}

    for old_key, new_path in LEGACY_KEY_MAP.items():
        if old_key in config:
            value = config.pop(old_key)
            _set_nested(new_config, new_path, value)
            result.changes.append(f"Moved {old_key} → {new_path}")

    # Copy remaining keys that don't need migration
    for key, value in config.items():
        if key not in new_config and key != "config_version":
            new_config[key] = value

    result.changes.append("Migrated v0 flat config to v1 nested format")
    return new_config


def _migrate_v1_to_v2(config: dict[str, Any], result: MigrationResult) -> dict[str, Any]:
    """Migrate v1 to v2 (add defaults for new features)."""
    # Ensure new sections exist
    config.setdefault("hooks", {"enabled": True})
    config.setdefault("plugins", {"directories": []})
    config.setdefault("heartbeat", {"enabled": False})
    config.setdefault("tls", {"enabled": False, "auto_generate": True})

    # Normalize channel names
    channels = config.get("channels", {})
    if "whatsApp" in channels and "whatsapp" not in channels:
        channels["whatsapp"] = channels.pop("whatsApp")
        result.changes.append("Renamed channels.whatsApp → channels.whatsapp")

    result.changes.append("Added default sections for v2 features")
    return config


def _set_nested(config: dict[str, Any], path: str, value: Any) -> None:
    """Set a value at a nested dotted path."""
    parts = path.split(".")
    current = config
    for part in parts[:-1]:
        if part not in current or not isinstance(current[part], dict):
            current[part] = {}
        current = current[part]
    current[parts[-1]] = value
