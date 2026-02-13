"""Tool policy engine — allow/deny lists, profiles, and group expansion.

Reference:
  - tool-policy.ts           → TOOL_GROUPS, TOOL_PROFILES, normalizeToolName, expandToolGroups
  - pi-tools.policy.ts       → filterToolsByPolicy, resolveEffectiveToolPolicy
"""

from __future__ import annotations

import re
import logging
from dataclasses import dataclass, field
from typing import Any, Literal

from .base import ToolDefinition

log = logging.getLogger(__name__)


# =============================================================================
# CONSTANTS — from reference tool-policy.ts
# =============================================================================

# Tool name aliases (bash → exec, apply-patch → apply_patch)
TOOL_NAME_ALIASES: dict[str, str] = {
    "bash": "exec",
    "apply-patch": "apply_patch",
}

# Tool groups — canonical lowercase names
TOOL_GROUPS: dict[str, list[str]] = {
    "group:memory": ["memory_search", "memory_get"],
    "group:web": ["web_search", "web_fetch"],
    "group:fs": ["read", "write", "edit", "apply_patch"],
    "group:runtime": ["exec", "process"],
    "group:sessions": [
        "sessions_list",
        "sessions_history",
        "sessions_send",
        "sessions_spawn",
        "session_status",
    ],
    "group:ui": ["browser", "canvas"],
    "group:automation": ["cron", "gateway"],
    "group:messaging": ["message"],
    "group:nodes": ["nodes"],
    "group:openclaw": [
        "browser", "canvas", "nodes", "cron", "message", "gateway",
        "agents_list", "sessions_list", "sessions_history",
        "sessions_send", "sessions_spawn", "session_status",
        "memory_search", "memory_get", "web_search", "web_fetch", "image",
    ],
}

OWNER_ONLY_TOOL_NAMES = frozenset(["whatsapp_login"])

# Tool profiles — pre-defined allow/deny lists
ToolProfileId = Literal["minimal", "coding", "messaging", "full"]


@dataclass
class ToolPolicy:
    """An allow/deny policy for tools.

    Reference: ToolProfilePolicy / ToolPolicyLike in tool-policy.ts.
    """
    allow: list[str] | None = None
    deny: list[str] | None = None


TOOL_PROFILES: dict[str, ToolPolicy] = {
    "minimal": ToolPolicy(allow=["session_status"]),
    "coding": ToolPolicy(allow=[
        "group:fs", "group:runtime", "group:sessions", "group:memory", "image",
    ]),
    "messaging": ToolPolicy(allow=[
        "group:messaging",
        "sessions_list", "sessions_history",
        "sessions_send", "session_status",
    ]),
    "full": ToolPolicy(),  # No restrictions
}

# Default tool deny list for subagents
DEFAULT_SUBAGENT_TOOL_DENY = [
    "sessions_list", "sessions_history", "sessions_send", "sessions_spawn",
    "gateway", "agents_list", "whatsapp_login",
    "session_status", "cron",
    "memory_search", "memory_get",
]


# =============================================================================
# TOOL NAME NORMALIZATION
# =============================================================================

def normalize_tool_name(name: str) -> str:
    """Normalize a tool name, applying known aliases.

    Reference: normalizeToolName() in tool-policy.ts
    """
    normalized = name.strip().lower()
    return TOOL_NAME_ALIASES.get(normalized, normalized)


def normalize_tool_list(names: list[str] | None) -> list[str]:
    """Normalize a list of tool names.

    Reference: normalizeToolList() in tool-policy.ts
    """
    if not names:
        return []
    return [n for n in (normalize_tool_name(name) for name in names) if n]


def is_owner_only_tool_name(name: str) -> bool:
    """Check if a tool is restricted to owner senders.

    Reference: isOwnerOnlyToolName() in tool-policy.ts
    """
    return normalize_tool_name(name) in OWNER_ONLY_TOOL_NAMES


# =============================================================================
# GROUP EXPANSION
# =============================================================================

def expand_tool_groups(names: list[str] | None) -> list[str]:
    """Expand group references in a tool name list to individual tool names.

    Reference: expandToolGroups() in tool-policy.ts
    """
    normalized = normalize_tool_list(names)
    expanded: list[str] = []
    for value in normalized:
        group = TOOL_GROUPS.get(value)
        if group:
            expanded.extend(group)
            continue
        expanded.append(value)
    # Deduplicate while preserving order
    seen: set[str] = set()
    result: list[str] = []
    for item in expanded:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


# =============================================================================
# POLICY RESOLUTION
# =============================================================================

def resolve_tool_profile_policy(profile: str | None) -> ToolPolicy | None:
    """Resolve a tool profile name to its policy.

    Reference: resolveToolProfilePolicy() in tool-policy.ts
    """
    if not profile:
        return None
    resolved = TOOL_PROFILES.get(profile)
    if not resolved:
        return None
    if resolved.allow is None and resolved.deny is None:
        return None
    return ToolPolicy(
        allow=list(resolved.allow) if resolved.allow else None,
        deny=list(resolved.deny) if resolved.deny else None,
    )


# =============================================================================
# PATTERN-BASED POLICY MATCHING
# =============================================================================

@dataclass
class CompiledPattern:
    """A compiled name pattern for policy matching.

    Reference: CompiledPattern in pi-tools.policy.ts
    """
    kind: Literal["all", "exact", "regex"]
    value: str | re.Pattern[str] | None = None


def compile_pattern(pattern: str) -> CompiledPattern:
    """Compile a single pattern string.

    Reference: compilePattern() in pi-tools.policy.ts
    """
    trimmed = pattern.strip()
    if trimmed == "*":
        return CompiledPattern(kind="all")
    if "*" in trimmed or "?" in trimmed:
        # Convert glob-like patterns to regex
        # Escape regex special chars except * and ?
        regex_str = ""
        for ch in trimmed:
            if ch == "*":
                regex_str += ".*"
            elif ch == "?":
                regex_str += "."
            elif ch in r"\^$.|+()[]{}":
                regex_str += "\\" + ch
            else:
                regex_str += ch
        return CompiledPattern(kind="regex", value=re.compile(f"^{regex_str}$", re.IGNORECASE))
    return CompiledPattern(kind="exact", value=trimmed.lower())


def compile_patterns(patterns: list[str] | None) -> list[CompiledPattern]:
    """Compile a list of patterns."""
    if not patterns:
        return []
    return [compile_pattern(p) for p in patterns if p.strip()]


def matches_any(name: str, patterns: list[CompiledPattern]) -> bool:
    """Check if a tool name matches any of the compiled patterns.

    Reference: matchesAny() in pi-tools.policy.ts
    """
    normalized = normalize_tool_name(name)
    for pattern in patterns:
        if pattern.kind == "all":
            return True
        if pattern.kind == "exact" and pattern.value == normalized:
            return True
        if pattern.kind == "regex" and isinstance(pattern.value, re.Pattern):
            if pattern.value.match(normalized):
                return True
    return False


# =============================================================================
# TOOL FILTERING
# =============================================================================

def is_tool_allowed(
    name: str,
    policy: ToolPolicy | None,
) -> bool:
    """Check if a tool is allowed by a policy.

    Reference: isToolAllowedByPolicyName() in pi-tools.policy.ts
    """
    if not policy:
        return True  # No policy = allow all
    normalized = normalize_tool_name(name)
    # Check deny first
    if policy.deny:
        deny_expanded = expand_tool_groups(policy.deny)
        if normalized in deny_expanded:
            return False
    # Check allow
    if policy.allow:
        allow_expanded = expand_tool_groups(policy.allow)
        return normalized in allow_expanded
    return True


def is_tool_allowed_by_policies(
    name: str,
    policies: list[ToolPolicy | None],
) -> bool:
    """Check if a tool is allowed by ALL of the given policies.

    Reference: isToolAllowedByPolicies() in pi-tools.policy.ts
    """
    for policy in policies:
        if not is_tool_allowed(name, policy):
            return False
    return True


def filter_tools_by_policy(
    tools: list[ToolDefinition],
    policy: ToolPolicy | None,
) -> list[ToolDefinition]:
    """Filter tools according to a policy.

    Reference: filterToolsByPolicy() in pi-tools.policy.ts
    """
    if not policy:
        return tools
    return [t for t in tools if is_tool_allowed(t.name, policy)]


def apply_owner_only_policy(
    tools: list[ToolDefinition],
    sender_is_owner: bool,
) -> list[ToolDefinition]:
    """Apply owner-only restrictions to tools.

    Reference: applyOwnerOnlyToolPolicy() in tool-policy.ts
    """
    if sender_is_owner:
        return tools
    return [t for t in tools if not is_owner_only_tool_name(t.name)]


# =============================================================================
# EFFECTIVE POLICY RESOLUTION
# =============================================================================

def resolve_effective_tool_policy(
    *,
    config_policy: ToolPolicy | None = None,
    profile: str | None = None,
    also_allow: list[str] | None = None,
) -> ToolPolicy | None:
    """Resolve the effective tool policy from config, profile, and alsoAllow.

    Reference: resolveEffectiveToolPolicy() in pi-tools.policy.ts (simplified)
    """
    # Start with profile policy
    base = resolve_tool_profile_policy(profile)

    # Override with explicit config policy
    if config_policy:
        base = config_policy

    # Merge alsoAllow
    if also_allow and base:
        existing = list(base.allow or [])
        for item in also_allow:
            normalized = normalize_tool_name(item)
            if normalized and normalized not in existing:
                existing.append(normalized)
        base = ToolPolicy(allow=existing, deny=base.deny)

    return base
