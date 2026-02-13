"""
Slack Formatting: Markdown → Slack mrkdwn conversion
=====================================================

Slack uses its own markup format called "mrkdwn" which differs from
standard Markdown. This module converts between them.

Key differences:
    - Bold: *text* (single asterisk, not double)
    - Italic: _text_ (underscore)
    - Code: `code` (same)
    - Code block: ```code``` (same)
    - Strikethrough: ~text~ (single tilde)
    - Links: <url|text> (angle bracket format)

Reference:
    reference-repo/extensions/slack/src/send.ts
"""

from __future__ import annotations

import re

# Slack message length limit
SLACK_TEXT_LIMIT = 4000


def markdown_to_slack_mrkdwn(text: str) -> str:
    """Convert standard Markdown to Slack mrkdwn format.

    Handles:
        **bold** → *bold*
        *italic* → _italic_
        ~~strike~~ → ~strike~
        [text](url) → <url|text>
    """
    # Protect code blocks and inline code from mangling
    code_blocks: list[str] = []

    def _save_code(m: re.Match[str]) -> str:
        code_blocks.append(m.group(0))
        return f"\x00CODE{len(code_blocks) - 1}\x00"

    result = re.sub(r"```[\s\S]*?```|`[^`\n]+`", _save_code, text)

    # Italic FIRST: single *text* → _text_  (must happen before bold strips **)
    result = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"_\1_", result)

    # Bold: **text** → *text*  (now safe — single *'s are already converted)
    result = re.sub(r"\*\*(.+?)\*\*", r"*\1*", result)

    # Strikethrough: ~~text~~ → ~text~
    result = re.sub(r"~~(.+?)~~", r"~\1~", result)

    # Links: [text](url) → <url|text>
    result = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"<\2|\1>", result)

    # Restore code blocks
    for i, code in enumerate(code_blocks):
        result = result.replace(f"\x00CODE{i}\x00", code)

    return result


def chunk_text_slack(text: str, limit: int = SLACK_TEXT_LIMIT) -> list[str]:
    """Split text into chunks for Slack's message limit."""
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    remaining = text

    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break

        split_at = remaining.rfind("\n\n", 0, limit)
        if split_at <= 0:
            split_at = remaining.rfind("\n", 0, limit)
        if split_at <= 0:
            split_at = remaining.rfind(" ", 0, limit)
        if split_at <= 0:
            split_at = limit

        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()

    return [c for c in chunks if c]
