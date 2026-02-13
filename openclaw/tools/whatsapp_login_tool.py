"""WhatsApp Login tool — Agent can start the bridge, generate QR codes, and check status.

Reference: whatsapp-login.ts in reference repo.

Actions:
  - start:  Start the bridge (auto-install deps if needed), return QR code image
  - wait:   Wait for the user to scan the QR and WhatsApp to connect
  - status: Check current bridge and WhatsApp connection status
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .base import (
    ToolDefinition,
    ToolResult,
    text_result,
    json_result,
    error_result,
    read_string_param,
    read_number_param,
)

log = logging.getLogger(__name__)

# =============================================================================
# SCHEMA
# =============================================================================

WHATSAPP_LOGIN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "description": (
                "Action: "
                "'start' (start bridge + get QR code for scanning), "
                "'wait' (wait for QR scan to complete), "
                "'status' (check bridge and WhatsApp connection status)"
            ),
            "enum": ["start", "wait", "status"],
        },
        "timeoutMs": {
            "type": "number",
            "description": "Timeout in milliseconds for 'wait' action (default: 60000).",
        },
    },
    "required": ["action"],
}

WHATSAPP_LOGIN_DESCRIPTION = (
    "Generate a WhatsApp QR code for linking, or wait for the scan to complete. "
    "Use action='start' to start the bridge and get a QR code. "
    "Use action='wait' to wait for the user to scan the QR. "
    "Use action='status' to check current connection state."
)

DEFAULT_WAIT_TIMEOUT_MS = 60_000


# =============================================================================
# EXECUTE
# =============================================================================

async def whatsapp_login_execute(
    tool_call_id: str,
    args: dict[str, Any],
) -> ToolResult:
    """Execute the 'whatsapp_login' tool."""
    action = read_string_param(args, "action")
    if not action:
        return error_result("Missing required parameter: action")

    try:
        from openclaw.channels.whatsapp.bridge_manager import get_bridge_manager
        manager = get_bridge_manager()
    except Exception as exc:
        return error_result(f"Failed to initialize bridge manager: {exc}")

    try:
        if action == "start":
            return await _handle_start(manager)
        if action == "wait":
            timeout_ms = read_number_param(args, "timeoutMs") or DEFAULT_WAIT_TIMEOUT_MS
            return await _handle_wait(manager, int(timeout_ms))
        if action == "status":
            return await _handle_status(manager)
        return error_result(f"Unknown action: {action}")
    except Exception as exc:
        log.exception("whatsapp_login_error", exc_info=exc)
        return error_result(f"whatsapp_login error: {exc}")


async def _handle_start(manager: Any) -> ToolResult:
    """Start the bridge and return a QR code for scanning."""
    messages: list[str] = []

    # 1. Check if bridge is already reachable
    status = await manager.get_status()
    bridge_reachable = status.get("status") != "unreachable"

    if not bridge_reachable:
        # Need to start the bridge
        if manager.bridge_dir is None:
            return error_result(
                "WhatsApp bridge sidecar not found. "
                "Expected at sidecar/whatsapp-bridge/ in the project directory. "
                "Make sure the bridge code exists with package.json and index.js."
            )

        # Ensure npm dependencies
        deps_msg = await manager.ensure_deps()
        messages.append(deps_msg)

        # Start the bridge
        start_msg = await manager.start()
        messages.append(start_msg)

        # Wait for it to become ready
        ready = await manager.wait_for_ready(timeout_s=15)
        if not ready:
            return error_result(
                "Bridge started but not responding. "
                "Check if port 3001 is available. "
                f"Setup log: {'; '.join(messages)}"
            )

        # Re-check status
        status = await manager.get_status()

    wa_status = status.get("status", "unknown")

    # 2. If already connected, no QR needed
    if wa_status == "connected":
        return json_result({
            "connected": True,
            "message": "WhatsApp is already connected!",
            "selfJid": status.get("selfJid", ""),
        })

    # 3. Get QR code — retry a few times since it takes a moment to generate
    qr_data_url = None
    for _ in range(5):
        qr_data_url = await manager.get_qr_data_url()
        if qr_data_url:
            break
        await asyncio.sleep(1.5)

    if qr_data_url:
        text = (
            "SUCCESS: WhatsApp bridge started. QR code generated.\n\n"
            "IMPORTANT: You MUST include the following image in your response exactly as-is "
            "(do not describe it, just paste this entire line including the image markdown):\n\n"
            f"![whatsapp-qr]({qr_data_url})\n\n"
            "Tell the user to: 1) Open WhatsApp, 2) Go to Linked Devices, 3) Tap Link a Device, 4) Scan the QR code above."
        )
        return text_result(text)

    # 4. QR not available yet — might be generating
    qr_string = await manager.get_qr_string()
    if qr_string:
        return text_result(
            "WhatsApp bridge is running. A QR code is available but could not be "
            "rendered as an image (install `qrcode` and `Pillow` Python packages). "
            "Check the bridge terminal output for the QR code to scan."
        )

    return text_result(
        "WhatsApp bridge is running but no QR code is available yet. "
        f"Bridge status: {wa_status}. "
        "The QR code may take a few seconds to generate. Try again shortly."
    )


async def _handle_wait(manager: Any, timeout_ms: int) -> ToolResult:
    """Wait for WhatsApp to connect after QR scan."""
    timeout_s = timeout_ms / 1000.0
    poll_interval = 2.0
    elapsed = 0.0

    while elapsed < timeout_s:
        status = await manager.get_status()
        wa_status = status.get("status", "unknown")

        if wa_status == "connected":
            return json_result({
                "connected": True,
                "message": "WhatsApp connected successfully!",
                "selfJid": status.get("selfJid", ""),
                "selfE164": status.get("selfE164", ""),
            })

        if wa_status == "unreachable":
            return error_result("Bridge is not running. Use action='start' first.")

        await asyncio.sleep(poll_interval)
        elapsed += poll_interval

    return json_result({
        "connected": False,
        "message": f"Timed out after {timeout_s:.0f}s waiting for QR scan. Try again.",
        "lastStatus": (await manager.get_status()).get("status", "unknown"),
    })


async def _handle_status(manager: Any) -> ToolResult:
    """Return current bridge and connection status."""
    status = await manager.get_status()
    is_running = manager.is_running()

    return json_result({
        "bridgeRunning": is_running,
        "bridgeUrl": manager.bridge_url,
        "bridgeDir": str(manager.bridge_dir) if manager.bridge_dir else None,
        "whatsappStatus": status.get("status", "unknown"),
        "selfJid": status.get("selfJid"),
        "selfE164": status.get("selfE164"),
        "hasQr": status.get("hasQr", False),
        "error": status.get("error"),
    })


# =============================================================================
# FACTORY
# =============================================================================

def create_whatsapp_login_tool() -> ToolDefinition:
    """Create the whatsapp_login tool definition."""
    return ToolDefinition(
        name="whatsapp_login",
        description=WHATSAPP_LOGIN_DESCRIPTION,
        parameters=WHATSAPP_LOGIN_SCHEMA,
        execute=whatsapp_login_execute,
    )
