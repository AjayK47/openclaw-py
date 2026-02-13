"""Command authorization gating + access groups.

Reference: Command authorization model.

Provides:
  - Access group definitions (admin, operator, user, guest)
  - Per-command permission requirements
  - User role resolution from channels
  - Authorization middleware for command dispatch
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any

log = logging.getLogger(__name__)


class AccessLevel(IntEnum):
    """Access levels, ordered from most to least privileged."""
    ADMIN = 100
    OPERATOR = 50
    USER = 20
    GUEST = 0


@dataclass
class AccessGroup:
    """An access group definition."""
    name: str
    level: AccessLevel
    description: str = ""
    member_ids: list[str] = field(default_factory=list)
    channel_roles: dict[str, AccessLevel] = field(default_factory=dict)


@dataclass
class CommandPermission:
    """Permission requirement for a command."""
    command: str
    min_level: AccessLevel = AccessLevel.USER
    allowed_groups: list[str] = field(default_factory=list)
    denied_groups: list[str] = field(default_factory=list)
    description: str = ""


@dataclass
class AuthorizationResult:
    """Result of an authorization check."""
    allowed: bool
    reason: str = ""
    user_level: AccessLevel = AccessLevel.GUEST
    required_level: AccessLevel = AccessLevel.USER


class AuthorizationGate:
    """Command authorization gate.

    Checks user permissions before allowing command execution.
    """

    def __init__(self) -> None:
        self._groups: dict[str, AccessGroup] = {}
        self._permissions: dict[str, CommandPermission] = {}
        self._user_levels: dict[str, AccessLevel] = {}

        # Default groups
        self._groups["admin"] = AccessGroup("admin", AccessLevel.ADMIN, "Full access")
        self._groups["operator"] = AccessGroup("operator", AccessLevel.OPERATOR, "Operations")
        self._groups["user"] = AccessGroup("user", AccessLevel.USER, "Standard user")
        self._groups["guest"] = AccessGroup("guest", AccessLevel.GUEST, "Read-only guest")

    def register_group(self, group: AccessGroup) -> None:
        """Register an access group."""
        self._groups[group.name] = group

    def set_command_permission(self, perm: CommandPermission) -> None:
        """Set permission requirement for a command."""
        self._permissions[perm.command] = perm

    def set_user_level(self, user_id: str, level: AccessLevel) -> None:
        """Set access level for a user."""
        self._user_levels[user_id] = level

    def add_user_to_group(self, user_id: str, group_name: str) -> None:
        """Add a user to an access group."""
        group = self._groups.get(group_name)
        if group and user_id not in group.member_ids:
            group.member_ids.append(user_id)

    def remove_user_from_group(self, user_id: str, group_name: str) -> None:
        """Remove a user from an access group."""
        group = self._groups.get(group_name)
        if group and user_id in group.member_ids:
            group.member_ids.remove(user_id)

    def resolve_user_level(self, user_id: str) -> AccessLevel:
        """Resolve the effective access level for a user.

        Checks direct level assignment first, then group memberships
        (highest group level wins).
        """
        # Direct assignment
        if user_id in self._user_levels:
            return self._user_levels[user_id]

        # Group membership — take highest
        max_level = AccessLevel.GUEST
        for group in self._groups.values():
            if user_id in group.member_ids:
                max_level = max(max_level, group.level)

        return max_level

    def check(self, user_id: str, command: str) -> AuthorizationResult:
        """Check if a user is authorized to run a command.

        Args:
            user_id: The user identifier
            command: The command name (e.g., "/config", "/restart")

        Returns: AuthorizationResult
        """
        user_level = self.resolve_user_level(user_id)
        perm = self._permissions.get(command)

        # No permission defined — default allow for USER+
        if perm is None:
            if user_level >= AccessLevel.USER:
                return AuthorizationResult(allowed=True, user_level=user_level)
            else:
                return AuthorizationResult(
                    allowed=False,
                    reason=f"Guest access denied for: {command}",
                    user_level=user_level,
                )

        # Check denied groups first
        for group_name in perm.denied_groups:
            group = self._groups.get(group_name)
            if group and user_id in group.member_ids:
                return AuthorizationResult(
                    allowed=False,
                    reason=f"User in denied group: {group_name}",
                    user_level=user_level,
                    required_level=perm.min_level,
                )

        # Check allowed groups (if specified, must be in one)
        if perm.allowed_groups:
            in_allowed = False
            for group_name in perm.allowed_groups:
                group = self._groups.get(group_name)
                if group and user_id in group.member_ids:
                    in_allowed = True
                    break
            if not in_allowed:
                return AuthorizationResult(
                    allowed=False,
                    reason=f"Not in required group(s): {', '.join(perm.allowed_groups)}",
                    user_level=user_level,
                    required_level=perm.min_level,
                )

        # Check level
        if user_level >= perm.min_level:
            return AuthorizationResult(
                allowed=True,
                user_level=user_level,
                required_level=perm.min_level,
            )

        return AuthorizationResult(
            allowed=False,
            reason=f"Insufficient level: {user_level.name} < {perm.min_level.name}",
            user_level=user_level,
            required_level=perm.min_level,
        )

    def list_groups(self) -> list[AccessGroup]:
        return list(self._groups.values())

    def list_permissions(self) -> list[CommandPermission]:
        return list(self._permissions.values())

    def summary(self) -> dict[str, Any]:
        return {
            "groups": len(self._groups),
            "permissions": len(self._permissions),
            "users": len(self._user_levels),
        }


# ── Singleton ──────────────────────────────────────────────
_auth_gate: AuthorizationGate | None = None


def get_authorization_gate() -> AuthorizationGate:
    global _auth_gate
    if _auth_gate is None:
        _auth_gate = AuthorizationGate()
    return _auth_gate


def reset_authorization_gate() -> None:
    global _auth_gate
    _auth_gate = None
