"""Tools package — Agent tool implementations.

Reference: pi-tools.ts → createOpenClawCodingTools()

This package provides:
  - base      → ToolDefinition, ToolResult, ToolRegistry, param helpers
  - policy    → Tool groups, profiles, allow/deny filtering
  - exec_tool → Shell command execution
  - process_tool → Process management (list/poll/kill/...)
  - file_tools → File read / write / edit
  - message_tool → Message sending
  - web_search_tool → Web search
  - web_fetch_tool → URL content fetching
  - image_generation_tool → AI image generation
  - canvas_tool → Live UI artifacts
  - cron_tool → Cron job management
  - session_tools → Session management
  - channel_action_tools → Channel-specific actions
  - process_registry → Background process tracking
"""

from .base import (
    ToolDefinition,
    ToolResult,
    ToolResultContent,
    ToolRegistry,
    ToolExecuteFn,
    text_result,
    json_result,
    error_result,
    read_string_param,
    read_number_param,
    read_bool_param,
    normalize_tool_params,
)
from .policy import (
    ToolPolicy,
    normalize_tool_name,
    expand_tool_groups,
    is_tool_allowed,
    filter_tools_by_policy,
    resolve_effective_tool_policy,
    TOOL_GROUPS,
    TOOL_PROFILES,
)
from .exec_tool import create_exec_tool
from .process_tool import create_process_tool
from .file_tools import create_read_tool, create_write_tool, create_edit_tool
from .message_tool import create_message_tool
from .web_search_tool import create_web_search_tool
from .web_fetch_tool import create_web_fetch_tool
from .image_generation_tool import create_image_generation_tool
from .canvas_tool import create_canvas_tool
from .cron_tool import create_cron_tool
from .session_tools import create_session_tool
from .channel_action_tools import create_channel_action_tool
from .gateway_tool import create_gateway_tool, set_gateway_server
from .whatsapp_login_tool import create_whatsapp_login_tool
from .process_registry import get_process_registry, ProcessRegistry


def create_coding_tools(
    *,
    workspace_dir: str | None = None,
) -> list[ToolDefinition]:
    """Create the standard set of coding tools.

    Reference: createOpenClawCodingTools() in pi-tools.ts

    Returns the core set: [exec, process, read, write, edit, message, gateway, whatsapp_login]
    """
    return [
        create_exec_tool(),
        create_process_tool(),
        create_read_tool(root=workspace_dir),
        create_write_tool(root=workspace_dir),
        create_edit_tool(root=workspace_dir),
        create_message_tool(),
        create_gateway_tool(),
        create_whatsapp_login_tool(),
    ]


def create_extended_tools(
    *,
    workspace_dir: str | None = None,
    web_search_config: dict | None = None,
) -> list[ToolDefinition]:
    """Create the extended set of tools (core + web + canvas + cron + sessions + actions).

    Reference: Full tool set from pi-tools.ts with all extensions enabled.
    """
    return [
        *create_coding_tools(workspace_dir=workspace_dir),
        create_web_search_tool(config=web_search_config),
        create_web_fetch_tool(),
        create_image_generation_tool(),
        create_canvas_tool(),
        create_cron_tool(),
        create_session_tool(),
        create_channel_action_tool(),
    ]


__all__ = [
    # Core types
    "ToolDefinition",
    "ToolResult",
    "ToolResultContent",
    "ToolRegistry",
    "ToolExecuteFn",
    # Result helpers
    "text_result",
    "json_result",
    "error_result",
    # Param helpers
    "read_string_param",
    "read_number_param",
    "read_bool_param",
    "normalize_tool_params",
    # Policy
    "ToolPolicy",
    "normalize_tool_name",
    "expand_tool_groups",
    "is_tool_allowed",
    "filter_tools_by_policy",
    "resolve_effective_tool_policy",
    "TOOL_GROUPS",
    "TOOL_PROFILES",
    # Tool factories — core
    "create_exec_tool",
    "create_process_tool",
    "create_read_tool",
    "create_write_tool",
    "create_edit_tool",
    "create_message_tool",
    # Tool factories — extended
    "create_web_search_tool",
    "create_web_fetch_tool",
    "create_image_generation_tool",
    "create_canvas_tool",
    "create_cron_tool",
    "create_session_tool",
    "create_channel_action_tool",
    "create_gateway_tool",
    "set_gateway_server",
    "create_whatsapp_login_tool",
    # Tool assembly
    "create_coding_tools",
    "create_extended_tools",
    # Process registry
    "get_process_registry",
    "ProcessRegistry",
]
