"""
Chat Command Registry: Defines all available slash commands
============================================================

Each command has:
  - key: unique identifier
  - aliases: text triggers (e.g., ["/status", "/s"])
  - category: grouping for help display
  - description: human-readable help text
  - args: expected argument definitions
  - handler: async function that executes the command

Reference:
    reference-repo/src/auto-reply/commands-registry.data.ts
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class CommandArg:
    """A command argument definition."""
    name: str
    description: str = ""
    required: bool = False
    choices: list[str] = field(default_factory=list)
    capture_remaining: bool = False  # Captures all remaining text


@dataclass
class CommandResult:
    """Result from executing a chat command.

    Reference: CommandHandlerResult in commands-types.ts
    """
    reply: str = ""                # Text reply to send back
    should_continue: bool = False  # True = also pass to agent, False = command consumed
    is_error: bool = False
    reset_session: bool = False    # True = reset the session (for /new, /reset)
    compact_session: bool = False  # True = compact the session (for /compact)


@dataclass
class ChatCommand:
    """A registered chat command.

    Reference: defineChatCommand() in commands-registry.data.ts
    """
    key: str
    aliases: list[str]
    category: str  # "status", "session", "options", "management"
    description: str
    args: list[CommandArg] = field(default_factory=list)
    owner_only: bool = False  # Only bot owner can use
    hidden: bool = False      # Hidden from /help listing


# =============================================================================
# COMMAND DEFINITIONS
# =============================================================================
# Reference: commands-registry.data.ts — defineChatCommand() calls

COMMANDS: dict[str, ChatCommand] = {}


def _register(cmd: ChatCommand) -> ChatCommand:
    """Register a command in the global registry."""
    COMMANDS[cmd.key] = cmd
    return cmd


# --- Status commands ---

_register(ChatCommand(
    key="help",
    aliases=["/help", "/h"],
    category="status",
    description="Show available commands",
))

_register(ChatCommand(
    key="status",
    aliases=["/status", "/s"],
    category="status",
    description="Show current session, model, and config status",
))

_register(ChatCommand(
    key="whoami",
    aliases=["/whoami", "/id"],
    category="status",
    description="Show sender identity information",
))

# --- Session commands ---

_register(ChatCommand(
    key="new",
    aliases=["/new"],
    category="session",
    description="Start a new session (clears conversation history)",
))

_register(ChatCommand(
    key="reset",
    aliases=["/reset"],
    category="session",
    description="Reset the current session",
))

_register(ChatCommand(
    key="compact",
    aliases=["/compact"],
    category="session",
    description="Compact session context to free up token space",
    args=[CommandArg(
        name="instructions",
        description="Optional instructions for what to preserve",
        capture_remaining=True,
    )],
))

_register(ChatCommand(
    key="stop",
    aliases=["/stop"],
    category="session",
    description="Stop the current agent run",
))

# --- Options commands ---

_register(ChatCommand(
    key="think",
    aliases=["/think", "/thinking", "/t"],
    category="options",
    description="Set thinking level for the model",
    args=[CommandArg(
        name="level",
        description="Thinking level",
        choices=["off", "minimal", "low", "medium", "high"],
    )],
))

_register(ChatCommand(
    key="verbose",
    aliases=["/verbose", "/v"],
    category="options",
    description="Toggle verbose mode (shows tool calls, context info)",
    args=[CommandArg(
        name="mode",
        description="on or off",
        choices=["on", "off"],
    )],
))

_register(ChatCommand(
    key="model",
    aliases=["/model"],
    category="options",
    description="Show or switch the current model",
    args=[CommandArg(
        name="model_name",
        description="Model to switch to (e.g., anthropic/claude-sonnet-4-20250514)",
        capture_remaining=True,
    )],
))

_register(ChatCommand(
    key="usage",
    aliases=["/usage"],
    category="options",
    description="Show token usage for the current session",
    args=[CommandArg(
        name="mode",
        description="Display mode",
        choices=["off", "tokens", "full"],
    )],
))

# --- Management commands ---

_register(ChatCommand(
    key="config",
    aliases=["/config"],
    category="management",
    description="Show or set a config value",
    owner_only=True,
    args=[CommandArg(name="key", description="Config key"), CommandArg(name="value")],
))

_register(ChatCommand(
    key="allowlist",
    aliases=["/allowlist"],
    category="management",
    description="Manage channel allowlists",
    owner_only=True,
    args=[CommandArg(
        name="action",
        choices=["list", "add", "remove"],
    ), CommandArg(name="entry")],
))


# =============================================================================
# LOOKUP HELPERS
# =============================================================================

def get_command(alias: str) -> ChatCommand | None:
    """Look up a command by alias (e.g., '/status', '/s')."""
    alias_lower = alias.lower().strip()
    for cmd in COMMANDS.values():
        if alias_lower in [a.lower() for a in cmd.aliases]:
            return cmd
    return None


def list_commands(
    *,
    include_hidden: bool = False,
    category: str | None = None,
) -> list[ChatCommand]:
    """List all registered commands, optionally filtered."""
    cmds = list(COMMANDS.values())
    if not include_hidden:
        cmds = [c for c in cmds if not c.hidden]
    if category:
        cmds = [c for c in cmds if c.category == category]
    return cmds
