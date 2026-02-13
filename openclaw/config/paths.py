"""
Config: Path Resolution
========================

Every application needs to know WHERE to store its data. In OpenClaw:
- Config files live at:     ~/.openclaw/openclaw.json
- Sessions are saved at:    ~/.openclaw/sessions/
- Credentials are at:       ~/.openclaw/credentials/
- Logs go to:               ~/.openclaw/logs/

For our Python version, we use `~/.openclaw-py/` to avoid conflicts
with the original TypeScript version.

WHY a separate module for paths?
Because paths are used EVERYWHERE:
- The config system reads from config_dir
- The session manager writes to sessions_dir
- The CLI reads/writes credentials
- The agent stores workspace files

Centralizing path logic means:
1. One place to change if we want different locations
2. Environment variable overrides (OPENCLAW_CONFIG_DIR) work everywhere
3. We can ensure directories exist when needed

This mirrors OpenClaw's TypeScript implementation:
    reference-repo/src/config/paths.ts (8,600 bytes)
"""

from __future__ import annotations

import os
from pathlib import Path

# =============================================================================
# THE KEY CONCEPT: "Config Directory"
# =============================================================================
# Everything lives under one root directory. By default it's ~/.openclaw-py/
# but can be overridden with OPENCLAW_CONFIG_DIR environment variable.
#
# This is a common pattern in Unix tools:
#   - Git uses ~/.gitconfig and ~/.git/
#   - Docker uses ~/.docker/
#   - npm uses ~/.npm/
#   - OpenClaw uses ~/.openclaw/


def get_config_dir() -> Path:
    """
    Get the root config directory.

    Priority:
    1. OPENCLAW_CONFIG_DIR env var (if set)
    2. ~/.openclaw-py/ (default)

    Returns a Path object (not a string). Path objects are better because:
        path / "sessions" / "abc.jsonl"  →  ~/.openclaw-py/sessions/abc.jsonl
    They handle OS-specific separators automatically (/ on Mac/Linux, \\ on Windows).
    """
    env_dir = os.environ.get("OPENCLAW_CONFIG_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return Path.home() / ".openclaw-py"


def get_config_file() -> Path:
    """Path to the main config file: ~/.openclaw-py/openclaw.json"""
    return get_config_dir() / "openclaw.json"


def get_sessions_dir() -> Path:
    """
    Path to session storage: ~/.openclaw-py/sessions/

    Each conversation session is stored as a JSONL file here.
    JSONL = one JSON object per line. Example:
        {"role": "user", "content": "Hello!"}
        {"role": "assistant", "content": "Hi there!"}

    Why JSONL instead of a database?
    1. Human-readable (you can open it in any text editor)
    2. Append-only (fast writes, no locks needed)
    3. Easy backup (just copy the file)
    4. This is exactly what OpenClaw does too
    """
    return get_config_dir() / "sessions"


def get_credentials_dir() -> Path:
    """
    Path to credentials: ~/.openclaw-py/credentials/

    API keys, OAuth tokens, etc. are stored here.
    This directory should have restricted permissions (chmod 700).
    """
    return get_config_dir() / "credentials"


def get_logs_dir() -> Path:
    """Path to log files: ~/.openclaw-py/logs/"""
    return get_config_dir() / "logs"


def get_workspace_dir() -> Path:
    """
    Path to the default workspace: ~/.openclaw-py/workspace/

    The workspace contains agent identity files:
    - AGENTS.md    → Agent definitions
    - IDENTITY.md  → Assistant persona/name
    - SOUL.md      → Behavior guidelines
    - TOOLS.md     → Available tool instructions
    """
    return get_config_dir() / "workspace"


def get_skills_dir() -> Path:
    """Path to installed skills: ~/.openclaw-py/skills/"""
    return get_config_dir() / "skills"


def get_memory_dir() -> Path:
    """Path to memory database: ~/.openclaw-py/memory/"""
    return get_config_dir() / "memory"


def get_state_dir() -> Path:
    """
    Path to runtime state: ~/.openclaw-py/state/

    Stores ephemeral runtime state like:
    - Channel connection state
    - Node registry
    - Cron job state
    """
    return get_config_dir() / "state"


def ensure_dirs() -> None:
    """
    Create all required directories if they don't exist.

    Called once at startup. The `exist_ok=True` flag means:
    - If the directory exists → do nothing (no error)
    - If it doesn't exist → create it (and all parent directories)

    `parents=True` creates nested directories:
        ~/.openclaw-py/sessions/  creates both .openclaw-py AND sessions
    """
    dirs = [
        get_config_dir(),
        get_sessions_dir(),
        get_credentials_dir(),
        get_logs_dir(),
        get_workspace_dir(),
        get_skills_dir(),
        get_memory_dir(),
        get_state_dir(),
    ]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)

    # Restrict credentials directory permissions (only owner can read/write)
    creds = get_credentials_dir()
    try:
        creds.chmod(0o700)
    except OSError:
        pass  # Might fail on some filesystems, not critical
