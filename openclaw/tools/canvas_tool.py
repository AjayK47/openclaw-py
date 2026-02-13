"""Canvas tool — Generate and manage live UI artifacts.

Reference: canvas-tool.ts in reference repo.

The canvas tool allows the agent to create rich UI artifacts
(HTML pages, React components, SVG graphics, Mermaid diagrams)
that are rendered live in the client dashboard.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable, Awaitable

from .base import (
    ToolDefinition,
    ToolResult,
    text_result,
    json_result,
    error_result,
    read_string_param,
    read_bool_param,
)

log = logging.getLogger(__name__)


# =============================================================================
# SCHEMA
# =============================================================================

CANVAS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "description": "Action: 'create' to create a new canvas, 'update' to update existing, 'close' to close",
            "enum": ["create", "update", "close"],
        },
        "type": {
            "type": "string",
            "description": "Canvas content type: 'html', 'react', 'svg', 'mermaid', 'markdown'",
            "enum": ["html", "react", "svg", "mermaid", "markdown"],
        },
        "title": {
            "type": "string",
            "description": "Title for the canvas artifact",
        },
        "content": {
            "type": "string",
            "description": "The content to render (HTML, JSX, SVG, Mermaid syntax, or Markdown)",
        },
        "canvas_id": {
            "type": "string",
            "description": "Canvas ID (required for 'update' and 'close' actions)",
        },
    },
    "required": ["action"],
}

CANVAS_DESCRIPTION = (
    "Create and manage live UI artifacts. You can create HTML pages, React components, "
    "SVG graphics, Mermaid diagrams, or Markdown documents that render live in the "
    "user's dashboard. Use 'create' to start, 'update' to modify, 'close' to remove."
)


# =============================================================================
# CANVAS STORE (in-memory)
# =============================================================================

_canvas_store: dict[str, dict[str, Any]] = {}


def _generate_canvas_id() -> str:
    """Generate a unique canvas ID."""
    return f"canvas_{int(time.time() * 1000)}"


# Canvas event callback (set by gateway to push updates to clients)
CanvasEventFn = Callable[
    [str, dict[str, Any]],  # (event_type, payload)
    Awaitable[None]
]

_canvas_event_fn: CanvasEventFn | None = None


def set_canvas_event_fn(fn: CanvasEventFn | None) -> None:
    """Set the callback for canvas events (called by gateway setup)."""
    global _canvas_event_fn
    _canvas_event_fn = fn


def get_canvas_store() -> dict[str, dict[str, Any]]:
    """Get the in-memory canvas store (for gateway to read)."""
    return _canvas_store


# =============================================================================
# EXECUTE
# =============================================================================

async def canvas_execute(
    tool_call_id: str,
    args: dict[str, Any],
) -> ToolResult:
    """Execute the 'canvas' tool."""
    action = read_string_param(args, "action") or "create"
    canvas_type = read_string_param(args, "type") or "html"
    title = read_string_param(args, "title") or "Untitled"
    content = read_string_param(args, "content", allow_empty=True) or ""
    canvas_id = read_string_param(args, "canvas_id")

    if action == "create":
        cid = _generate_canvas_id()
        entry = {
            "id": cid,
            "type": canvas_type,
            "title": title,
            "content": content,
            "created_at": time.time(),
            "updated_at": time.time(),
            "version": 1,
        }
        _canvas_store[cid] = entry

        if _canvas_event_fn:
            try:
                await _canvas_event_fn("canvas.created", entry)
            except Exception as exc:
                log.warning("canvas_event_error", extra={"error": str(exc)})

        return json_result({
            "status": "created",
            "canvas_id": cid,
            "type": canvas_type,
            "title": title,
            "message": f"Canvas '{title}' created with ID {cid}",
        })

    elif action == "update":
        if not canvas_id:
            return error_result("canvas_id is required for 'update' action")

        existing = _canvas_store.get(canvas_id)
        if not existing:
            return error_result(f"Canvas not found: {canvas_id}")

        if content:
            existing["content"] = content
        if title and title != "Untitled":
            existing["title"] = title
        if canvas_type:
            existing["type"] = canvas_type
        existing["updated_at"] = time.time()
        existing["version"] = existing.get("version", 0) + 1

        if _canvas_event_fn:
            try:
                await _canvas_event_fn("canvas.updated", existing)
            except Exception as exc:
                log.warning("canvas_event_error", extra={"error": str(exc)})

        return json_result({
            "status": "updated",
            "canvas_id": canvas_id,
            "version": existing["version"],
            "message": f"Canvas '{existing['title']}' updated (v{existing['version']})",
        })

    elif action == "close":
        if not canvas_id:
            return error_result("canvas_id is required for 'close' action")

        existing = _canvas_store.pop(canvas_id, None)
        if not existing:
            return error_result(f"Canvas not found: {canvas_id}")

        if _canvas_event_fn:
            try:
                await _canvas_event_fn("canvas.closed", {"id": canvas_id})
            except Exception as exc:
                log.warning("canvas_event_error", extra={"error": str(exc)})

        return json_result({
            "status": "closed",
            "canvas_id": canvas_id,
            "message": f"Canvas '{existing.get('title', canvas_id)}' closed",
        })

    else:
        return error_result(f"Unknown canvas action: {action}. Use 'create', 'update', or 'close'.")


# =============================================================================
# TOOL FACTORY
# =============================================================================

def create_canvas_tool() -> ToolDefinition:
    """Create the 'canvas' tool definition."""
    return ToolDefinition(
        name="canvas",
        label="canvas",
        description=CANVAS_DESCRIPTION,
        parameters=CANVAS_SCHEMA,
        execute=canvas_execute,
    )
