"""
Node Command Policy: Platform-specific command allowlists
===========================================================

Each platform (iOS, Android, macOS, Linux, Windows) has a
default set of commands that nodes can execute. Dangerous
commands require explicit opt-in via config.

Reference:
    reference-repo/src/gateway/node-command-policy.ts
"""

from __future__ import annotations

from typing import Any

# ── Platform Default Commands ──────────────────────────────────

CANVAS_COMMANDS = [
    "canvas.present", "canvas.hide", "canvas.navigate", "canvas.eval",
    "canvas.snapshot", "canvas.a2ui.push", "canvas.a2ui.pushJSONL",
    "canvas.a2ui.reset",
]

IOS_COMMANDS = [
    *CANVAS_COMMANDS,
    "camera.list", "location.get",
    "device.info", "device.status",
    "contacts.search", "calendar.events",
    "reminders.list", "photos.latest",
    "motion.activity", "motion.pedometer",
    "system.notify",
]

ANDROID_COMMANDS = [
    *CANVAS_COMMANDS,
    "camera.list", "location.get",
    "device.info", "device.status",
    "contacts.search", "calendar.events",
    "reminders.list", "photos.latest",
    "motion.activity", "motion.pedometer",
    # Note: system.notify not included for Android
]

MACOS_COMMANDS = [
    *IOS_COMMANDS,
    "system.run", "system.which",
    "system.execApprovals.get", "system.execApprovals.set",
    "browser.proxy",
]

LINUX_COMMANDS = [
    "system.run", "system.which", "system.notify",
    "system.execApprovals.get", "system.execApprovals.set",
    "browser.proxy",
]

WINDOWS_COMMANDS = list(LINUX_COMMANDS)

UNKNOWN_COMMANDS = [
    *CANVAS_COMMANDS,
    "camera.list", "camera.snap",
    "location.get",
    "system.run", "system.which", "system.notify",
]

# ── Dangerous Commands (opt-in only) ──────────────────────────

DANGEROUS_COMMANDS = frozenset([
    "camera.snap", "camera.clip",
    "screen.record",
    "contacts.add",
    "calendar.add",
    "reminders.add",
    "sms.send",
])

# ── Platform Mapping ──────────────────────────────────────────

PLATFORM_DEFAULTS: dict[str, list[str]] = {
    "ios": IOS_COMMANDS,
    "ipados": IOS_COMMANDS,
    "android": ANDROID_COMMANDS,
    "darwin": MACOS_COMMANDS,
    "macos": MACOS_COMMANDS,
    "linux": LINUX_COMMANDS,
    "windows": WINDOWS_COMMANDS,
}


def detect_platform(platform: str, device_family: str = "") -> str:
    """Normalize a platform string to a known key.

    Reference: Platform detection in node-command-policy.ts
    """
    p = platform.lower().strip()
    if p.startswith("ios") or p.startswith("ipados"):
        return "ios"
    if p.startswith("android"):
        return "android"
    if p in ("darwin", "macos") or "mac" in p.lower():
        return "darwin"
    if p.startswith("linux"):
        return "linux"
    if p.startswith("win"):
        return "windows"
    # Try device family
    df = device_family.lower()
    if "iphone" in df or "ipad" in df:
        return "ios"
    if "mac" in df:
        return "darwin"
    return "unknown"


def get_platform_defaults(platform: str) -> list[str]:
    """Get the default command allowlist for a platform."""
    return list(PLATFORM_DEFAULTS.get(platform, UNKNOWN_COMMANDS))


def resolve_command_allowlist(
    *,
    platform: str = "",
    device_family: str = "",
    config_allow: list[str] | None = None,
    config_deny: list[str] | None = None,
) -> set[str]:
    """Resolve the effective command allowlist for a node.

    Reference: resolveNodeCommandAllowlist() in node-command-policy.ts

    Steps:
    1. Start with platform defaults
    2. Add config allow_commands
    3. Remove config deny_commands
    """
    detected = detect_platform(platform, device_family)
    allowed = set(get_platform_defaults(detected))

    if config_allow:
        allowed.update(config_allow)

    if config_deny:
        allowed -= set(config_deny)

    return allowed


def is_command_allowed(
    *,
    command: str,
    allowlist: set[str],
    node_commands: list[str],
) -> bool:
    """Check if a command is allowed for a node.

    Reference: isNodeCommandAllowed() in node-command-policy.ts

    Both conditions must be true:
    1. Command is in the resolved allowlist
    2. Node declared support for this command
    """
    return command in allowlist and command in node_commands


def is_mobile_platform(platform: str) -> bool:
    """Check if a platform is mobile (iOS or Android).

    Reference: isMobilePlatform() in server-mobile-nodes.ts
    """
    p = platform.lower().strip()
    return p.startswith("ios") or p.startswith("ipados") or p.startswith("android")
