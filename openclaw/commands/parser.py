"""
Command Parser: Detect and parse slash commands from message text
=================================================================

Detects if a message starts with a known slash command (e.g., "/status",
"/think high", "/compact keep the code context") and extracts the command
key and arguments.

Reference:
    reference-repo/src/auto-reply/command-detection.ts → hasControlCommand()
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from openclaw.commands.registry import get_command, ChatCommand


@dataclass
class ParsedCommand:
    """Result of parsing a slash command from message text.

    Reference: CommandContext in commands-types.ts (simplified)
    """
    command: ChatCommand
    raw_text: str          # Original full text
    args_text: str = ""    # Everything after the command trigger
    args: dict[str, str] = field(default_factory=dict)  # Parsed named args
    matched_alias: str = ""  # Which alias matched (e.g., "/s" or "/status")


def is_command(text: str) -> bool:
    """Check if text starts with a known slash command.

    Quick check used to decide whether to route to command parser
    vs. the agent.

    Reference: hasControlCommand() in command-detection.ts
    """
    text = text.strip()
    if not text.startswith("/"):
        return False

    # Extract the first word (the potential command)
    first_word = text.split()[0] if text.split() else ""
    return get_command(first_word) is not None


def parse_command(text: str) -> ParsedCommand | None:
    """Parse a slash command from message text.

    Returns None if the text is not a recognized command.

    Examples:
        "/status"        → ParsedCommand(command="status", args_text="")
        "/think high"    → ParsedCommand(command="think", args_text="high", args={"level": "high"})
        "/compact keep code" → ParsedCommand(command="compact", args_text="keep code")
        "hello world"    → None
        "/unknown"       → None
    """
    text = text.strip()
    if not text.startswith("/"):
        return None

    # Split into command and rest
    parts = text.split(maxsplit=1)
    trigger = parts[0]  # e.g., "/status"
    args_text = parts[1] if len(parts) > 1 else ""

    cmd = get_command(trigger)
    if cmd is None:
        return None

    # Parse args based on command definition
    parsed_args = _parse_args(cmd, args_text)

    return ParsedCommand(
        command=cmd,
        raw_text=text,
        args_text=args_text.strip(),
        args=parsed_args,
        matched_alias=trigger,
    )


def _parse_args(cmd: ChatCommand, args_text: str) -> dict[str, str]:
    """Parse arguments according to command's arg definitions."""
    args: dict[str, str] = {}
    remaining = args_text.strip()

    if not remaining or not cmd.args:
        return args

    for i, arg_def in enumerate(cmd.args):
        if not remaining:
            break

        if arg_def.capture_remaining:
            # This arg captures everything remaining
            args[arg_def.name] = remaining
            break
        else:
            # Take the next whitespace-delimited token
            parts = remaining.split(maxsplit=1)
            value = parts[0]
            remaining = parts[1] if len(parts) > 1 else ""

            # Validate choices if defined
            if arg_def.choices:
                value_lower = value.lower()
                matched = [c for c in arg_def.choices if c.lower() == value_lower]
                if matched:
                    value = matched[0]  # Use canonical casing
                # If no match, still set — handler can validate

            args[arg_def.name] = value

    return args
