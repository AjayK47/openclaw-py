"""
Chat Commands: Slash-command parsing and dispatch
==================================================

Provides /status, /new, /reset, /compact, /think, /verbose,
/stop, /help, /model, /usage — intercepted before agent processing.

Reference:
    reference-repo/src/auto-reply/commands-registry.data.ts
    reference-repo/src/auto-reply/command-detection.ts
    reference-repo/src/auto-reply/reply/commands-core.ts
"""

from openclaw.commands.registry import (
    ChatCommand,
    CommandResult,
    COMMANDS,
    get_command,
    list_commands,
)
from openclaw.commands.parser import parse_command, ParsedCommand
from openclaw.commands.dispatch import dispatch_command

__all__ = [
    "ChatCommand",
    "CommandResult",
    "COMMANDS",
    "get_command",
    "list_commands",
    "parse_command",
    "ParsedCommand",
    "dispatch_command",
]
