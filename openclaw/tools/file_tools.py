"""File tools — read, write, edit.

Reference:
  - pi-tools.read.ts         → read/write/edit tools, param normalization
  - pi-coding-agent (external)→ createReadTool, createWriteTool, createEditTool base impls

These are the file operation tools for the agent:
  - read: Read file contents (text only for now; image support later)
  - write: Write or overwrite a file
  - edit: Patch a file with oldText → newText replacement
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from .base import (
    ToolDefinition,
    ToolResult,
    ToolResultContent,
    text_result,
    error_result,
    read_string_param,
    read_number_param,
    read_bool_param,
    normalize_tool_params,
)

log = logging.getLogger(__name__)


# =============================================================================
# CONSTANTS
# =============================================================================

MAX_READ_SIZE = 512 * 1024       # 512 KB max file read
MAX_WRITE_SIZE = 1024 * 1024     # 1 MB max file write
DEFAULT_READ_ENCODING = "utf-8"


# =============================================================================
# PATH VALIDATION — Reference: assertSandboxPath() in sandbox-paths.ts
# =============================================================================

def _validate_file_path(
    file_path: str,
    root: str | None = None,
    *,
    must_exist: bool = False,
    must_be_file: bool = False,
) -> str:
    """Validate and resolve a file path.

    Checks:
    - Absolute path or relative to root
    - No directory traversal outside root
    - File existence (optional)
    """
    if not file_path or not file_path.strip():
        raise ValueError("path required")

    path = Path(file_path.strip())

    # If relative and we have a root, resolve against it
    if not path.is_absolute() and root:
        path = Path(root) / path

    resolved = path.resolve()

    # Sandbox check: ensure path is within root
    if root:
        root_resolved = Path(root).resolve()
        try:
            resolved.relative_to(root_resolved)
        except ValueError:
            raise ValueError(
                f"Path '{file_path}' resolves outside the workspace root '{root}'"
            ) from None

    if must_exist and not resolved.exists():
        raise FileNotFoundError(f"File not found: {resolved}")

    if must_be_file and resolved.exists() and not resolved.is_file():
        raise ValueError(f"Not a file: {resolved}")

    return str(resolved)


# =============================================================================
# READ TOOL — Reference: createReadTool() in pi-coding-agent + wrappers in pi-tools.read.ts
# =============================================================================

READ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Path to the file to read",
        },
        "file_path": {
            "type": "string",
            "description": "Alias for path (Claude Code compatibility)",
        },
        "offset": {
            "type": "number",
            "description": "Line offset to start reading from (0-indexed)",
        },
        "limit": {
            "type": "number",
            "description": "Maximum number of lines to read",
        },
    },
    "required": [],
}

READ_DESCRIPTION = (
    "Read a file's contents. Provide path or file_path. "
    "Supports text files. Use offset/limit for large files."
)


async def read_execute(
    tool_call_id: str,
    args: dict[str, Any],
    *,
    root: str | None = None,
) -> ToolResult:
    """Execute the 'read' tool.

    Reference: createOpenClawReadTool() in pi-tools.read.ts
    """
    # Normalize params (file_path → path, etc.)
    normalized = normalize_tool_params(args) or args
    try:
        file_path = read_string_param(
            normalized, "path", required=True,
            label="path (path or file_path)",
            aliases=["file_path"],
        )
    except ValueError as exc:
        return error_result(str(exc))
    if not file_path:
        return error_result("Missing required parameter: path (path or file_path)")

    offset = read_number_param(normalized, "offset", integer=True)
    limit = read_number_param(normalized, "limit", integer=True)

    try:
        resolved = _validate_file_path(
            file_path, root,
            must_exist=True, must_be_file=True,
        )
    except (ValueError, FileNotFoundError) as exc:
        return error_result(str(exc))

    try:
        stat = os.stat(resolved)
        if stat.st_size > MAX_READ_SIZE:
            return error_result(
                f"File too large ({stat.st_size} bytes > {MAX_READ_SIZE} limit). "
                "Use offset/limit to read portions."
            )

        with open(resolved, "r", encoding=DEFAULT_READ_ENCODING, errors="replace") as f:
            lines = f.readlines()

        total_lines = len(lines)

        # Apply offset/limit
        start = int(offset) if offset is not None else 0
        start = max(0, min(start, total_lines))

        if limit is not None:
            end = start + max(0, int(limit))
        else:
            end = total_lines

        sliced = lines[start:end]
        content = "".join(sliced)

        # Add context about the slice
        if start > 0 or end < total_lines:
            header = f"[Lines {start+1}-{min(end, total_lines)} of {total_lines}]\n"
            content = header + content

        return text_result(
            content,
            path=resolved,
            totalLines=total_lines,
            startLine=start,
            endLine=min(end, total_lines),
        )

    except UnicodeDecodeError:
        return error_result(f"Cannot read '{file_path}': not a text file")
    except PermissionError:
        return error_result(f"Permission denied: {file_path}")
    except Exception as exc:
        return error_result(f"Failed to read '{file_path}': {exc}")


# =============================================================================
# WRITE TOOL — Reference: createWriteTool() in pi-coding-agent
# =============================================================================

WRITE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Path to the file to write",
        },
        "file_path": {
            "type": "string",
            "description": "Alias for path (Claude Code compatibility)",
        },
        "content": {
            "type": "string",
            "description": "Content to write to the file",
        },
        "createDirectories": {
            "type": "boolean",
            "description": "Whether to create parent directories if they don't exist",
        },
    },
    "required": [],
}

WRITE_DESCRIPTION = (
    "Write content to a file. Creates the file if it doesn't exist. "
    "Creates parent directories if createDirectories=true. "
    "Provide path or file_path, plus content."
)


async def write_execute(
    tool_call_id: str,
    args: dict[str, Any],
    *,
    root: str | None = None,
) -> ToolResult:
    """Execute the 'write' tool."""
    normalized = normalize_tool_params(args) or args
    try:
        file_path = read_string_param(
            normalized, "path", required=True,
            label="path (path or file_path)",
            aliases=["file_path"],
        )
    except ValueError as exc:
        return error_result(str(exc))
    if not file_path:
        return error_result("Missing required parameter: path (path or file_path)")

    content = read_string_param(
        normalized, "content", required=True,
        label="content", allow_empty=True,
        trim=False,
    )
    if content is None:
        content = ""

    create_dirs = read_bool_param(normalized, "createDirectories", default=True)

    try:
        resolved = _validate_file_path(file_path, root)
    except ValueError as exc:
        return error_result(str(exc))

    if len(content) > MAX_WRITE_SIZE:
        return error_result(
            f"Content too large ({len(content)} bytes > {MAX_WRITE_SIZE} limit)."
        )

    try:
        path_obj = Path(resolved)
        if create_dirs:
            path_obj.parent.mkdir(parents=True, exist_ok=True)

        path_obj.write_text(content, encoding=DEFAULT_READ_ENCODING)
        total_lines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)

        return text_result(
            f"Successfully wrote {len(content)} chars ({total_lines} lines) to {resolved}",
            path=resolved,
            bytesWritten=len(content),
            totalLines=total_lines,
        )
    except PermissionError:
        return error_result(f"Permission denied: {file_path}")
    except Exception as exc:
        return error_result(f"Failed to write '{file_path}': {exc}")


# =============================================================================
# EDIT TOOL — Reference: createEditTool() in pi-coding-agent
# =============================================================================

EDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Path to the file to edit",
        },
        "file_path": {
            "type": "string",
            "description": "Alias for path (Claude Code compatibility)",
        },
        "oldText": {
            "type": "string",
            "description": "Text to search for (must be unique in the file)",
        },
        "old_string": {
            "type": "string",
            "description": "Alias for oldText (Claude Code compatibility)",
        },
        "newText": {
            "type": "string",
            "description": "Replacement text",
        },
        "new_string": {
            "type": "string",
            "description": "Alias for newText (Claude Code compatibility)",
        },
    },
    "required": [],
}

EDIT_DESCRIPTION = (
    "Edit a file by replacing oldText with newText. "
    "The oldText must be unique in the file to avoid ambiguity. "
    "Supports aliases: file_path, old_string, new_string for Claude Code compatibility."
)


async def edit_execute(
    tool_call_id: str,
    args: dict[str, Any],
    *,
    root: str | None = None,
) -> ToolResult:
    """Execute the 'edit' tool."""
    normalized = normalize_tool_params(args) or args
    try:
        file_path = read_string_param(
            normalized, "path", required=True,
            label="path (path or file_path)",
            aliases=["file_path"],
        )
    except ValueError as exc:
        return error_result(str(exc))
    if not file_path:
        return error_result("Missing required parameter: path (path or file_path)")

    try:
        old_text = read_string_param(
            normalized, "oldText", required=True,
            label="oldText (oldText or old_string)",
            aliases=["old_string"],
            trim=False,
            allow_empty=False,
        )
    except ValueError as exc:
        return error_result(str(exc))
    if not old_text:
        return error_result("Missing required parameter: oldText (oldText or old_string)")

    new_text = read_string_param(
        normalized, "newText",
        aliases=["new_string"],
        trim=False,
        allow_empty=True,
    )
    if new_text is None:
        new_text = ""

    try:
        resolved = _validate_file_path(
            file_path, root,
            must_exist=True, must_be_file=True,
        )
    except (ValueError, FileNotFoundError) as exc:
        return error_result(str(exc))

    try:
        content = Path(resolved).read_text(encoding=DEFAULT_READ_ENCODING, errors="replace")
    except Exception as exc:
        return error_result(f"Failed to read '{file_path}': {exc}")

    # Count occurrences of oldText
    count = content.count(old_text)

    if count == 0:
        return error_result(
            f"oldText not found in '{file_path}'. "
            "Make sure the text matches exactly (including whitespace)."
        )

    if count > 1:
        return error_result(
            f"oldText found {count} times in '{file_path}'. "
            "It must be unique. Expand the text to be more specific."
        )

    # Perform the replacement
    new_content = content.replace(old_text, new_text, 1)

    try:
        Path(resolved).write_text(new_content, encoding=DEFAULT_READ_ENCODING)
    except Exception as exc:
        return error_result(f"Failed to write '{file_path}': {exc}")

    return text_result(
        f"Successfully edited '{resolved}'. "
        f"Replaced {len(old_text)} chars with {len(new_text)} chars.",
        path=resolved,
        oldLength=len(old_text),
        newLength=len(new_text),
    )


# =============================================================================
# TOOL FACTORIES
# =============================================================================

def create_read_tool(root: str | None = None) -> ToolDefinition:
    """Create the 'read' file tool.

    Reference: createSandboxedReadTool() in pi-tools.read.ts
    """
    async def _execute(tool_call_id: str, args: dict[str, Any]) -> ToolResult:
        return await read_execute(tool_call_id, args, root=root)

    return ToolDefinition(
        name="read",
        label="read",
        description=READ_DESCRIPTION,
        parameters=READ_SCHEMA,
        execute=_execute,
    )


def create_write_tool(root: str | None = None) -> ToolDefinition:
    """Create the 'write' file tool.

    Reference: createSandboxedWriteTool() in pi-tools.read.ts
    """
    async def _execute(tool_call_id: str, args: dict[str, Any]) -> ToolResult:
        return await write_execute(tool_call_id, args, root=root)

    return ToolDefinition(
        name="write",
        label="write",
        description=WRITE_DESCRIPTION,
        parameters=WRITE_SCHEMA,
        execute=_execute,
    )


def create_edit_tool(root: str | None = None) -> ToolDefinition:
    """Create the 'edit' file tool.

    Reference: createSandboxedEditTool() in pi-tools.read.ts
    """
    async def _execute(tool_call_id: str, args: dict[str, Any]) -> ToolResult:
        return await edit_execute(tool_call_id, args, root=root)

    return ToolDefinition(
        name="edit",
        label="edit",
        description=EDIT_DESCRIPTION,
        parameters=EDIT_SCHEMA,
        execute=_execute,
    )
