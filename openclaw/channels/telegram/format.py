"""
Telegram Formatting: Markdown → Telegram HTML conversion + text chunking
=========================================================================

Telegram supports a subset of HTML for formatting. We convert markdown
to Telegram-compatible HTML:
  **bold** → <b>bold</b>
  *italic* → <i>italic</i>
  `code` → <code>code</code>
  ```block``` → <pre><code>block</code></pre>
  ~~strike~~ → <s>strike</s>
  ||spoiler|| → <tg-spoiler>spoiler</tg-spoiler>
  [text](url) → <a href="url">text</a>
  > blockquote → <blockquote>blockquote</blockquote>

Reference:
    reference-repo/src/telegram/format.ts → markdownToTelegramHtml()
"""

from __future__ import annotations

import re
import html


# Telegram text chunk limit
TELEGRAM_TEXT_CHUNK_LIMIT = 4000


def escape_html(text: str) -> str:
    """Escape HTML entities for Telegram."""
    return html.escape(text, quote=False)


def markdown_to_telegram_html(text: str) -> str:
    """Convert markdown to Telegram-compatible HTML.

    Reference: markdownToTelegramHtml() in format.ts

    This handles the subset of markdown that Telegram supports.
    Falls back to escaped plain text if conversion fails.
    """
    try:
        return _convert_markdown(text)
    except Exception:
        # Fallback: escape the raw text
        return escape_html(text)


def _convert_markdown(text: str) -> str:
    """Internal markdown → Telegram HTML converter."""
    # Process code blocks FIRST (before other patterns can interfere)
    result = _process_code_blocks(text)

    # Process inline code (backticks)
    result = re.sub(
        r'`([^`\n]+)`',
        lambda m: f'<code>{escape_html(m.group(1))}</code>',
        result,
    )

    # Bold: **text**
    result = re.sub(
        r'\*\*(.+?)\*\*',
        lambda m: f'<b>{m.group(1)}</b>',
        result,
    )

    # Italic: *text* (but not inside bold markers)
    result = re.sub(
        r'(?<!\*)\*([^*\n]+)\*(?!\*)',
        lambda m: f'<i>{m.group(1)}</i>',
        result,
    )

    # Strikethrough: ~~text~~
    result = re.sub(
        r'~~(.+?)~~',
        lambda m: f'<s>{m.group(1)}</s>',
        result,
    )

    # Spoiler: ||text||
    result = re.sub(
        r'\|\|(.+?)\|\|',
        lambda m: f'<tg-spoiler>{m.group(1)}</tg-spoiler>',
        result,
    )

    # Links: [text](url)
    result = re.sub(
        r'\[([^\]]+)\]\(([^)]+)\)',
        lambda m: f'<a href="{escape_html(m.group(2))}">{m.group(1)}</a>',
        result,
    )

    # Blockquotes: > text (at start of line)
    lines = result.split('\n')
    processed_lines = []
    in_blockquote = False
    blockquote_lines: list[str] = []

    for line in lines:
        if line.startswith('> '):
            blockquote_lines.append(line[2:])
            in_blockquote = True
        elif line.startswith('>') and len(line) == 1:
            blockquote_lines.append('')
            in_blockquote = True
        else:
            if in_blockquote:
                processed_lines.append(
                    f'<blockquote>{chr(10).join(blockquote_lines)}</blockquote>'
                )
                blockquote_lines = []
                in_blockquote = False
            processed_lines.append(line)

    if in_blockquote:
        processed_lines.append(
            f'<blockquote>{chr(10).join(blockquote_lines)}</blockquote>'
        )

    return '\n'.join(processed_lines)


def _process_code_blocks(text: str) -> str:
    """Process fenced code blocks: ```lang\ncode\n``` → <pre><code>code</code></pre>"""

    def replace_code_block(match: re.Match) -> str:
        lang = match.group(1) or ""
        code = match.group(2)
        escaped = escape_html(code.strip())
        if lang:
            return f'<pre><code class="language-{escape_html(lang)}">{escaped}</code></pre>'
        return f'<pre><code>{escaped}</code></pre>'

    # Match ```lang\n...\n```
    result = re.sub(
        r'```(\w*)\n(.*?)```',
        replace_code_block,
        text,
        flags=re.DOTALL,
    )
    return result


def chunk_text(text: str, limit: int = TELEGRAM_TEXT_CHUNK_LIMIT) -> list[str]:
    """Split text into chunks that fit within Telegram's limit.

    Tries to split at paragraph breaks, then newlines, then mid-sentence.

    Reference: markdownToTelegramHtmlChunks() in format.ts
    """
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    remaining = text

    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break

        # Try to split at a double newline (paragraph break)
        split_at = _find_split_point(remaining, limit, '\n\n')
        if split_at == -1:
            # Try single newline
            split_at = _find_split_point(remaining, limit, '\n')
        if split_at == -1:
            # Try space
            split_at = _find_split_point(remaining, limit, ' ')
        if split_at == -1:
            # Hard split at limit
            split_at = limit

        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()

    return [c for c in chunks if c]  # Filter out empty chunks


def _find_split_point(text: str, limit: int, separator: str) -> int:
    """Find the last occurrence of separator within the limit."""
    # Look for the separator within the limit
    pos = text.rfind(separator, 0, limit)
    if pos > 0:
        return pos + len(separator)
    return -1
