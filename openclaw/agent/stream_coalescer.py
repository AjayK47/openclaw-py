"""Stream coalescer — Buffer and flush streaming LLM output.

Reference:
  - src/auto-reply/reply/block-streaming.ts → resolveBlockStreamingCoalescing
  - src/auto-reply/reply/block-reply-coalescer.ts → createBlockReplyCoalescer

Buffers text chunks from the LLM stream and flushes them based on
min/max character limits and idle timeouts, producing more natural
reading-sized blocks instead of raw token-by-token output.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

log = logging.getLogger(__name__)


# =============================================================================
# CONFIGURATION
# =============================================================================

@dataclass
class CoalesceConfig:
    """Configuration for stream coalescing.

    Reference: resolveBlockStreamingCoalescing() in block-streaming.ts
    """
    min_chars: int = 800
    """Minimum characters to accumulate before flushing."""

    max_chars: int = 1200
    """Maximum characters before forcing a flush."""

    idle_ms: float = 1000.0
    """Milliseconds of idle time before flushing whatever is buffered."""

    joiner: str = ""
    """String to join chunks (default: empty, chunks concatenated directly)."""

    flush_on_newline: bool = True
    """Flush when a paragraph boundary (double newline) is detected after min_chars."""

    flush_on_code_block: bool = True
    """Flush at code block boundaries (```) for cleaner output."""

    enabled: bool = True
    """Whether coalescing is active. If False, chunks pass through immediately."""


DEFAULT_COALESCE_CONFIG = CoalesceConfig()


# =============================================================================
# STREAM COALESCER
# =============================================================================

# Callback type for flushed content
FlushCallback = Callable[[str], Awaitable[None] | None]


class StreamCoalescer:
    """Buffers streaming text and flushes in natural-reading blocks.

    Reference: createBlockReplyCoalescer() in block-reply-coalescer.ts

    Usage:
        coalescer = StreamCoalescer(config, on_flush=my_callback)
        for chunk in stream:
            await coalescer.enqueue(chunk.text)
        await coalescer.flush()  # Flush remaining buffer
    """

    def __init__(
        self,
        config: CoalesceConfig | None = None,
        on_flush: FlushCallback | None = None,
    ) -> None:
        self._config = config or DEFAULT_COALESCE_CONFIG
        self._on_flush = on_flush
        self._buffer: list[str] = []
        self._buffer_len: int = 0
        self._idle_task: asyncio.Task[None] | None = None
        self._flushed_total: int = 0
        self._last_enqueue: float = 0.0

    @property
    def buffer_length(self) -> int:
        """Current buffered character count."""
        return self._buffer_len

    @property
    def total_flushed(self) -> int:
        """Total characters flushed so far."""
        return self._flushed_total

    async def enqueue(self, text: str) -> None:
        """Add a text chunk to the buffer.

        May trigger a flush if conditions are met.
        """
        if not text:
            return

        if not self._config.enabled:
            # Pass-through mode
            await self._do_flush(text)
            return

        self._buffer.append(text)
        self._buffer_len += len(text)
        self._last_enqueue = time.monotonic()

        # Cancel any pending idle flush
        self._cancel_idle_timer()

        # Check flush conditions
        should_flush = False

        # Max chars exceeded → force flush
        if self._buffer_len >= self._config.max_chars:
            should_flush = True

        # Paragraph boundary after min_chars
        elif (
            self._config.flush_on_newline
            and self._buffer_len >= self._config.min_chars
            and "\n\n" in text
        ):
            should_flush = True

        # Code block boundary after min_chars
        elif (
            self._config.flush_on_code_block
            and self._buffer_len >= self._config.min_chars
            and "```" in text
        ):
            should_flush = True

        if should_flush:
            await self._flush_buffer()
        else:
            # Start idle timer
            self._start_idle_timer()

    async def flush(self) -> None:
        """Flush any remaining buffered content."""
        self._cancel_idle_timer()
        if self._buffer:
            await self._flush_buffer()

    async def _flush_buffer(self) -> None:
        """Flush the current buffer content."""
        if not self._buffer:
            return

        content = self._config.joiner.join(self._buffer)
        self._buffer.clear()
        self._buffer_len = 0

        await self._do_flush(content)

    async def _do_flush(self, content: str) -> None:
        """Deliver flushed content to the callback."""
        if not content:
            return

        self._flushed_total += len(content)

        if self._on_flush:
            result = self._on_flush(content)
            if asyncio.iscoroutine(result):
                await result

    def _start_idle_timer(self) -> None:
        """Start (or restart) the idle flush timer."""
        self._cancel_idle_timer()
        if self._config.idle_ms > 0:
            delay = self._config.idle_ms / 1000.0
            self._idle_task = asyncio.ensure_future(self._idle_flush(delay))

    def _cancel_idle_timer(self) -> None:
        """Cancel any pending idle flush timer."""
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
            self._idle_task = None

    async def _idle_flush(self, delay: float) -> None:
        """Wait for idle period, then flush."""
        try:
            await asyncio.sleep(delay)
            # Only flush if no new content arrived during sleep
            if self._buffer and (time.monotonic() - self._last_enqueue) >= delay * 0.9:
                await self._flush_buffer()
        except asyncio.CancelledError:
            pass


# =============================================================================
# FACTORY / CONVENIENCE
# =============================================================================

def create_coalescer(
    on_flush: FlushCallback,
    *,
    config: CoalesceConfig | None = None,
    enabled: bool = True,
) -> StreamCoalescer:
    """Create a configured stream coalescer.

    Args:
        on_flush: Callback invoked with each coalesced block of text.
        config: Coalescing configuration. Defaults to DEFAULT_COALESCE_CONFIG.
        enabled: Master switch. If False, chunks pass through immediately.
    """
    cfg = config or CoalesceConfig()
    if not enabled:
        cfg = CoalesceConfig(enabled=False)
    return StreamCoalescer(config=cfg, on_flush=on_flush)
