"""
Memory Tools: Agent-facing tools for memory search and retrieval
==================================================================

Exposes two tools:
  - memory_search: Semantic search across memory files
  - memory_get: Read a specific file/line range from memory

Reference:
    reference-repo/src/tools/memory-tool.ts
"""

from __future__ import annotations

import json
from typing import Any

from openclaw.tools.base import (
    ToolDefinition,
    ToolResult,
    text_result,
    json_result,
    error_result,
    read_string_param,
    read_number_param,
)
from openclaw.memory.manager import MemoryManager
from openclaw.infra import get_logger

log = get_logger("memory.tools")


def create_memory_tools(manager: MemoryManager) -> list[ToolDefinition]:
    """Create memory tools for the agent.

    Reference: createMemorySearchTool() + createMemoryGetTool() in memory-tool.ts
    """

    # ── memory_search ──────────────────────────────────────────────

    async def search_exec(tool_call_id: str, params: dict[str, Any]) -> ToolResult:
        query = read_string_param(params, "query", required=True)
        max_results = int(read_number_param(params, "max_results") or 6)
        min_score = float(read_number_param(params, "min_score") or 0.35)

        results = await manager.search(
            query,
            max_results=max_results,
            min_score=min_score,
        )

        if not results:
            return text_result("No matching memories found.")

        return json_result({
            "results": [r.to_dict() for r in results],
            "count": len(results),
        })

    search = ToolDefinition(
        name="memory_search",
        description=(
            "Search across memory files (MEMORY.md, memory/*.md) for relevant "
            "information about prior work, decisions, preferences, people, dates, "
            "and context. Use before answering questions about history or knowledge."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Natural language search query",
                },
                "max_results": {
                    "type": "number",
                    "description": "Maximum results to return (default: 6)",
                },
                "min_score": {
                    "type": "number",
                    "description": "Minimum relevance score 0-1 (default: 0.35)",
                },
            },
            "required": ["query"],
        },
        execute=search_exec,
    )

    # ── memory_get ─────────────────────────────────────────────────

    async def get_exec(tool_call_id: str, params: dict[str, Any]) -> ToolResult:
        path = read_string_param(params, "path", required=True)
        from_line = params.get("from_line")
        num_lines = params.get("lines")

        result = await manager.read_file(
            path,
            from_line=int(from_line) if from_line else None,
            num_lines=int(num_lines) if num_lines else None,
        )

        if "error" in result:
            return error_result(result["error"])

        return text_result(result.get("text", ""))

    get_tool = ToolDefinition(
        name="memory_get",
        description=(
            "Read a specific file or line range from memory. Use after memory_search "
            "to retrieve the full content of a relevant memory section."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to the memory file",
                },
                "from_line": {
                    "type": "number",
                    "description": "Start line number (1-indexed)",
                },
                "lines": {
                    "type": "number",
                    "description": "Number of lines to read (default: 50)",
                },
            },
            "required": ["path"],
        },
        execute=get_exec,
    )

    return [search, get_tool]
