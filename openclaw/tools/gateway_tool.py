"""Gateway tool — Agent can read/modify its own config and restart the gateway.

Reference: gateway-tool.ts in reference repo.

Actions:
  - config.get:    Read the current config (snapshot with hash)
  - config.schema: Return JSON Schema for the config
  - config.apply:  Full config replacement + restart
  - config.patch:  Partial config update (merge-patch) + restart
  - restart:       Restart the gateway process

This is how the agent sets up channels (Telegram, WhatsApp, etc.) and
modifies its own configuration when the user asks.
"""

from __future__ import annotations

from typing import Any

import structlog

from .base import (
    ToolDefinition,
    ToolResult,
    json_result,
    error_result,
    read_string_param,
)

log = structlog.get_logger(__name__)

# =============================================================================
# SCHEMA
# =============================================================================

GATEWAY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "description": (
                "Action to perform: "
                "'config.get' (read current config), "
                "'config.schema' (get config JSON Schema), "
                "'config.apply' (full config replacement + restart), "
                "'config.patch' (partial config update via merge-patch + restart), "
                "'restart' (restart the gateway)"
            ),
            "enum": [
                "config.get",
                "config.schema",
                "config.apply",
                "config.patch",
                "restart",
            ],
        },
        "raw": {
            "type": "string",
            "description": (
                "For config.apply: full JSON5 config string. "
                "For config.patch: partial JSON5 merge-patch to apply on top of current config."
            ),
        },
        "baseHash": {
            "type": "string",
            "description": (
                "Optimistic concurrency hash from a previous config.get result. "
                "Required for config.apply and config.patch to prevent conflicts."
            ),
        },
        "reason": {
            "type": "string",
            "description": "Reason for the restart (used with 'restart' action).",
        },
        "note": {
            "type": "string",
            "description": "Optional note attached to config changes.",
        },
    },
    "required": ["action"],
}

GATEWAY_DESCRIPTION = (
    "Restart, apply config, or update the gateway. "
    "Use config.patch for safe partial config updates (merges with existing). "
    "Use config.apply only when replacing the entire config. "
    "Both trigger a restart after writing. "
    "Use config.get first to read the current config and get the baseHash needed for apply/patch."
)

# =============================================================================
# GATEWAY SERVER REFERENCE (set at startup)
# =============================================================================

_gateway_server_ref: Any = None


def set_gateway_server(server: Any) -> None:
    """Store a reference to the GatewayServer so the tool can call config methods."""
    global _gateway_server_ref
    _gateway_server_ref = server


def get_gateway_server() -> Any:
    """Get the GatewayServer reference (or None if not set)."""
    return _gateway_server_ref


# =============================================================================
# EXECUTE
# =============================================================================

async def gateway_execute(
    tool_call_id: str,
    args: dict[str, Any],
) -> ToolResult:
    """Execute the 'gateway' tool."""
    action = read_string_param(args, "action")
    if not action:
        return error_result("Missing required parameter: action")

    server = get_gateway_server()
    if server is None:
        return error_result(
            "Gateway server not available. The gateway tool requires a running gateway server."
        )

    try:
        if action == "config.get":
            return await _handle_config_get(server)

        if action == "config.schema":
            return _handle_config_schema(server)

        if action == "config.apply":
            return await _handle_config_apply(server, args)

        if action == "config.patch":
            return await _handle_config_patch(server, args)

        if action == "restart":
            return _handle_restart(server, args)

        return error_result(f"Unknown gateway action: {action}")

    except Exception as exc:
        log.exception("gateway_tool_error", exc_info=exc)
        return error_result(f"Gateway tool error: {exc}")


async def _handle_config_get(server: Any) -> ToolResult:
    """Read the current configuration."""
    try:
        path, config_dict, config_hash = server._read_config_snapshot()
        from openclaw.config import load_config as _load_config
        config = _load_config()
        import os
        result = {
            "ok": True,
            "path": path,
            "exists": os.path.exists(path),
            "config": config.model_dump(by_alias=True),
            "hash": config_hash,
        }
        return json_result(result)
    except Exception as exc:
        return error_result(f"config.get failed: {exc}")


def _handle_config_schema(server: Any) -> ToolResult:
    """Return the JSON Schema for the config."""
    try:
        result = server._handle_config_schema({})
        if result.get("ok"):
            return json_result(result.get("payload", {}))
        return error_result(f"config.schema failed: {result.get('error', 'unknown error')}")
    except Exception as exc:
        return error_result(f"config.schema failed: {exc}")


async def _handle_config_apply(server: Any, args: dict[str, Any]) -> ToolResult:
    """Full config replacement + restart."""
    raw = read_string_param(args, "raw")
    if not raw:
        return error_result("config.apply requires 'raw' parameter (full JSON5 config string)")

    base_hash = read_string_param(args, "baseHash") or ""
    note = read_string_param(args, "note") or ""

    params = {"raw": raw, "baseHash": base_hash, "note": note}
    try:
        result = await server._handle_config_apply(params)
        if result.get("ok"):
            payload = result.get("payload", {})
            return json_result({
                "ok": True,
                "message": "Config applied successfully. Gateway will restart.",
                "path": payload.get("path"),
                "restart": payload.get("restart", False),
            })
        error = result.get("error", {})
        msg = error.get("message", str(error)) if isinstance(error, dict) else str(error)
        return error_result(f"config.apply failed: {msg}")
    except Exception as exc:
        return error_result(f"config.apply failed: {exc}")


async def _handle_config_patch(server: Any, args: dict[str, Any]) -> ToolResult:
    """Partial config update via merge-patch + restart."""
    raw = read_string_param(args, "raw")
    if not raw:
        return error_result(
            "config.patch requires 'raw' parameter (JSON5 merge-patch object). "
            "Example: '{\"channels\": {\"telegram\": {\"token\": \"...\"}}}'"
        )

    base_hash = read_string_param(args, "baseHash") or ""
    note = read_string_param(args, "note") or ""

    params = {"raw": raw, "baseHash": base_hash, "note": note}
    try:
        result = await server._handle_config_patch(params)
        if result.get("ok"):
            payload = result.get("payload", {})
            return json_result({
                "ok": True,
                "message": "Config patched successfully. Gateway will restart.",
                "path": payload.get("path"),
                "restart": payload.get("restart", False),
            })
        error = result.get("error", {})
        msg = error.get("message", str(error)) if isinstance(error, dict) else str(error)
        return error_result(f"config.patch failed: {msg}")
    except Exception as exc:
        return error_result(f"config.patch failed: {exc}")


def _handle_restart(server: Any, args: dict[str, Any]) -> ToolResult:
    """Request a gateway restart."""
    reason = read_string_param(args, "reason") or "Agent-requested restart"
    # For now, we signal that a restart was requested. The actual restart
    # mechanism depends on the deployment (process manager, etc.)
    log.info("gateway_restart_requested", reason=reason)
    return json_result({
        "ok": True,
        "message": f"Gateway restart requested. Reason: {reason}",
        "note": "The gateway will restart shortly.",
    })


# =============================================================================
# FACTORY
# =============================================================================

def create_gateway_tool() -> ToolDefinition:
    """Create the gateway tool definition."""
    return ToolDefinition(
        name="gateway",
        description=GATEWAY_DESCRIPTION,
        parameters=GATEWAY_SCHEMA,
        execute=gateway_execute,
    )
