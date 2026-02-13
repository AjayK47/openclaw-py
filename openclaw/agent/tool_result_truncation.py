"""
Tool Result Truncation
=======================

Prevents oversized tool results from consuming the model's context window.

Reference: pi-embedded-runner/tool-result-truncation.ts

KEY DESIGN DECISIONS (from reference):
  - A single tool result should not occupy more than 30% of the context window.
  - Hard cap of 400K characters (~100K tokens) for any single tool result.
  - When truncating, keep at least 2K chars so the model understands what was returned.
  - Try to break at newline boundaries to avoid cutting mid-line.
  - Proportionally distribute budget across multiple text blocks in a single result.
  - Operates both in-memory (before LLM call) and on session transcripts.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("openclaw.agent.tool_result_truncation")


# =============================================================================
# CONSTANTS — Reference: tool-result-truncation.ts lines 8-34
# =============================================================================

# Maximum share of context window a single tool result should occupy (30%)
MAX_TOOL_RESULT_CONTEXT_SHARE = 0.3

# Hard character limit for a single tool result text block.
# Even for the largest context windows (~2M tokens), a single tool result
# should not exceed ~400K characters (~100K tokens).
HARD_MAX_TOOL_RESULT_CHARS = 400_000

# Minimum characters to keep when truncating.
MIN_KEEP_CHARS = 2_000

# Suffix appended to truncated tool results.
TRUNCATION_SUFFIX = (
    "\n\n⚠️ [Content truncated — original was too large for the model's context window. "
    "The content above is a partial view. If you need more, request specific sections or use "
    "offset/limit parameters to read smaller chunks.]"
)


# =============================================================================
# CORE FUNCTIONS — Reference: tool-result-truncation.ts lines 39-65
# =============================================================================

def truncate_tool_result_text(text: str, max_chars: int) -> str:
    """Truncate a single text string to fit within max_chars, preserving the beginning.

    Reference: truncateToolResultText() in tool-result-truncation.ts
    """
    if len(text) <= max_chars:
        return text

    keep_chars = max(MIN_KEEP_CHARS, max_chars - len(TRUNCATION_SUFFIX))

    # Try to break at a newline boundary to avoid cutting mid-line
    cut_point = keep_chars
    last_newline = text.rfind("\n", 0, keep_chars)
    if last_newline > keep_chars * 0.8:
        cut_point = last_newline

    return text[:cut_point] + TRUNCATION_SUFFIX


def calculate_max_tool_result_chars(context_window_tokens: int) -> int:
    """Calculate the maximum allowed characters for a single tool result.

    Uses a rough 4 chars ≈ 1 token heuristic (conservative for English text).

    Reference: calculateMaxToolResultChars() in tool-result-truncation.ts
    """
    max_tokens = int(context_window_tokens * MAX_TOOL_RESULT_CONTEXT_SHARE)
    # Rough conversion: ~4 chars per token on average
    max_chars = max_tokens * 4
    return min(max_chars, HARD_MAX_TOOL_RESULT_CHARS)


# =============================================================================
# MESSAGE-LEVEL FUNCTIONS — Reference: lines 70-125
# =============================================================================

def _get_tool_result_text_length(msg: dict[str, Any]) -> int:
    """Get the total character count of text content in a tool result message.

    Reference: getToolResultTextLength() in tool-result-truncation.ts
    """
    role = msg.get("role", "")
    if role != "tool":
        return 0

    content = msg.get("content", "")
    if isinstance(content, str):
        return len(content)

    if isinstance(content, list):
        total = 0
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text", "")
                if isinstance(text, str):
                    total += len(text)
        return total

    return 0


def _truncate_tool_result_message(msg: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """Truncate a tool result message's text content to fit within max_chars.

    Returns a NEW message (does not mutate the original).

    Reference: truncateToolResultMessage() in tool-result-truncation.ts
    """
    content = msg.get("content", "")

    # Simple string content (most common case for our tool results)
    if isinstance(content, str):
        if len(content) <= max_chars:
            return msg
        return {**msg, "content": truncate_tool_result_text(content, max_chars)}

    # List content (text blocks with proportional budget)
    if isinstance(content, list):
        total_text_chars = _get_tool_result_text_length(msg)
        if total_text_chars <= max_chars:
            return msg

        new_content = []
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "text":
                new_content.append(block)  # Keep non-text blocks (images) as-is
                continue

            text = block.get("text", "")
            if not isinstance(text, str):
                new_content.append(block)
                continue

            # Proportional budget for this block
            block_share = len(text) / total_text_chars if total_text_chars > 0 else 1.0
            block_budget = max(MIN_KEEP_CHARS, int(max_chars * block_share))
            new_content.append({
                **block,
                "text": truncate_tool_result_text(text, block_budget),
            })

        return {**msg, "content": new_content}

    return msg


# =============================================================================
# PUBLIC API — Reference: lines 272-328
# =============================================================================

def truncate_oversized_tool_results_in_messages(
    messages: list[dict[str, Any]],
    context_window_tokens: int,
) -> tuple[list[dict[str, Any]], int]:
    """Truncate oversized tool results in an array of messages (in-memory).

    This is used as a pre-emptive guard before sending messages to the LLM,
    without modifying the session file.

    Returns (new_messages, truncated_count).

    Reference: truncateOversizedToolResultsInMessages() in tool-result-truncation.ts
    """
    max_chars = calculate_max_tool_result_chars(context_window_tokens)
    truncated_count = 0

    result = []
    for msg in messages:
        if msg.get("role") != "tool":
            result.append(msg)
            continue

        text_length = _get_tool_result_text_length(msg)
        if text_length <= max_chars:
            result.append(msg)
            continue

        truncated_count += 1
        log.info(
            "truncating_tool_result",
            extra={
                "original_chars": text_length,
                "max_chars": max_chars,
                "context_window_tokens": context_window_tokens,
            },
        )
        result.append(_truncate_tool_result_message(msg, max_chars))

    return result, truncated_count


def is_oversized_tool_result(msg: dict[str, Any], context_window_tokens: int) -> bool:
    """Check if a tool result message exceeds the size limit for a given context window.

    Reference: isOversizedToolResult() in tool-result-truncation.ts
    """
    if msg.get("role") != "tool":
        return False
    max_chars = calculate_max_tool_result_chars(context_window_tokens)
    return _get_tool_result_text_length(msg) > max_chars


def session_likely_has_oversized_tool_results(
    messages: list[dict[str, Any]],
    context_window_tokens: int,
) -> bool:
    """Heuristic: does the message list contain oversized tool results?

    Used to decide whether to attempt tool result truncation before giving up
    on a context overflow error.

    Reference: sessionLikelyHasOversizedToolResults() in tool-result-truncation.ts
    """
    max_chars = calculate_max_tool_result_chars(context_window_tokens)
    for msg in messages:
        if msg.get("role") != "tool":
            continue
        if _get_tool_result_text_length(msg) > max_chars:
            return True
    return False
