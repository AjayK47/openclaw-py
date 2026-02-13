"""
Sandbox: Docker-based isolated execution environments
=======================================================

Provides:
  - Container lifecycle management (create, start, stop, remove)
  - Workspace mounting modes (none/ro/rw)
  - Tool allow/deny policy engine
  - Per-session/per-agent/shared container scoping
  - Auto-pruning of idle containers

Reference:
    reference-repo/src/agents/sandbox/ (17 files)
    reference-repo/src/agents/sandbox/docker.ts
    reference-repo/src/agents/sandbox/context.ts
"""

from openclaw.sandbox.types import SandboxConfig, SandboxContext, SandboxToolPolicy
from openclaw.sandbox.docker import DockerSandbox
from openclaw.sandbox.tool_policy import is_tool_allowed, resolve_tool_policy

__all__ = [
    "SandboxConfig",
    "SandboxContext",
    "SandboxToolPolicy",
    "DockerSandbox",
    "is_tool_allowed",
    "resolve_tool_policy",
]
