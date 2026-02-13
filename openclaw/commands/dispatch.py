"""
Command Dispatch: Route parsed commands to their handlers
==========================================================

Each command is handled by a dedicated async function that:
  1. Receives the ParsedCommand + context (session info, agent ref)
  2. Performs the action (e.g., reset session, change model)
  3. Returns a CommandResult with the reply text

Reference:
    reference-repo/src/auto-reply/reply/commands-core.ts → handleCommands()
    reference-repo/src/auto-reply/reply/commands-status.ts → handleStatusCommand()
    reference-repo/src/auto-reply/reply/commands-compact.ts
    reference-repo/src/auto-reply/reply/commands-session.ts
"""

from __future__ import annotations

import time
from typing import Any

from openclaw.commands.registry import CommandResult, list_commands
from openclaw.commands.parser import ParsedCommand
from openclaw.infra import get_logger

log = get_logger("commands")


# Context passed to command handlers
class CommandContext:
    """Execution context for a chat command.

    Holds references to the agent runtime, session info, and config
    so handlers can inspect/modify state.
    """

    def __init__(
        self,
        *,
        session_key: str = "",
        channel: str = "",
        sender_id: str = "",
        sender_name: str = "",
        is_owner: bool = False,
        agent: Any = None,  # AgentRuntime (optional — avoids circular import)
        config: Any = None,  # OpenClawConfig
        event_bus: Any = None,  # AgentEventBus
    ):
        self.session_key = session_key
        self.channel = channel
        self.sender_id = sender_id
        self.sender_name = sender_name
        self.is_owner = is_owner
        self.agent = agent
        self.config = config
        self.event_bus = event_bus


async def dispatch_command(
    parsed: ParsedCommand,
    ctx: CommandContext,
) -> CommandResult:
    """Dispatch a parsed command to its handler.

    Reference: handleCommands() in commands-core.ts
    """
    key = parsed.command.key

    # Owner-only check
    if parsed.command.owner_only and not ctx.is_owner:
        return CommandResult(
            reply="This command is restricted to the bot owner.",
            is_error=True,
        )

    # Dispatch to handler
    handler = _HANDLERS.get(key)
    if handler is None:
        return CommandResult(
            reply=f"Command `/{key}` is not yet implemented.",
            is_error=True,
        )

    try:
        return await handler(parsed, ctx)
    except Exception as e:
        log.error("command_error", command=key, error=str(e))
        return CommandResult(
            reply=f"Error executing /{key}: {e}",
            is_error=True,
        )


# =============================================================================
# COMMAND HANDLERS
# =============================================================================

async def _handle_help(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Show available commands grouped by category.

    Reference: commands-registry.data.ts → help command
    """
    lines = ["**Available Commands**\n"]

    categories = [
        ("status", "Status"),
        ("session", "Session"),
        ("options", "Options"),
        ("management", "Management"),
    ]

    for cat_key, cat_label in categories:
        cmds = list_commands(category=cat_key)
        if not cmds:
            continue
        lines.append(f"**{cat_label}**")
        for cmd in cmds:
            aliases = ", ".join(cmd.aliases)
            lines.append(f"  {aliases} — {cmd.description}")
        lines.append("")

    return CommandResult(reply="\n".join(lines))


async def _handle_status(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Show current session, model, and config status.

    Reference: commands-status.ts → handleStatusCommand()
    """
    parts = ["**Status**\n"]

    # Session info
    parts.append(f"**Session:** `{ctx.session_key or 'none'}`")
    parts.append(f"**Channel:** {ctx.channel or 'unknown'}")
    parts.append(f"**Sender:** {ctx.sender_name or ctx.sender_id or 'anonymous'}")

    # Model info
    if ctx.agent:
        model = getattr(ctx.agent, '_model_id', 'unknown')
        parts.append(f"**Model:** `{model}`")

    # Config info
    if ctx.config:
        temp = getattr(getattr(ctx.config, 'agent', None), 'temperature', 'default')
        parts.append(f"**Temperature:** {temp}")

    parts.append(f"**Owner:** {'yes' if ctx.is_owner else 'no'}")
    parts.append(f"**Time:** {time.strftime('%Y-%m-%d %H:%M:%S')}")

    return CommandResult(reply="\n".join(parts))


async def _handle_whoami(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Show sender identity info."""
    parts = [
        f"**Sender ID:** `{ctx.sender_id or 'unknown'}`",
        f"**Name:** {ctx.sender_name or 'unknown'}",
        f"**Channel:** {ctx.channel or 'unknown'}",
        f"**Session:** `{ctx.session_key or 'none'}`",
        f"**Is Owner:** {'yes' if ctx.is_owner else 'no'}",
    ]
    return CommandResult(reply="\n".join(parts))


async def _handle_new(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Start a new session.

    Reference: commands-core.ts → /new handler (triggers session reset hook)
    """
    return CommandResult(
        reply="Session reset. Starting fresh conversation.",
        reset_session=True,
    )


async def _handle_reset(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Reset the current session (alias for /new)."""
    return CommandResult(
        reply="Session reset. Starting fresh conversation.",
        reset_session=True,
    )


async def _handle_compact(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Compact session context.

    Reference: commands-compact.ts → handleCompactCommand()
    """
    instructions = parsed.args.get("instructions", "")
    msg = "Session compaction requested."
    if instructions:
        msg += f" Instructions: {instructions}"
    return CommandResult(
        reply=msg,
        compact_session=True,
    )


async def _handle_stop(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Stop the current agent run.

    Reference: commands-session.ts → /stop handler
    """
    if ctx.event_bus and ctx.session_key:
        aborted = ctx.event_bus.abort_runs_for_session(ctx.session_key)
        if aborted:
            return CommandResult(
                reply=f"Stopped {len(aborted)} active run(s).",
            )
    return CommandResult(reply="No active runs to stop.")


async def _handle_think(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Set thinking level.

    Reference: commands-core.ts → /think handler
    """
    level = parsed.args.get("level", "")
    valid = ["off", "minimal", "low", "medium", "high"]
    if not level:
        return CommandResult(
            reply=f"Current thinking level: default\nAvailable: {', '.join(valid)}",
        )
    if level.lower() not in valid:
        return CommandResult(
            reply=f"Invalid level `{level}`. Choose from: {', '.join(valid)}",
            is_error=True,
        )
    # TODO: Actually persist thinking level to session config
    return CommandResult(reply=f"Thinking level set to **{level.lower()}**.")


async def _handle_verbose(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Toggle verbose mode."""
    mode = parsed.args.get("mode", "")
    if not mode:
        return CommandResult(reply="Usage: /verbose on|off")
    if mode.lower() not in ("on", "off"):
        return CommandResult(reply="Usage: /verbose on|off", is_error=True)
    # TODO: Actually persist verbose setting
    return CommandResult(reply=f"Verbose mode **{mode.lower()}**.")


async def _handle_model(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Show or switch model."""
    model_name = parsed.args.get("model_name", "")

    if not model_name:
        # Show current model
        current = "unknown"
        if ctx.agent:
            current = getattr(ctx.agent, '_model_id', 'unknown')
        return CommandResult(reply=f"Current model: `{current}`")

    # Switch model
    if ctx.agent and hasattr(ctx.agent, '_model_id'):
        old_model = ctx.agent._model_id
        ctx.agent._model_id = model_name
        return CommandResult(reply=f"Model switched: `{old_model}` → `{model_name}`")

    return CommandResult(reply=f"Model set to `{model_name}` (will apply on next run).")


async def _handle_usage(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Show token usage."""
    mode = parsed.args.get("mode", "tokens")

    if ctx.agent and hasattr(ctx.agent, 'session_manager'):
        return CommandResult(reply="Token usage tracking available after agent interactions.")

    return CommandResult(reply="No usage data available yet.")


async def _handle_config(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Show or set config value."""
    key = parsed.args.get("key", "")
    if not key:
        # Show summary
        parts = ["**Config Summary**"]
        if ctx.config:
            gw = getattr(ctx.config, 'gateway', None)
            ag = getattr(ctx.config, 'agent', None)
            if gw:
                parts.append(f"  Gateway port: {getattr(gw, 'port', '?')}")
            if ag:
                parts.append(f"  Model: {getattr(ag, 'model', '?')}")
                parts.append(f"  Temperature: {getattr(ag, 'temperature', '?')}")
        return CommandResult(reply="\n".join(parts))

    return CommandResult(reply=f"Config key `{key}` — get/set not fully implemented yet.")


async def _handle_allowlist(parsed: ParsedCommand, ctx: CommandContext) -> CommandResult:
    """Manage allowlists."""
    action = parsed.args.get("action", "list")
    if action == "list":
        return CommandResult(reply="Allowlist management available in security module.")
    return CommandResult(reply=f"Allowlist action `{action}` not yet implemented.")


# =============================================================================
# HANDLER REGISTRY
# =============================================================================

_HANDLERS: dict[str, Any] = {
    "help": _handle_help,
    "status": _handle_status,
    "whoami": _handle_whoami,
    "new": _handle_new,
    "reset": _handle_reset,
    "compact": _handle_compact,
    "stop": _handle_stop,
    "think": _handle_think,
    "verbose": _handle_verbose,
    "model": _handle_model,
    "usage": _handle_usage,
    "config": _handle_config,
    "allowlist": _handle_allowlist,
}
