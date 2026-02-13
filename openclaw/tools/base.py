"""Core tool framework — definitions, registry, and parameter helpers.

Reference:
  - tools/common.ts          → ToolResult, param helpers, jsonResult
  - pi-tools.ts              → createOpenClawCodingTools, tool assembly
  - pi-tool-definition-adapter.ts → schema adaptation
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable, Literal

log = logging.getLogger(__name__)


# =============================================================================
# TOOL RESULT — Matches AgentToolResult<T> from reference
# =============================================================================

@dataclass
class ToolResultContent:
    """A single content block in a tool result."""
    type: Literal["text", "image"]
    text: str | None = None
    # Image fields (for future use)
    data: str | None = None        # base64 data
    mime_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"type": self.type}
        if self.type == "text":
            d["text"] = self.text or ""
        elif self.type == "image":
            d["data"] = self.data or ""
            d["mimeType"] = self.mime_type or "image/png"
        return d


@dataclass
class ToolResult:
    """The result returned by a tool execution.

    Reference: AgentToolResult<T> in pi-agent-core.
    """
    content: list[ToolResultContent] = field(default_factory=list)
    details: dict[str, Any] | None = None
    is_error: bool = False

    def to_text(self) -> str:
        """Concatenate all text content blocks."""
        return "\n".join(
            c.text for c in self.content
            if c.type == "text" and c.text
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": [c.to_dict() for c in self.content],
            "details": self.details,
            "isError": self.is_error,
        }


def text_result(text: str, *, is_error: bool = False, **details: Any) -> ToolResult:
    """Create a simple text ToolResult."""
    return ToolResult(
        content=[ToolResultContent(type="text", text=text)],
        details=details if details else None,
        is_error=is_error,
    )


def json_result(payload: Any) -> ToolResult:
    """Create a JSON ToolResult.

    Reference: jsonResult() in tools/common.ts
    """
    return ToolResult(
        content=[ToolResultContent(type="text", text=json.dumps(payload, indent=2))],
        details=payload if isinstance(payload, dict) else None,
    )


def error_result(message: str, **details: Any) -> ToolResult:
    """Create an error ToolResult."""
    merged = {"status": "failed"}
    merged.update(details)
    return ToolResult(
        content=[ToolResultContent(type="text", text=message)],
        details=merged,
        is_error=True,
    )


# =============================================================================
# TOOL DEFINITION — Matches AgentTool<P, D> interface
# =============================================================================

# The execute function signature
ToolExecuteFn = Callable[
    [str, dict[str, Any]],  # (tool_call_id, params)
    Awaitable[ToolResult]
]


@dataclass
class ToolDefinition:
    """A tool that the agent can invoke.

    Reference: AgentTool interface in pi-agent-core.
    """
    name: str
    description: str
    parameters: dict[str, Any]   # JSON Schema
    execute: ToolExecuteFn
    label: str | None = None
    # Metadata for policy checking (optional)
    plugin_id: str | None = None

    def to_llm_schema(self) -> dict[str, Any]:
        """Convert to the LLM tool-calling schema (OpenAI format)."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


# =============================================================================
# TOOL REGISTRY — collects and manages all available tools
# =============================================================================

class ToolRegistry:
    """Manages tool registration and lookup.

    The runtime uses this to:
    1. Build the tool schema list sent to the LLM
    2. Dispatch tool calls to the correct handler
    """

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}

    def register(self, tool: ToolDefinition) -> None:
        """Register a tool definition."""
        if tool.name in self._tools:
            log.warning("tool_already_registered", extra={"name": tool.name})
        self._tools[tool.name] = tool
        log.debug("tool_registered", extra={"name": tool.name})

    def register_many(self, tools: list[ToolDefinition]) -> None:
        """Register multiple tools at once."""
        for tool in tools:
            self.register(tool)

    def unregister(self, name: str) -> None:
        """Remove a tool by name."""
        self._tools.pop(name, None)

    def get(self, name: str) -> ToolDefinition | None:
        """Get a tool by name."""
        return self._tools.get(name)

    def has(self, name: str) -> bool:
        """Check if a tool is registered."""
        return name in self._tools

    def list_names(self) -> list[str]:
        """List all registered tool names."""
        return list(self._tools.keys())

    def list_tools(self) -> list[ToolDefinition]:
        """List all registered tools."""
        return list(self._tools.values())

    def to_llm_tools(self) -> list[dict[str, Any]]:
        """Generate the tool schema list for the LLM call."""
        return [t.to_llm_schema() for t in self._tools.values()]

    async def execute(
        self,
        tool_call_id: str,
        name: str,
        arguments: dict[str, Any],
    ) -> ToolResult:
        """Execute a tool by name.

        Returns an error result if the tool is not found or execution fails.
        """
        tool = self._tools.get(name)
        if not tool:
            return error_result(f"Unknown tool: {name}")

        try:
            result = await tool.execute(tool_call_id, arguments)
            return result
        except Exception as exc:
            log.error("tool_execution_error", extra={
                "tool": name,
                "error": str(exc),
            })
            return error_result(f"Tool '{name}' failed: {exc}")

    def __len__(self) -> int:
        return len(self._tools)


# =============================================================================
# PARAM HELPERS — Reference: readStringParam, readNumberParam, etc.
# =============================================================================

def read_string_param(
    params: dict[str, Any],
    key: str,
    *,
    required: bool = False,
    trim: bool = True,
    label: str | None = None,
    allow_empty: bool = False,
    aliases: list[str] | None = None,
) -> str | None:
    """Read a string parameter from a params dict.

    Reference: readStringParam() in tools/common.ts
    Supports aliases: e.g. file_path → path (Claude Code compat).
    """
    lbl = label or key
    raw = params.get(key)
    # Try aliases if main key missing
    if raw is None and aliases:
        for alias in aliases:
            raw = params.get(alias)
            if raw is not None:
                break

    if not isinstance(raw, str):
        if required:
            raise ValueError(f"{lbl} required")
        return None

    value = raw.strip() if trim else raw
    if not value and not allow_empty:
        if required:
            raise ValueError(f"{lbl} required")
        return None
    return value


def read_number_param(
    params: dict[str, Any],
    key: str,
    *,
    required: bool = False,
    label: str | None = None,
    integer: bool = False,
) -> int | float | None:
    """Read a numeric parameter from a params dict.

    Reference: readNumberParam() in tools/common.ts
    """
    lbl = label or key
    raw = params.get(key)
    value: int | float | None = None

    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = raw
    elif isinstance(raw, str):
        trimmed = raw.strip()
        if trimmed:
            try:
                value = float(trimmed)
            except ValueError:
                pass

    if value is None:
        if required:
            raise ValueError(f"{lbl} required")
        return None

    if not (isinstance(value, (int, float)) and value == value):  # NaN check
        if required:
            raise ValueError(f"{lbl} required")
        return None

    return int(value) if integer else value


def read_bool_param(
    params: dict[str, Any],
    key: str,
    *,
    default: bool | None = None,
) -> bool | None:
    """Read a boolean parameter from a params dict."""
    raw = params.get(key)
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    # Truthy string coercion
    if isinstance(raw, str):
        return raw.strip().lower() in ("true", "1", "yes")
    return default


def normalize_tool_params(params: Any) -> dict[str, Any] | None:
    """Normalize tool parameters from Claude Code conventions to our conventions.

    Claude Code uses file_path/old_string/new_string while we use path/oldText/newText.

    Reference: normalizeToolParams() in pi-tools.read.ts
    """
    if not params or not isinstance(params, dict):
        return None
    normalized = dict(params)
    # file_path → path
    if "file_path" in normalized and "path" not in normalized:
        normalized["path"] = normalized.pop("file_path")
    # old_string → oldText
    if "old_string" in normalized and "oldText" not in normalized:
        normalized["oldText"] = normalized.pop("old_string")
    # new_string → newText
    if "new_string" in normalized and "newText" not in normalized:
        normalized["newText"] = normalized.pop("new_string")
    return normalized
