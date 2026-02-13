"""Outbound delivery pipeline — Streaming/chunked delivery with rate limiting.

Reference: src/channels/outbound/ in the reference repo

Provides:
  - OutboundDeliveryPipeline: Centralized message delivery with chunking,
    rate limiting, retry logic, and streaming support
  - Chunked delivery: Splits large messages into channel-appropriate chunks
  - Streaming: Buffers streaming content and delivers in blocks
  - Rate limiting: Per-channel token bucket with backoff
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

from openclaw.channels.base import (
    OutboundMessage,
    DeliveryResult,
)

log = logging.getLogger(__name__)

# Default limits
DEFAULT_CHUNK_SIZE = 4000
DEFAULT_STREAM_BUFFER_SIZE = 1500
DEFAULT_STREAM_IDLE_MS = 1000
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BASE_MS = 500


# =============================================================================
# CHUNKING
# =============================================================================

def chunk_text_smart(
    text: str,
    max_chars: int = DEFAULT_CHUNK_SIZE,
    *,
    prefer_newline: bool = True,
) -> list[str]:
    """Split text into chunks, preferring natural boundaries.

    Strategy:
      1. Split at paragraph boundaries (double newline)
      2. Split at single newline boundaries
      3. Split at sentence boundaries (. ! ?)
      4. Hard split at max_chars

    Args:
        text: The text to chunk
        max_chars: Maximum characters per chunk
        prefer_newline: Prefer splitting at newlines
    """
    if not text or len(text) <= max_chars:
        return [text] if text else []

    chunks: list[str] = []
    remaining = text

    while remaining:
        if len(remaining) <= max_chars:
            chunks.append(remaining)
            break

        # Find a good split point
        split_at = max_chars

        if prefer_newline:
            # Try paragraph boundary
            para_idx = remaining.rfind("\n\n", 0, max_chars)
            if para_idx > max_chars // 4:
                split_at = para_idx + 2  # Include the double newline

            # Try single newline
            elif (nl_idx := remaining.rfind("\n", 0, max_chars)) > max_chars // 4:
                split_at = nl_idx + 1

            # Try sentence boundary
            else:
                for punct in [". ", "! ", "? ", ".\n"]:
                    idx = remaining.rfind(punct, 0, max_chars)
                    if idx > max_chars // 4:
                        split_at = idx + len(punct)
                        break

        chunk = remaining[:split_at].rstrip()
        if chunk:
            chunks.append(chunk)
        remaining = remaining[split_at:].lstrip()

    return chunks


# =============================================================================
# STREAMING DELIVERY BUFFER
# =============================================================================

@dataclass
class StreamBuffer:
    """Buffers streaming content for batched delivery.

    Accumulates text until a flush condition is met:
      - Buffer exceeds max_chars
      - Idle timeout reached
      - Manual flush requested
    """
    max_chars: int = DEFAULT_STREAM_BUFFER_SIZE
    idle_ms: int = DEFAULT_STREAM_IDLE_MS
    buffer: str = ""
    last_append: float = 0.0
    flush_count: int = 0

    def append(self, text: str) -> str | None:
        """Append text to the buffer.

        Returns the flushed text if a flush condition is met, else None.
        """
        self.buffer += text
        self.last_append = time.time()

        if len(self.buffer) >= self.max_chars:
            return self.flush()
        return None

    def flush(self) -> str:
        """Force flush and return buffered content."""
        content = self.buffer
        self.buffer = ""
        if content:
            self.flush_count += 1
        return content

    def should_idle_flush(self) -> bool:
        """Check if idle timeout has been reached."""
        if not self.buffer:
            return False
        elapsed_ms = (time.time() - self.last_append) * 1000
        return elapsed_ms >= self.idle_ms

    @property
    def is_empty(self) -> bool:
        return not self.buffer


# =============================================================================
# RATE LIMITER — Token Bucket with Backoff
# =============================================================================

@dataclass
class RateLimitState:
    """Per-channel rate limit state using token bucket algorithm."""
    tokens: float = 10.0
    max_tokens: float = 10.0
    refill_rate: float = 2.0  # tokens per second
    last_refill: float = field(default_factory=time.time)
    consecutive_429s: int = 0
    backoff_until: float = 0.0

    def try_consume(self, cost: float = 1.0) -> bool:
        """Try to consume tokens. Returns True if allowed."""
        now = time.time()

        # Check backoff
        if now < self.backoff_until:
            return False

        # Refill tokens
        elapsed = now - self.last_refill
        self.tokens = min(self.max_tokens, self.tokens + elapsed * self.refill_rate)
        self.last_refill = now

        # Consume
        if self.tokens >= cost:
            self.tokens -= cost
            self.consecutive_429s = 0
            return True
        return False

    def report_rate_limited(self, retry_after_ms: int = 0) -> None:
        """Report a 429/rate-limit response."""
        self.consecutive_429s += 1
        base_backoff = retry_after_ms if retry_after_ms else DEFAULT_RETRY_BASE_MS
        # Exponential backoff with jitter
        backoff_ms = base_backoff * (2 ** min(self.consecutive_429s - 1, 6))
        self.backoff_until = time.time() + backoff_ms / 1000

    async def wait_for_token(self, cost: float = 1.0, timeout: float = 30.0) -> bool:
        """Wait until a token is available or timeout."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.try_consume(cost):
                return True
            # Wait a short time
            wait = max(0.05, (cost - self.tokens) / self.refill_rate)
            wait = min(wait, deadline - time.time(), 1.0)
            if wait > 0:
                await asyncio.sleep(wait)
        return False


class RateLimiter:
    """Manages per-channel rate limit states."""

    def __init__(self) -> None:
        self._states: dict[str, RateLimitState] = {}

    def get_state(self, channel_key: str) -> RateLimitState:
        """Get or create rate limit state for a channel."""
        if channel_key not in self._states:
            self._states[channel_key] = RateLimitState()
        return self._states[channel_key]

    def configure(
        self,
        channel_key: str,
        *,
        max_tokens: float = 10.0,
        refill_rate: float = 2.0,
    ) -> None:
        """Configure rate limits for a channel."""
        state = self.get_state(channel_key)
        state.max_tokens = max_tokens
        state.refill_rate = refill_rate
        state.tokens = min(state.tokens, max_tokens)

    async def acquire(self, channel_key: str, timeout: float = 30.0) -> bool:
        """Acquire a rate limit token. Waits if necessary."""
        state = self.get_state(channel_key)
        return await state.wait_for_token(timeout=timeout)

    def report_rate_limited(
        self, channel_key: str, retry_after_ms: int = 0
    ) -> None:
        """Report a rate-limit response from the channel API."""
        state = self.get_state(channel_key)
        state.report_rate_limited(retry_after_ms)

    def clear(self) -> None:
        """Clear all rate limit states."""
        self._states.clear()


# =============================================================================
# OUTBOUND DELIVERY PIPELINE
# =============================================================================

# Type for the actual send function
SendFn = Callable[[str, OutboundMessage], Awaitable[DeliveryResult]]


class OutboundDeliveryPipeline:
    """Centralized outbound message delivery with chunking, rate limiting, retries.

    Reference: Outbound delivery pipeline in the reference repo.

    Usage:
        pipeline = OutboundDeliveryPipeline()
        pipeline.register_sender("telegram", telegram_channel.send)
        result = await pipeline.deliver("telegram", "chat123", OutboundMessage(text="Hello"))
    """

    def __init__(
        self,
        *,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_base_ms: int = DEFAULT_RETRY_BASE_MS,
    ) -> None:
        self._senders: dict[str, SendFn] = {}
        self._chunk_limits: dict[str, int] = {}
        self._rate_limiter = RateLimiter()
        self._max_retries = max_retries
        self._retry_base_ms = retry_base_ms
        self._stream_buffers: dict[str, StreamBuffer] = {}

    # ---- Registration ----

    def register_sender(
        self,
        channel_id: str,
        send_fn: SendFn,
        *,
        chunk_limit: int = DEFAULT_CHUNK_SIZE,
        rate_tokens: float = 10.0,
        rate_refill: float = 2.0,
    ) -> None:
        """Register a channel's send function."""
        self._senders[channel_id] = send_fn
        self._chunk_limits[channel_id] = chunk_limit
        self._rate_limiter.configure(
            channel_id,
            max_tokens=rate_tokens,
            refill_rate=rate_refill,
        )

    # ---- Delivery ----

    async def deliver(
        self,
        channel_id: str,
        target: str,
        message: OutboundMessage,
    ) -> DeliveryResult:
        """Deliver a message through the pipeline.

        Steps:
          1. Chunk the text if it exceeds the channel limit
          2. Acquire rate limit token
          3. Send with retry logic
          4. Report rate limits
        """
        send_fn = self._senders.get(channel_id)
        if not send_fn:
            return DeliveryResult(ok=False, error=f"No sender registered for {channel_id}")

        # Chunk if needed
        chunk_limit = self._chunk_limits.get(channel_id, DEFAULT_CHUNK_SIZE)
        text = message.text or ""

        if len(text) <= chunk_limit:
            return await self._send_with_retry(channel_id, target, message, send_fn)

        # Split into chunks
        chunks = chunk_text_smart(text, chunk_limit)
        last_result = DeliveryResult(ok=True)

        for i, chunk_text_str in enumerate(chunks):
            chunk_msg = OutboundMessage(
                text=chunk_text_str,
                reply_to_id=message.reply_to_id if i == 0 else "",
                thread_id=message.thread_id,
                channel_data=message.channel_data,
            )
            # Only include media on the last chunk
            if i == len(chunks) - 1 and (message.media_url or message.media_urls):
                chunk_msg.media_url = message.media_url
                chunk_msg.media_urls = message.media_urls
                chunk_msg.media_types = message.media_types

            result = await self._send_with_retry(channel_id, target, chunk_msg, send_fn)
            if not result.ok:
                return result
            last_result = result

            # Small delay between chunks to avoid rate limits
            if i < len(chunks) - 1:
                await asyncio.sleep(0.2)

        return last_result

    async def _send_with_retry(
        self,
        channel_id: str,
        target: str,
        message: OutboundMessage,
        send_fn: SendFn,
    ) -> DeliveryResult:
        """Send a message with rate limiting and retry logic."""
        for attempt in range(self._max_retries + 1):
            # Rate limit check
            acquired = await self._rate_limiter.acquire(channel_id, timeout=15.0)
            if not acquired:
                log.warning("delivery_rate_limited", extra={
                    "channel_id": channel_id,
                    "target": target,
                })
                if attempt >= self._max_retries:
                    return DeliveryResult(ok=False, error="Rate limited — exceeded max retries")
                continue

            try:
                result = await send_fn(target, message)

                if result.ok:
                    return result

                # Check for rate limit errors
                error_lower = (result.error or "").lower()
                if "429" in error_lower or "rate" in error_lower or "too many" in error_lower:
                    self._rate_limiter.report_rate_limited(channel_id)
                    if attempt < self._max_retries:
                        backoff_ms = self._retry_base_ms * (2 ** attempt)
                        log.info("delivery_retry", extra={
                            "channel_id": channel_id,
                            "attempt": attempt + 1,
                            "backoff_ms": backoff_ms,
                        })
                        await asyncio.sleep(backoff_ms / 1000)
                        continue

                return result

            except Exception as exc:
                if attempt < self._max_retries:
                    backoff_ms = self._retry_base_ms * (2 ** attempt)
                    log.warning("delivery_error_retry", extra={
                        "channel_id": channel_id,
                        "attempt": attempt + 1,
                        "error": str(exc),
                    })
                    await asyncio.sleep(backoff_ms / 1000)
                    continue
                return DeliveryResult(ok=False, error=str(exc))

        return DeliveryResult(ok=False, error="Exhausted retries")

    # ---- Streaming ----

    def get_stream_buffer(
        self,
        key: str,
        *,
        max_chars: int = DEFAULT_STREAM_BUFFER_SIZE,
        idle_ms: int = DEFAULT_STREAM_IDLE_MS,
    ) -> StreamBuffer:
        """Get or create a stream buffer for a delivery target."""
        if key not in self._stream_buffers:
            self._stream_buffers[key] = StreamBuffer(
                max_chars=max_chars,
                idle_ms=idle_ms,
            )
        return self._stream_buffers[key]

    def remove_stream_buffer(self, key: str) -> None:
        """Remove a stream buffer."""
        self._stream_buffers.pop(key, None)

    async def stream_append(
        self,
        channel_id: str,
        target: str,
        text: str,
        *,
        buffer_key: str = "",
    ) -> DeliveryResult | None:
        """Append text to a streaming buffer, sending if flush conditions met.

        Returns DeliveryResult if a flush occurred, None otherwise.
        """
        key = buffer_key or f"{channel_id}:{target}"
        buf = self.get_stream_buffer(key)

        flushed = buf.append(text)
        if flushed:
            return await self.deliver(
                channel_id, target, OutboundMessage(text=flushed)
            )
        return None

    async def stream_flush(
        self,
        channel_id: str,
        target: str,
        *,
        buffer_key: str = "",
    ) -> DeliveryResult | None:
        """Force flush the stream buffer."""
        key = buffer_key or f"{channel_id}:{target}"
        buf = self._stream_buffers.get(key)
        if not buf or buf.is_empty:
            self.remove_stream_buffer(key)
            return None

        text = buf.flush()
        self.remove_stream_buffer(key)

        if text:
            return await self.deliver(
                channel_id, target, OutboundMessage(text=text)
            )
        return None

    # ---- Status ----

    def registered_channels(self) -> list[str]:
        """List channels with registered senders."""
        return list(self._senders.keys())

    def stats(self) -> dict[str, Any]:
        """Get pipeline statistics."""
        return {
            "registered_channels": list(self._senders.keys()),
            "active_streams": len(self._stream_buffers),
        }


# =============================================================================
# SINGLETON
# =============================================================================

_pipeline: OutboundDeliveryPipeline | None = None


def get_delivery_pipeline() -> OutboundDeliveryPipeline:
    """Get or create the global OutboundDeliveryPipeline singleton."""
    global _pipeline
    if _pipeline is None:
        _pipeline = OutboundDeliveryPipeline()
    return _pipeline


def reset_delivery_pipeline() -> None:
    """Reset the global pipeline (for testing)."""
    global _pipeline
    _pipeline = None
