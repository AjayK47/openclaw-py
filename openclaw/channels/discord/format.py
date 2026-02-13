"""
Discord Formatting: Text processing for Discord messages
==========================================================

Discord supports standard Markdown natively, so minimal conversion is needed.
The main concern is respecting the 2000-character message limit.

Reference:
    reference-repo/extensions/discord/src/send.ts
"""

from __future__ import annotations

# Discord message length limit
DISCORD_TEXT_LIMIT = 2000


def chunk_text_discord(text: str, limit: int = DISCORD_TEXT_LIMIT) -> list[str]:
    """Split text into chunks that fit within Discord's limit.

    Discord supports standard markdown, so no conversion is needed.
    Just respect the 2000-char limit.
    """
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    remaining = text

    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break

        # Try to split at code block boundary
        split_at = _find_split_point(remaining, limit, "```")
        if split_at == -1:
            split_at = _find_split_point(remaining, limit, "\n\n")
        if split_at == -1:
            split_at = _find_split_point(remaining, limit, "\n")
        if split_at == -1:
            split_at = _find_split_point(remaining, limit, " ")
        if split_at == -1:
            split_at = limit

        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()

    return [c for c in chunks if c]


def _find_split_point(text: str, limit: int, separator: str) -> int:
    """Find the last occurrence of separator within the limit."""
    pos = text.rfind(separator, 0, limit)
    if pos > 0:
        return pos
    return -1
