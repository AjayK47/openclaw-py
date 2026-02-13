"""
Session Compaction: Summarize old messages to stay within context limits
========================================================================

When a conversation grows too long for the model's context window,
compaction summarizes older messages and replaces them with a compact
summary, keeping recent messages intact.

HOW IT WORKS (from studying reference-repo/src/agents/compaction.ts):

1. Count tokens of all messages
2. If tokens > context_limit × threshold:
   a. Split older messages into chunks
   b. Summarize each chunk using the LLM
   c. Merge chunk summaries if needed
   d. Replace old messages with a "system" summary message
   e. Keep recent messages intact
3. Adaptive chunking adjusts chunk sizes based on message sizes
4. Fallback summarization handles oversized messages

Reference:
    reference-repo/src/agents/compaction.ts  → summarizeInStages(), splitMessagesByTokenShare()
    reference-repo/src/agents/pi-embedded-runner/compact.ts → compactEmbeddedPiSessionDirect()
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from openclaw.agent.models import (
    LLMProvider,
    estimate_messages_tokens,
    estimate_tokens,
)
from openclaw.infra import get_logger
from openclaw.session.store import TranscriptMessage

log = get_logger("agent/compaction")


# =============================================================================
# CONSTANTS — from reference compaction.ts
# =============================================================================

DEFAULT_SUMMARY_FALLBACK = "No prior history."
DEFAULT_PARTS = 2
MERGE_SUMMARIES_INSTRUCTIONS = (
    "Merge these partial summaries into a single cohesive summary. "
    "Preserve decisions, TODOs, open questions, and any constraints."
)

# When messages use more than this share of context, compact
COMPACTION_THRESHOLD = 0.75

# Reserve this many tokens for the response
RESERVE_TOKENS = 4096

# Min messages before splitting into parts
MIN_MESSAGES_FOR_SPLIT = 6

# Max tokens per chunk when summarizing
MAX_CHUNK_TOKENS = 40_000

# Messages larger than this fraction of context window are "oversized"
OVERSIZED_THRESHOLD = 0.4


# =============================================================================
# DATA CLASSES
# =============================================================================

@dataclass
class CompactionResult:
    """Result of a compaction operation.

    Reference: EmbeddedPiCompactResult in types.ts
    """
    ok: bool
    compacted: bool
    reason: str | None = None
    summary: str | None = None
    tokens_before: int = 0
    tokens_after: int = 0
    messages_before: int = 0
    messages_after: int = 0


# =============================================================================
# TOKEN ESTIMATION
# =============================================================================

def _messages_to_dicts(messages: list[TranscriptMessage]) -> list[dict[str, Any]]:
    """Convert transcript messages to dicts for token counting."""
    return [msg.to_llm_message() for msg in messages]


def _estimate_msg_tokens(messages: list[TranscriptMessage]) -> int:
    """Estimate token count for a list of TranscriptMessages."""
    return estimate_messages_tokens(_messages_to_dicts(messages))


def _estimate_single_msg_tokens(msg: TranscriptMessage) -> int:
    """Estimate token count for a single TranscriptMessage."""
    return estimate_messages_tokens([msg.to_llm_message()])


def _is_oversized_for_summary(msg: TranscriptMessage, context_window: int) -> bool:
    """Check if a message is too large to include in summarization.

    Reference: isOversizedForSummary() in compaction.ts
    """
    msg_tokens = _estimate_single_msg_tokens(msg)
    return msg_tokens > int(context_window * OVERSIZED_THRESHOLD)


# =============================================================================
# CHUNKING — from reference compaction.ts
# =============================================================================

def split_messages_by_token_share(
    messages: list[TranscriptMessage],
    parts: int = DEFAULT_PARTS,
) -> list[list[TranscriptMessage]]:
    """Split messages into roughly equal token-sized chunks.

    Reference: splitMessagesByTokenShare() in compaction.ts
    """
    if not messages:
        return []

    # Normalize parts
    parts = min(parts, max(1, len(messages) // 2))
    parts = max(1, parts)

    if parts == 1:
        return [messages]

    # Calculate token count for each message
    token_counts = [
        estimate_messages_tokens([m.to_llm_message()])
        for m in messages
    ]
    total_tokens = sum(token_counts)
    target_per_part = total_tokens / parts

    chunks: list[list[TranscriptMessage]] = []
    current_chunk: list[TranscriptMessage] = []
    current_tokens = 0

    for msg, tokens in zip(messages, token_counts):
        current_chunk.append(msg)
        current_tokens += tokens

        if current_tokens >= target_per_part and len(chunks) < parts - 1:
            chunks.append(current_chunk)
            current_chunk = []
            current_tokens = 0

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


def chunk_messages_by_max_tokens(
    messages: list[TranscriptMessage],
    max_tokens: int,
) -> list[list[TranscriptMessage]]:
    """Split messages into chunks of at most max_tokens each.

    Reference: chunkMessagesByMaxTokens() in compaction.ts
    """
    if not messages:
        return []

    chunks: list[list[TranscriptMessage]] = []
    current_chunk: list[TranscriptMessage] = []
    current_tokens = 0

    for msg in messages:
        msg_tokens = estimate_messages_tokens([msg.to_llm_message()])

        if current_tokens + msg_tokens > max_tokens and current_chunk:
            chunks.append(current_chunk)
            current_chunk = []
            current_tokens = 0

        current_chunk.append(msg)
        current_tokens += msg_tokens

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


# =============================================================================
# TOOL-RESULT PAIRING REPAIR
# =============================================================================

def repair_tool_use_result_pairing(
    messages: list[TranscriptMessage],
) -> list[TranscriptMessage]:
    """Repair orphaned tool_result messages after dropping chunks.

    Reference: repairToolUseResultPairing() in compaction.ts

    After compaction drops older messages, we may end up with:
    - tool_result messages that have no corresponding tool_use (assistant) message
    - assistant messages with tool_calls that have no corresponding tool results

    This function removes orphaned tool results and injects placeholder results
    for orphaned tool calls.
    """
    if not messages:
        return messages

    # Collect all tool_call IDs from assistant messages
    defined_tool_call_ids: set[str] = set()
    for msg in messages:
        if msg.role == "assistant" and msg.tool_calls:
            for tc in msg.tool_calls:
                tc_id = tc.get("id", "")
                if tc_id:
                    defined_tool_call_ids.add(tc_id)

    # Collect all tool_call_ids from tool result messages
    result_tool_call_ids: set[str] = set()
    for msg in messages:
        if msg.role == "tool" and msg.tool_call_id:
            result_tool_call_ids.add(msg.tool_call_id)

    repaired: list[TranscriptMessage] = []
    for msg in messages:
        if msg.role == "tool" and msg.tool_call_id:
            # Drop orphaned tool results (no matching tool_call)
            if msg.tool_call_id not in defined_tool_call_ids:
                log.debug(
                    "dropping_orphaned_tool_result",
                    tool_call_id=msg.tool_call_id,
                )
                continue
        repaired.append(msg)

        # After an assistant message with tool_calls, inject placeholder results
        # for any tool_calls that don't have corresponding results
        if msg.role == "assistant" and msg.tool_calls:
            for tc in msg.tool_calls:
                tc_id = tc.get("id", "")
                if tc_id and tc_id not in result_tool_call_ids:
                    tool_name = tc.get("function", {}).get("name", "unknown")
                    repaired.append(TranscriptMessage(
                        role="tool",
                        content="[Result omitted during compaction]",
                        tool_call_id=tc_id,
                        name=tool_name,
                    ))
                    log.debug(
                        "injected_placeholder_tool_result",
                        tool_call_id=tc_id,
                        tool_name=tool_name,
                    )

    return repaired


# =============================================================================
# SUMMARIZATION
# =============================================================================

def _format_messages_for_summary(messages: list[TranscriptMessage]) -> str:
    """Format messages into a text block for summarization."""
    lines: list[str] = []
    for msg in messages:
        role = msg.role.upper()
        content = msg.content if isinstance(msg.content, str) else str(msg.content)
        if msg.tool_calls:
            tool_names = [
                tc.get("function", {}).get("name", "unknown")
                for tc in msg.tool_calls
            ]
            lines.append(f"[{role}]: {content}\n  [Tool calls: {', '.join(tool_names)}]")
        elif msg.role == "tool":
            name = msg.name or "unknown"
            # Truncate long tool results
            if len(content) > 500:
                content = content[:497] + "..."
            lines.append(f"[TOOL RESULT ({name})]: {content}")
        else:
            lines.append(f"[{role}]: {content}")
    return "\n".join(lines)


async def summarize_messages(
    messages: list[TranscriptMessage],
    llm: LLMProvider,
    model: str | None = None,
    custom_instructions: str | None = None,
    previous_summary: str | None = None,
) -> str:
    """Summarize a list of messages into a compact summary.

    Reference: summarizeChunks(), generateSummary() in compaction.ts
    """
    if not messages:
        return DEFAULT_SUMMARY_FALLBACK

    # Build the summarization prompt
    formatted = _format_messages_for_summary(messages)
    prompt_parts = [
        "Summarize the following conversation concisely. Focus on:",
        "- Key decisions made",
        "- Important information shared",
        "- Open tasks or TODOs",
        "- Any constraints or requirements mentioned",
        "- Code changes or technical details discussed",
        "",
        "Keep the summary factual and actionable. Do not add opinions.",
    ]

    if previous_summary:
        prompt_parts.append("")
        prompt_parts.append("Previous context summary:")
        prompt_parts.append(previous_summary)

    if custom_instructions:
        prompt_parts.append("")
        prompt_parts.append(custom_instructions)

    prompt_parts.append("")
    prompt_parts.append("Conversation to summarize:")
    prompt_parts.append(formatted)

    system_prompt = "\n".join(prompt_parts)

    response = await llm.complete(
        messages=[
            {"role": "system", "content": "You are a conversation summarizer. Be concise."},
            {"role": "user", "content": system_prompt},
        ],
        model=model,
        max_tokens=2048,
        temperature=0.0,
    )
    summary = response.text.strip()
    if not summary:
        return DEFAULT_SUMMARY_FALLBACK
    return summary


async def summarize_with_fallback(
    messages: list[TranscriptMessage],
    llm: LLMProvider,
    *,
    model: str | None = None,
    context_window: int = 200_000,
    previous_summary: str | None = None,
) -> str:
    """Summarize messages with fallback for oversized content.

    Reference: summarizeWithFallback() in compaction.ts

    1. Try full summarization of all messages
    2. If that fails, separate oversized messages and summarize only small ones
    3. Final fallback: return a note about what was in the conversation
    """
    if not messages:
        return DEFAULT_SUMMARY_FALLBACK

    # Attempt 1: Full summarization
    try:
        summary = await summarize_messages(
            messages,
            llm,
            model,
            previous_summary=previous_summary,
        )
        return summary
    except Exception as full_error:
        log.warning("full_summarization_failed", error=str(full_error))

    # Attempt 2: Partial summarization (exclude oversized messages)
    small_messages: list[TranscriptMessage] = []
    oversized_notes: list[str] = []

    for msg in messages:
        if _is_oversized_for_summary(msg, context_window):
            role = msg.role
            tokens = _estimate_single_msg_tokens(msg)
            oversized_notes.append(
                f"[Large {role} (~{tokens / 1000:.1f}K tokens) omitted from summary]"
            )
        else:
            small_messages.append(msg)

    if small_messages:
        try:
            partial_summary = await summarize_messages(
                small_messages,
                llm,
                model,
                previous_summary=previous_summary,
            )
            notes = "\n".join(oversized_notes)
            return f"{partial_summary}\n\n{notes}" if notes else partial_summary
        except Exception as partial_error:
            log.warning("partial_summarization_failed", error=str(partial_error))

    # Attempt 3: Final fallback
    return (
        f"Context contained {len(messages)} messages "
        f"({len(oversized_notes)} oversized). "
        f"Summary unavailable due to size limits."
    )


async def summarize_in_stages(
    messages: list[TranscriptMessage],
    llm: LLMProvider,
    model: str | None = None,
    context_window: int = 200_000,
    previous_summary: str | None = None,
    parts: int = DEFAULT_PARTS,
) -> str:
    """Multi-stage summarization for large message sets.

    Reference: summarizeInStages() in compaction.ts

    For large conversations:
    1. Split into chunks
    2. Summarize each chunk (with fallback for oversized)
    3. Merge chunk summaries into one
    """
    if len(messages) < MIN_MESSAGES_FOR_SPLIT:
        return await summarize_with_fallback(
            messages, llm, model=model,
            context_window=context_window, previous_summary=previous_summary,
        )

    # Split messages into chunks
    chunks = split_messages_by_token_share(messages, parts=parts)

    if len(chunks) <= 1:
        return await summarize_with_fallback(
            messages, llm, model=model,
            context_window=context_window, previous_summary=previous_summary,
        )

    # Summarize each chunk (using fallback for each)
    chunk_summaries: list[str] = []
    for i, chunk in enumerate(chunks):
        log.debug("summarizing_chunk", chunk=i + 1, total=len(chunks), messages=len(chunk))
        summary = await summarize_with_fallback(
            chunk,
            llm,
            model=model,
            context_window=context_window,
            previous_summary=previous_summary if i == 0 else None,
        )
        chunk_summaries.append(summary)

    # Merge summaries
    if len(chunk_summaries) == 1:
        return chunk_summaries[0]

    merge_prompt = MERGE_SUMMARIES_INSTRUCTIONS + "\n\n"
    for i, summary in enumerate(chunk_summaries):
        merge_prompt += f"--- Part {i + 1} ---\n{summary}\n\n"

    try:
        response = await llm.complete(
            messages=[
                {"role": "system", "content": "You are a conversation summarizer. Merge these summaries concisely."},
                {"role": "user", "content": merge_prompt},
            ],
            model=model,
            max_tokens=2048,
            temperature=0.0,
        )
        return response.text.strip() or DEFAULT_SUMMARY_FALLBACK
    except Exception as e:
        log.error("summary_merge_failed", error=str(e))
        # Return concatenated summaries as fallback
        return "\n\n".join(chunk_summaries)


# =============================================================================
# MAIN COMPACTION — the public API
# =============================================================================

async def compact_session(
    messages: list[TranscriptMessage],
    llm: LLMProvider,
    *,
    model: str | None = None,
    context_window: int = 200_000,
    threshold: float = COMPACTION_THRESHOLD,
    reserve_tokens: int = RESERVE_TOKENS,
    previous_summary: str | None = None,
) -> CompactionResult:
    """Compact a session by summarizing old messages.

    Reference: compactEmbeddedPiSessionDirect() in compact.ts

    The algorithm:
    1. Check if total tokens exceed threshold
    2. If yes, determine how many old messages to summarize
    3. Summarize old messages → create a summary system message
    4. Return the summary + kept recent messages
    5. Repair tool-use/result pairing in remaining messages

    Returns a CompactionResult with the summary and message counts.
    """
    if not messages:
        return CompactionResult(ok=True, compacted=False, reason="empty")

    # Estimate current token usage
    total_tokens = _estimate_msg_tokens(messages)
    max_allowed = int(context_window * threshold) - reserve_tokens

    if total_tokens <= max_allowed:
        return CompactionResult(
            ok=True,
            compacted=False,
            reason="within_limit",
            tokens_before=total_tokens,
            tokens_after=total_tokens,
            messages_before=len(messages),
            messages_after=len(messages),
        )

    log.info(
        "compaction_needed",
        total_tokens=total_tokens,
        max_allowed=max_allowed,
        messages=len(messages),
    )

    # Determine split point — keep recent messages, summarize old ones
    # Keep enough recent messages to fit comfortably
    keep_tokens = max_allowed // 2  # keep about half the budget for recent msgs
    kept_messages: list[TranscriptMessage] = []
    kept_tokens = 0

    for msg in reversed(messages):
        msg_tokens = estimate_messages_tokens([msg.to_llm_message()])
        if kept_tokens + msg_tokens > keep_tokens and kept_messages:
            break
        kept_messages.insert(0, msg)
        kept_tokens += msg_tokens

    # Messages to summarize = everything we're not keeping
    split_point = len(messages) - len(kept_messages)
    if split_point <= 0:
        return CompactionResult(
            ok=True,
            compacted=False,
            reason="nothing_to_compact",
            tokens_before=total_tokens,
            tokens_after=total_tokens,
            messages_before=len(messages),
            messages_after=len(messages),
        )

    old_messages = messages[:split_point]

    # Summarize old messages (with fallback for oversized)
    summary = await summarize_in_stages(
        old_messages,
        llm,
        model=model,
        context_window=context_window,
        previous_summary=previous_summary,
    )

    # Repair tool-use/result pairing in kept messages
    kept_messages = repair_tool_use_result_pairing(kept_messages)

    summary_tokens = estimate_tokens(summary)
    after_tokens = summary_tokens + _estimate_msg_tokens(kept_messages)

    log.info(
        "compaction_complete",
        tokens_before=total_tokens,
        tokens_after=after_tokens,
        messages_before=len(messages),
        messages_after=len(kept_messages) + 1,  # +1 for summary msg
        summarized_messages=len(old_messages),
    )

    return CompactionResult(
        ok=True,
        compacted=True,
        summary=summary,
        tokens_before=total_tokens,
        tokens_after=after_tokens,
        messages_before=len(messages),
        messages_after=len(kept_messages) + 1,
    )
