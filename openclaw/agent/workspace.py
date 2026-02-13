"""
Workspace Management: Agent workspace bootstrap & configuration files
======================================================================

Each agent has a workspace directory with personality and instruction files
that get loaded into the system prompt.

HOW IT WORKS (from studying reference-repo/src/agents/workspace.ts):
    - Default workspace: ~/.openclaw-py/workspace/
    - Bootstrap files: AGENTS.md, SOUL.md, TOOLS.md, IDENTITY.md, USER.md
    - These are all optional — they enrich the system prompt if present
    - ensureAgentWorkspace() creates the dir + template files on first run

Workspace structure:
    ~/.openclaw-py/workspace/
    ├── AGENTS.md        ← Instructions for the AI (like .cursorrules)
    ├── SOUL.md          ← AI personality/identity
    ├── TOOLS.md         ← Tool usage instructions
    ├── IDENTITY.md      ← Name, avatar, theme
    ├── USER.md          ← Info about the user
    ├── HEARTBEAT.md     ← Periodic awareness prompt
    ├── BOOTSTRAP.md     ← Startup instructions
    └── MEMORY.md        ← Long-term memory notes

Reference:
    reference-repo/src/agents/workspace.ts   → ensureAgentWorkspace()
    reference-repo/src/agents/agent-paths.ts → resolveOpenClawAgentDir()
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from openclaw.infra import get_logger

log = get_logger("agent/workspace")


# =============================================================================
# CONSTANTS — from reference-repo/src/agents/workspace.ts
# =============================================================================

DEFAULT_AGENTS_FILENAME = "AGENTS.md"
DEFAULT_SOUL_FILENAME = "SOUL.md"
DEFAULT_TOOLS_FILENAME = "TOOLS.md"
DEFAULT_IDENTITY_FILENAME = "IDENTITY.md"
DEFAULT_USER_FILENAME = "USER.md"
DEFAULT_HEARTBEAT_FILENAME = "HEARTBEAT.md"
DEFAULT_BOOTSTRAP_FILENAME = "BOOTSTRAP.md"
DEFAULT_MEMORY_FILENAME = "MEMORY.md"
DEFAULT_MEMORY_ALT_FILENAME = "memory.md"

# All bootstrap file names in load order
BOOTSTRAP_FILES = [
    DEFAULT_AGENTS_FILENAME,
    DEFAULT_SOUL_FILENAME,
    DEFAULT_TOOLS_FILENAME,
    DEFAULT_IDENTITY_FILENAME,
    DEFAULT_USER_FILENAME,
    DEFAULT_HEARTBEAT_FILENAME,
    DEFAULT_BOOTSTRAP_FILENAME,
    DEFAULT_MEMORY_FILENAME,
]


# =============================================================================
# DATA CLASSES
# =============================================================================

@dataclass
class WorkspaceBootstrapFile:
    """A bootstrap file loaded from the workspace.

    Reference: WorkspaceBootstrapFile type in workspace.ts
    """
    name: str
    path: str
    content: str | None = None
    missing: bool = True


@dataclass
class WorkspaceInfo:
    """Resolved workspace directory and its bootstrap files."""
    dir: str
    agents_path: str | None = None
    soul_path: str | None = None
    tools_path: str | None = None
    identity_path: str | None = None
    user_path: str | None = None
    heartbeat_path: str | None = None
    bootstrap_path: str | None = None
    memory_path: str | None = None


# =============================================================================
# DEFAULTS / TEMPLATES
# =============================================================================

DEFAULT_AGENTS_CONTENT = """# Agent Instructions

You are a helpful AI assistant. Follow these instructions when responding:

1. Be clear, concise, and helpful
2. Use proper markdown formatting
3. When asked to write code, write clean, well-documented code
4. When asked to use tools, explain what you're doing and why
5. Be honest about what you don't know
"""

DEFAULT_SOUL_CONTENT = """# Soul / Personality

I am OpenClaw, a helpful AI assistant. I am:

- **Friendly** — I greet users warmly and maintain a positive tone
- **Helpful** — I focus on solving the user's problem
- **Honest** — I admit when I don't know something
- **Thorough** — I provide complete answers with context
- **Safe** — I refuse harmful or unethical requests
"""


# =============================================================================
# WORKSPACE FUNCTIONS
# =============================================================================

def resolve_default_workspace_dir() -> str:
    """Get the default agent workspace directory.

    Reference: resolveDefaultAgentWorkspaceDir() in workspace.ts
    Defaults to ~/.openclaw-py/workspace/
    Can be overridden with OPENCLAW_WORKSPACE_DIR env var.
    """
    env_dir = os.environ.get("OPENCLAW_WORKSPACE_DIR", "").strip()
    if env_dir:
        return os.path.expanduser(env_dir)

    home = os.path.expanduser("~")
    return os.path.join(home, ".openclaw-py", "workspace")


def resolve_agent_dir() -> str:
    """Get the OpenClaw agent state directory.

    Reference: resolveOpenClawAgentDir() in agent-paths.ts
    Stores auth profiles, model registry, etc.
    """
    env_dir = os.environ.get("OPENCLAW_AGENT_DIR", "").strip()
    if env_dir:
        return os.path.expanduser(env_dir)

    home = os.path.expanduser("~")
    return os.path.join(home, ".openclaw-py")


def _strip_front_matter(content: str) -> str:
    """Strip YAML front matter from markdown content.

    Reference: stripFrontMatter() in workspace.ts
    """
    if not content.startswith("---"):
        return content

    # Find the closing ---
    end_idx = content.find("---", 3)
    if end_idx == -1:
        return content

    # Return content after the front matter
    return content[end_idx + 3:].lstrip("\n")


def _write_file_if_missing(file_path: str, content: str) -> bool:
    """Write a file only if it doesn't already exist.

    Reference: writeFileIfMissing() in workspace.ts
    """
    if os.path.exists(file_path):
        return False

    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(content)

    log.debug("workspace_file_created", path=file_path)
    return True


def ensure_workspace(
    workspace_dir: str | None = None,
    ensure_bootstrap_files: bool = True,
) -> WorkspaceInfo:
    """Ensure the agent workspace exists and optionally create template files.

    Reference: ensureAgentWorkspace() in workspace.ts

    Creates the workspace directory and default files (AGENTS.md, SOUL.md)
    if they don't exist. Returns info about all workspace file paths.
    """
    dir_path = workspace_dir or resolve_default_workspace_dir()
    os.makedirs(dir_path, exist_ok=True)

    info = WorkspaceInfo(dir=dir_path)

    # Define file paths
    agents_path = os.path.join(dir_path, DEFAULT_AGENTS_FILENAME)
    soul_path = os.path.join(dir_path, DEFAULT_SOUL_FILENAME)
    tools_path = os.path.join(dir_path, DEFAULT_TOOLS_FILENAME)
    identity_path = os.path.join(dir_path, DEFAULT_IDENTITY_FILENAME)
    user_path = os.path.join(dir_path, DEFAULT_USER_FILENAME)
    heartbeat_path = os.path.join(dir_path, DEFAULT_HEARTBEAT_FILENAME)
    bootstrap_path = os.path.join(dir_path, DEFAULT_BOOTSTRAP_FILENAME)
    memory_path = os.path.join(dir_path, DEFAULT_MEMORY_FILENAME)

    # Set path info for files that exist
    if os.path.isfile(agents_path):
        info.agents_path = agents_path
    if os.path.isfile(soul_path):
        info.soul_path = soul_path
    if os.path.isfile(tools_path):
        info.tools_path = tools_path
    if os.path.isfile(identity_path):
        info.identity_path = identity_path
    if os.path.isfile(user_path):
        info.user_path = user_path
    if os.path.isfile(heartbeat_path):
        info.heartbeat_path = heartbeat_path
    if os.path.isfile(bootstrap_path):
        info.bootstrap_path = bootstrap_path
    if os.path.isfile(memory_path):
        info.memory_path = memory_path

    # Create default templates if requested
    if ensure_bootstrap_files:
        if _write_file_if_missing(agents_path, DEFAULT_AGENTS_CONTENT):
            info.agents_path = agents_path
        if _write_file_if_missing(soul_path, DEFAULT_SOUL_CONTENT):
            info.soul_path = soul_path

    log.info("workspace_ensured", dir=dir_path)
    return info


def load_bootstrap_files(workspace_dir: str | None = None) -> list[WorkspaceBootstrapFile]:
    """Load all bootstrap files from the workspace.

    Reference: loadWorkspaceBootstrapFiles() in workspace.ts

    Returns list of WorkspaceBootstrapFile, with content loaded for
    files that exist and None content for missing files.
    """
    dir_path = workspace_dir or resolve_default_workspace_dir()
    result: list[WorkspaceBootstrapFile] = []

    for filename in BOOTSTRAP_FILES:
        file_path = os.path.join(dir_path, filename)
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                raw_content = f.read()
            content = _strip_front_matter(raw_content).strip()
            if content:
                result.append(WorkspaceBootstrapFile(
                    name=filename,
                    path=file_path,
                    content=content,
                    missing=False,
                ))
            else:
                result.append(WorkspaceBootstrapFile(
                    name=filename,
                    path=file_path,
                    missing=True,
                ))
        except FileNotFoundError:
            result.append(WorkspaceBootstrapFile(
                name=filename,
                path=file_path,
                missing=True,
            ))

    # Also check for memory.md (lowercase alternative)
    alt_memory_path = os.path.join(dir_path, DEFAULT_MEMORY_ALT_FILENAME)
    if os.path.isfile(alt_memory_path):
        # Only load if MEMORY.md wasn't found
        memory_loaded = any(
            f.name == DEFAULT_MEMORY_FILENAME and not f.missing
            for f in result
        )
        if not memory_loaded:
            try:
                with open(alt_memory_path, "r", encoding="utf-8") as f:
                    content = _strip_front_matter(f.read()).strip()
                if content:
                    # Replace the MEMORY.md entry
                    for i, f in enumerate(result):
                        if f.name == DEFAULT_MEMORY_FILENAME:
                            result[i] = WorkspaceBootstrapFile(
                                name=DEFAULT_MEMORY_ALT_FILENAME,
                                path=alt_memory_path,
                                content=content,
                                missing=False,
                            )
                            break
            except FileNotFoundError:
                pass

    loaded_count = sum(1 for f in result if not f.missing)
    log.debug("bootstrap_files_loaded", total=len(result), loaded=loaded_count)
    return result
