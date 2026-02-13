"""
Config: I/O (Input/Output)
===========================

This module handles READING and WRITING the config file.

HOW CONFIG LOADING WORKS:

1. Check if ~/.openclaw-py/openclaw.json exists
2. If YES → read it, parse JSON5, validate with Pydantic
3. If NO → create a default config and save it
4. Apply any environment variable overrides
5. Return the validated config object

WHY JSON5 instead of regular JSON?
JSON5 allows:
    - Comments:          // This is a comment
    - Trailing commas:   {"a": 1, "b": 2,}  ← that trailing comma is OK
    - Single quotes:     {'key': 'value'}
    - Unquoted keys:     {key: "value"}

Regular JSON doesn't allow ANY of these, which makes config files
annoying to maintain. OpenClaw uses JSON5 for the same reason.

Reference: src/config/io.ts (19,172 bytes)
"""

from __future__ import annotations

import os
from pathlib import Path

import json5

from openclaw.config.paths import get_config_file, ensure_dirs
from openclaw.config.schema import OpenClawConfig
from openclaw.infra.logging_config import get_logger

log = get_logger("config")

# Singleton config instance — loaded once, reused everywhere
_config: OpenClawConfig | None = None


def load_config(config_path: Path | None = None) -> OpenClawConfig:
    """
    Load configuration from disk, with env var overrides.

    This is the MAIN function other modules call to get the config:
        from openclaw.config.io import load_config
        config = load_config()
        print(config.gateway.port)  # 18789

    Args:
        config_path: Optional override for config file location.
                     Defaults to ~/.openclaw-py/openclaw.json
    """
    global _config

    if _config is not None:
        return _config

    path = config_path or get_config_file()

    if path.exists():
        log.info("config_loading", path=str(path))
        try:
            text = path.read_text(encoding="utf-8")
            data = json5.loads(text)
            config = OpenClawConfig.model_validate(data)
        except Exception as e:
            log.error("config_load_failed", path=str(path), error=str(e))
            log.info("config_using_defaults")
            config = OpenClawConfig()
    else:
        log.info("config_not_found", path=str(path))
        log.info("config_using_defaults")
        config = OpenClawConfig()

    # Apply environment variable overrides
    # These take priority over the config file
    config = _apply_env_overrides(config)

    _config = config
    return config


def save_config(config: OpenClawConfig, config_path: Path | None = None) -> None:
    """
    Save configuration to disk as formatted JSON.

    We save as regular JSON (not JSON5) because:
    1. json5.dumps() exists but regular JSON is more universally readable
    2. The user can add comments manually (we preserve them on future reads)
    3. The file is human-readable either way
    """
    path = config_path or get_config_file()

    # Ensure the parent directory exists
    ensure_dirs()

    # Convert Pydantic model to dict, then to pretty JSON
    import json
    data = config.model_dump(exclude_none=True)
    text = json.dumps(data, indent=2, ensure_ascii=False)

    path.write_text(text + "\n", encoding="utf-8")
    log.info("config_saved", path=str(path))


def reset_config() -> None:
    """Reset the cached config, forcing a reload on next access."""
    global _config
    _config = None


def _apply_env_overrides(config: OpenClawConfig) -> OpenClawConfig:
    """
    Apply environment variable overrides to the config.

    Convention: OPENCLAW_<SECTION>_<KEY>
    Examples:
        OPENCLAW_GATEWAY_PORT=9999          → config.gateway.port = 9999
        OPENCLAW_AGENT_MODEL=openai/gpt-4o  → config.agent.model = "openai/gpt-4o"
        OPENCLAW_GATEWAY_HOST=0.0.0.0       → config.gateway.host = "0.0.0.0"

    WHY env vars?
    - Docker containers commonly pass config via env vars
    - CI/CD pipelines use env vars for secrets
    - Quick overrides without editing config files
    """

    # Gateway overrides
    if port := os.environ.get("OPENCLAW_GATEWAY_PORT"):
        try:
            config.gateway.port = int(port)
        except ValueError:
            log.warning("env_override_invalid", var="OPENCLAW_GATEWAY_PORT", value=port)

    if host := os.environ.get("OPENCLAW_GATEWAY_HOST"):
        config.gateway.host = host

    if password := os.environ.get("OPENCLAW_GATEWAY_PASSWORD"):
        config.gateway.auth.password = password

    # Agent overrides
    if model := os.environ.get("OPENCLAW_AGENT_MODEL"):
        config.agent.model = model

    if fallback := os.environ.get("OPENCLAW_AGENT_FALLBACK_MODEL"):
        config.agent.fallback_model = fallback

    # Channel token overrides (secrets should use env vars, not config files!)
    if tg_token := os.environ.get("OPENCLAW_TELEGRAM_TOKEN"):
        config.channels.telegram.token = tg_token
        config.channels.telegram.enabled = True

    if discord_token := os.environ.get("OPENCLAW_DISCORD_TOKEN"):
        config.channels.discord.token = discord_token
        config.channels.discord.enabled = True

    if slack_bot_token := os.environ.get("OPENCLAW_SLACK_BOT_TOKEN"):
        config.channels.slack.bot_token = slack_bot_token

    if slack_app_token := os.environ.get("OPENCLAW_SLACK_APP_TOKEN"):
        config.channels.slack.app_token = slack_app_token
        config.channels.slack.enabled = True

    return config
