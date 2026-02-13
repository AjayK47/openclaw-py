"""
Sandbox Types: Configuration and runtime context
===================================================

Reference:
    reference-repo/src/agents/sandbox/types.ts
    reference-repo/src/agents/sandbox/types.docker.ts
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class SandboxDockerConfig:
    """Docker container configuration.

    Reference: SandboxDockerConfig in types.docker.ts
    """
    image: str = "openclaw-sandbox:bookworm-slim"
    container_prefix: str = "openclaw-sbx-"
    workdir: str = "/workspace"
    read_only_root: bool = True
    tmpfs: list[str] = field(default_factory=lambda: ["/tmp", "/var/tmp", "/run"])
    network: str = "none"  # No network by default (maximum isolation)
    cap_drop: list[str] = field(default_factory=lambda: ["ALL"])
    env: dict[str, str] = field(default_factory=dict)
    setup_command: str = ""
    pids_limit: int | None = None
    memory: str = ""       # e.g., "512m"
    cpus: float | None = None


@dataclass
class SandboxToolPolicy:
    """Tool allow/deny policy for sandboxed sessions.

    Reference: SandboxToolPolicy in types.ts
    """
    allow: list[str] = field(default_factory=list)  # Whitelist (glob patterns)
    deny: list[str] = field(default_factory=list)    # Blacklist (glob patterns)


@dataclass
class SandboxPruneConfig:
    """Auto-cleanup configuration.

    Reference: SandboxPruneConfig in types.ts
    """
    idle_hours: int = 24
    max_age_days: int = 7
    interval_minutes: int = 5


@dataclass
class SandboxConfig:
    """Master sandbox configuration.

    Reference: SandboxConfig in types.ts
    """
    mode: Literal["off", "non-main", "all"] = "off"
    scope: Literal["session", "agent", "shared"] = "agent"
    workspace_access: Literal["none", "ro", "rw"] = "ro"
    workspace_root: str = ""  # Root dir for sandbox workspaces
    docker: SandboxDockerConfig = field(default_factory=SandboxDockerConfig)
    tools: SandboxToolPolicy = field(default_factory=SandboxToolPolicy)
    prune: SandboxPruneConfig = field(default_factory=SandboxPruneConfig)


@dataclass
class SandboxContext:
    """Runtime context for an active sandbox session.

    Reference: SandboxContext in types.ts
    """
    enabled: bool = False
    session_key: str = ""
    workspace_dir: str = ""           # Host path
    agent_workspace_dir: str = ""     # Agent's original workspace
    workspace_access: str = "none"
    container_name: str = ""
    container_workdir: str = "/workspace"
    docker: SandboxDockerConfig = field(default_factory=SandboxDockerConfig)
    tools: SandboxToolPolicy = field(default_factory=SandboxToolPolicy)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "sessionKey": self.session_key,
            "containerName": self.container_name,
            "workspaceAccess": self.workspace_access,
            "workspaceDir": self.workspace_dir,
        }
