"""Directive handling — Parse inline directives from user messages.

Reference:
  - src/auto-reply/reply/directive-handling.parse.ts → parseInlineDirectives
  - src/auto-reply/reply/streaming-directives.ts → createStreamingDirectiveAccumulator

Directives allow users to modify agent behavior inline:
  /think high     → Set thinking level
  /model gpt-4o   → Switch model
  /verbose on     → Enable verbose output
  /exec on|off    → Enable/disable command execution
  /clear          → Clear session context
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)


# =============================================================================
# DIRECTIVE TYPES
# =============================================================================

@dataclass
class ParsedDirectives:
    """Result of parsing inline directives from a user message.

    Reference: InlineDirectives type in directive-handling.parse.ts
    """
    # Cleaned message with directives stripped
    cleaned_message: str = ""

    # Extracted settings
    think_level: str | None = None
    model: str | None = None
    verbose: bool | None = None
    exec_enabled: bool | None = None
    clear: bool = False
    system_prompt: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    response_prefix: str | None = None

    # Raw directive strings found
    raw_directives: list[str] = field(default_factory=list)

    @property
    def has_directives(self) -> bool:
        """Whether any directives were found."""
        return bool(self.raw_directives)


# =============================================================================
# DIRECTIVE PARSING
# =============================================================================

# Directive pattern: /command value (at start of line or after whitespace)
_DIRECTIVE_PATTERN = re.compile(
    r"(?:^|\n)\s*/(\w+)(?:\s+(.+?))?(?=\n|$)",
    re.MULTILINE,
)

# Boolean-like values
_BOOL_TRUE = {"on", "true", "yes", "1", "enable", "enabled"}
_BOOL_FALSE = {"off", "false", "no", "0", "disable", "disabled"}


def _parse_bool(value: str | None) -> bool | None:
    """Parse a boolean-like value."""
    if not value:
        return True  # Bare directive = toggle on
    v = value.strip().lower()
    if v in _BOOL_TRUE:
        return True
    if v in _BOOL_FALSE:
        return False
    return None


def parse_inline_directives(message: str) -> ParsedDirectives:
    """Parse inline directives from a user message.

    Reference: parseInlineDirectives() in directive-handling.parse.ts

    Directives are /command [value] patterns. They are stripped from
    the message and returned as parsed settings.

    Supported directives:
        /think <level>    - Set thinking level (off/low/medium/high/max)
        /model <name>     - Switch to a specific model
        /verbose <on|off> - Toggle verbose output
        /exec <on|off>    - Toggle command execution
        /clear            - Clear session / start fresh
        /temp <float>     - Set temperature
        /maxtokens <int>  - Set max output tokens
        /system <text>    - Override system prompt fragment
        /prefix <text>    - Set response prefix
    """
    result = ParsedDirectives()
    cleaned_parts: list[str] = []
    last_end = 0

    for match in _DIRECTIVE_PATTERN.finditer(message):
        # Append text before this directive
        cleaned_parts.append(message[last_end:match.start()])

        directive = match.group(1).lower()
        value = (match.group(2) or "").strip()
        raw = match.group(0).strip()
        result.raw_directives.append(raw)

        if directive == "think":
            result.think_level = value or "medium"
        elif directive == "model":
            if value:
                result.model = value
        elif directive == "verbose":
            result.verbose = _parse_bool(value)
        elif directive == "exec":
            result.exec_enabled = _parse_bool(value)
        elif directive == "clear":
            result.clear = True
        elif directive == "temp" or directive == "temperature":
            try:
                result.temperature = float(value)
            except (ValueError, TypeError):
                pass
        elif directive in ("maxtokens", "max_tokens", "maxtoken"):
            try:
                result.max_tokens = int(value)
            except (ValueError, TypeError):
                pass
        elif directive == "system":
            result.system_prompt = value
        elif directive == "prefix":
            result.response_prefix = value
        else:
            # Unknown directive — keep it in the message
            cleaned_parts.append(match.group(0))
            result.raw_directives.pop()  # Remove from raw list

        last_end = match.end()

    # Append remaining text after last directive
    cleaned_parts.append(message[last_end:])

    # Clean up the result message
    result.cleaned_message = "\n".join(
        line for line in "".join(cleaned_parts).split("\n")
    ).strip()

    # If the entire message was directives, keep a note
    if not result.cleaned_message and result.has_directives:
        result.cleaned_message = ""

    return result


# =============================================================================
# STREAMING DIRECTIVE ACCUMULATOR
# =============================================================================

@dataclass
class StreamingDirective:
    """A directive found in streaming LLM output.

    Reference: Directive tags like [[reply:id]] or [[think:level]] in stream.
    """
    name: str
    value: str


class StreamingDirectiveAccumulator:
    """Accumulates and extracts [[directive:value]] tags from streaming text.

    Reference: createStreamingDirectiveAccumulator() in streaming-directives.ts

    Usage:
        acc = StreamingDirectiveAccumulator()
        clean_text = acc.process("Some text [[reply:12345]] more text")
        directives = acc.directives  # [StreamingDirective("reply", "12345")]
    """

    # Pattern: [[name:value]] or [[name]]
    _PATTERN = re.compile(r"\[\[(\w+)(?::([^\]]*))?\]\]")

    def __init__(self) -> None:
        self._directives: list[StreamingDirective] = []
        self._partial: str = ""  # Partial tag accumulator

    @property
    def directives(self) -> list[StreamingDirective]:
        """All directives found so far."""
        return list(self._directives)

    def process(self, text: str) -> str:
        """Process a text chunk, extracting any directives.

        Returns the text with directive tags removed.
        """
        combined = self._partial + text
        self._partial = ""

        # Check for incomplete tag at the end
        last_open = combined.rfind("[[")
        if last_open >= 0:
            last_close = combined.find("]]", last_open)
            if last_close < 0:
                # Incomplete tag — hold it for next chunk
                self._partial = combined[last_open:]
                combined = combined[:last_open]

        # Extract complete tags
        clean = self._PATTERN.sub(self._handle_match, combined)
        return clean

    def _handle_match(self, match: re.Match[str]) -> str:
        """Handle a matched directive tag."""
        name = match.group(1)
        value = match.group(2) or ""
        self._directives.append(StreamingDirective(name=name, value=value))
        return ""  # Remove from output

    def flush(self) -> str:
        """Flush any remaining partial content."""
        remaining = self._partial
        self._partial = ""
        return remaining

    def reset(self) -> None:
        """Reset the accumulator."""
        self._directives.clear()
        self._partial = ""
