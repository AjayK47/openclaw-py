"""
Sandbox Tool Policy: Allow/deny filtering for sandboxed tools
================================================================

Supports glob patterns for flexible tool filtering:
  - "exec" → exact match
  - "web_*" → prefix match
  - "*" → match everything

Reference:
    reference-repo/src/agents/sandbox/tool-policy.ts
    reference-repo/src/agents/sandbox/constants.ts
"""

from __future__ import annotations

import fnmatch
from typing import Any

from openclaw.sandbox.types import SandboxToolPolicy

# Default tool policies from reference
# Reference: constants.ts

DEFAULT_ALLOW = [
    "exec", "process", "read", "write", "edit", "apply_patch",
    "image", "sessions_list", "sessions_history",
    "sessions_send", "sessions_spawn", "session_status",
]

DEFAULT_DENY = [
    "browser", "canvas", "nodes", "cron", "gateway",
]


def is_tool_allowed(policy: SandboxToolPolicy, tool_name: str) -> bool:
    """Check if a tool is allowed by the sandbox policy.

    Reference: isToolAllowed() in tool-policy.ts

    Priority:
    1. Check deny list first — if matched, tool is blocked
    2. Check allow list — if non-empty, tool must match to be permitted
    3. If no allow list, tool is allowed by default
    """
    name = tool_name.lower().strip()

    # Check deny list
    if policy.deny:
        for pattern in policy.deny:
            if _matches(name, pattern.lower()):
                return False

    # Check allow list
    if policy.allow:
        for pattern in policy.allow:
            if _matches(name, pattern.lower()):
                return True
        return False  # Not in allow list → blocked

    return True  # No allow list → allowed by default


def _matches(name: str, pattern: str) -> bool:
    """Match a tool name against a glob pattern."""
    return fnmatch.fnmatch(name, pattern)


def resolve_tool_policy(
    *,
    agent_policy: SandboxToolPolicy | None = None,
    global_policy: SandboxToolPolicy | None = None,
) -> SandboxToolPolicy:
    """Resolve the effective tool policy from multiple layers.

    Reference: resolveSandboxToolPolicyForAgent() in tool-policy.ts

    Priority: agent > global > defaults
    """
    # Start with defaults
    allow = list(DEFAULT_ALLOW)
    deny = list(DEFAULT_DENY)

    # Override with global
    if global_policy:
        if global_policy.allow:
            allow = list(global_policy.allow)
        if global_policy.deny:
            deny = list(global_policy.deny)

    # Override with agent-specific
    if agent_policy:
        if agent_policy.allow:
            allow = list(agent_policy.allow)
        if agent_policy.deny:
            deny = list(agent_policy.deny)

    # Always ensure "image" is allowed (unless explicitly denied)
    if "image" not in allow and "image" not in deny:
        allow.append("image")

    return SandboxToolPolicy(allow=allow, deny=deny)


def filter_tools(
    tool_names: list[str],
    policy: SandboxToolPolicy,
) -> list[str]:
    """Filter a list of tool names by the sandbox policy."""
    return [name for name in tool_names if is_tool_allowed(policy, name)]
