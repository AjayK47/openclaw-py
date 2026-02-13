"""
Browser Tools: Agent-facing tool definitions for browser control
=================================================================

Exposes browser capabilities as LLM tool definitions:
  - browser_navigate: Go to a URL
  - browser_snapshot: Get page accessibility tree
  - browser_screenshot: Capture page image
  - browser_click: Click an element
  - browser_type: Type text into an element
  - browser_scroll: Scroll the page
  - browser_tabs: Manage browser tabs
  - browser_wait: Wait for page conditions

Reference:
    reference-repo/src/browser/routes/agent.act.ts
    reference-repo/src/browser/routes/agent.snapshot.ts
    reference-repo/src/browser/routes/tabs.ts
"""

from __future__ import annotations

import json
from typing import Any

from openclaw.browser.session import BrowserSession
from openclaw.tools.base import (
    ToolDefinition,
    ToolResult,
    text_result,
    json_result,
    error_result,
    read_string_param,
    read_bool_param,
    read_number_param,
)
from openclaw.infra import get_logger

log = get_logger("browser.tools")


def create_browser_tools(session: BrowserSession | None = None) -> list[ToolDefinition]:
    """Create browser tool definitions for the agent.

    Reference: Browser tool assembly (routes registered in routes/index.ts)
    """
    _session = session or BrowserSession()

    async def _ensure_session() -> BrowserSession:
        if not _session.is_started:
            await _session.start()
        return _session

    # ── browser_navigate ───────────────────────────────────────────

    async def navigate_exec(params: dict[str, Any]) -> ToolResult:
        url = read_string_param(params, "url", required=True)
        s = await _ensure_session()
        result = await s.navigate(url)
        if "error" in result:
            return error_result(f"Navigation failed: {result['error']}")
        return json_result(result)

    navigate = ToolDefinition(
        name="browser_navigate",
        description="Navigate to a URL in the browser. Returns the page title and URL after navigation.",
        parameters={
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "The URL to navigate to",
                },
            },
            "required": ["url"],
        },
        execute=navigate_exec,
    )

    # ── browser_snapshot ───────────────────────────────────────────

    async def snapshot_exec(params: dict[str, Any]) -> ToolResult:
        s = await _ensure_session()
        selector = params.get("selector")
        text = await s.get_text_content()
        # Truncate for context window
        if len(text) > 50000:
            text = text[:50000] + "\n... (truncated)"
        return text_result(text)

    snapshot = ToolDefinition(
        name="browser_snapshot",
        description=(
            "Get the text content of the current web page. "
            "Returns the visible text content, useful for reading articles, "
            "search results, documentation, etc."
        ),
        parameters={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "Optional CSS selector to scope the snapshot",
                },
            },
        },
        execute=snapshot_exec,
    )

    # ── browser_screenshot ─────────────────────────────────────────

    async def screenshot_exec(params: dict[str, Any]) -> ToolResult:
        s = await _ensure_session()
        full_page = read_bool_param(params, "full_page", default=False)
        image_bytes = await s.screenshot(full_page=full_page)
        # Return base64 for LLM consumption
        import base64
        b64 = base64.b64encode(image_bytes).decode()
        return ToolResult(content=[{
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": b64,
            },
        }])

    screenshot = ToolDefinition(
        name="browser_screenshot",
        description="Take a screenshot of the current page. Returns the image.",
        parameters={
            "type": "object",
            "properties": {
                "full_page": {
                    "type": "boolean",
                    "description": "Capture full scrollable page (default: false)",
                },
            },
        },
        execute=screenshot_exec,
    )

    # ── browser_click ──────────────────────────────────────────────

    async def click_exec(params: dict[str, Any]) -> ToolResult:
        selector = read_string_param(params, "selector", required=True)
        s = await _ensure_session()
        result = await s.click(selector)
        if not result.get("ok"):
            return error_result(f"Click failed: {result.get('error')}")
        return text_result(f"Clicked: {selector}")

    click = ToolDefinition(
        name="browser_click",
        description="Click an element on the page by CSS selector.",
        parameters={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector for the element to click",
                },
            },
            "required": ["selector"],
        },
        execute=click_exec,
    )

    # ── browser_type ───────────────────────────────────────────────

    async def type_exec(params: dict[str, Any]) -> ToolResult:
        selector = read_string_param(params, "selector", required=True)
        text = read_string_param(params, "text", required=True)
        submit = read_bool_param(params, "submit", default=False)
        s = await _ensure_session()
        result = await s.type_text(selector, text, submit=submit)
        if not result.get("ok"):
            return error_result(f"Type failed: {result.get('error')}")
        return text_result(f"Typed into: {selector}")

    type_tool = ToolDefinition(
        name="browser_type",
        description="Type text into an input element by CSS selector.",
        parameters={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector for the input element",
                },
                "text": {
                    "type": "string",
                    "description": "Text to type into the element",
                },
                "submit": {
                    "type": "boolean",
                    "description": "Press Enter after typing (default: false)",
                },
            },
            "required": ["selector", "text"],
        },
        execute=type_exec,
    )

    # ── browser_scroll ─────────────────────────────────────────────

    async def scroll_exec(params: dict[str, Any]) -> ToolResult:
        direction = read_string_param(params, "direction") or "down"
        amount = read_number_param(params, "amount") or 300
        s = await _ensure_session()
        result = await s.scroll(direction=direction, amount=int(amount))
        return text_result(f"Scrolled {direction}")

    scroll = ToolDefinition(
        name="browser_scroll",
        description="Scroll the page in a direction.",
        parameters={
            "type": "object",
            "properties": {
                "direction": {
                    "type": "string",
                    "enum": ["up", "down", "left", "right"],
                    "description": "Direction to scroll (default: down)",
                },
                "amount": {
                    "type": "number",
                    "description": "Pixels to scroll (default: 300)",
                },
            },
        },
        execute=scroll_exec,
    )

    # ── browser_tabs ───────────────────────────────────────────────

    async def tabs_exec(params: dict[str, Any]) -> ToolResult:
        action = read_string_param(params, "action") or "list"
        s = await _ensure_session()

        if action == "list":
            tabs = await s.list_tabs()
            return json_result({"tabs": tabs})
        elif action == "new":
            url = params.get("url", "about:blank")
            result = await s.new_tab(url)
            return json_result(result)
        elif action == "close":
            index = params.get("index")
            result = await s.close_tab(int(index) if index is not None else None)
            return json_result(result)
        else:
            return error_result(f"Unknown tab action: {action}")

    tabs = ToolDefinition(
        name="browser_tabs",
        description="Manage browser tabs: list, open new, or close tabs.",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "new", "close"],
                    "description": "Tab action to perform",
                },
                "url": {
                    "type": "string",
                    "description": "URL to open (for 'new' action)",
                },
                "index": {
                    "type": "number",
                    "description": "Tab index (for 'close' action)",
                },
            },
        },
        execute=tabs_exec,
    )

    # ── browser_wait ───────────────────────────────────────────────

    async def wait_exec(params: dict[str, Any]) -> ToolResult:
        s = await _ensure_session()
        selector = params.get("selector")
        text = params.get("text")
        timeout = read_number_param(params, "timeout") or 30000
        result = await s.wait_for(
            selector=selector,
            text=text,
            timeout_ms=int(timeout),
        )
        if not result.get("ok"):
            return error_result(f"Wait failed: {result.get('error')}")
        return text_result("Wait condition met.")

    wait = ToolDefinition(
        name="browser_wait",
        description="Wait for a condition on the page (element appears, text appears).",
        parameters={
            "type": "object",
            "properties": {
                "selector": {
                    "type": "string",
                    "description": "CSS selector to wait for",
                },
                "text": {
                    "type": "string",
                    "description": "Text to wait for on the page",
                },
                "timeout": {
                    "type": "number",
                    "description": "Timeout in milliseconds (default: 30000)",
                },
            },
        },
        execute=wait_exec,
    )

    return [navigate, snapshot, screenshot, click, type_tool, scroll, tabs, wait]
