"""
Message Queue: Per-session debouncing for rapid messages
==========================================================

When multiple messages arrive rapidly for the same session (e.g., a user
sends 3 messages in quick succession), we batch them together before
invoking the agent. This prevents:

1. Multiple concurrent agent runs for the same session
2. Race conditions in session persistence
3. Wasted compute processing partial messages

The debouncer waits for a configurable period of silence before
dispatching the accumulated messages as a single merged message.

Reference:
    reference-repo/src/auto-reply/reply/queue/ → message queue system
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from openclaw.channels.base import InboundMessage
from openclaw.infra import get_logger

log = get_logger("channels.queue")

# Default debounce period: wait 1.5 seconds of silence before dispatching
DEFAULT_DEBOUNCE_MS = 1500

# Maximum queue age: force dispatch after this many milliseconds
MAX_QUEUE_AGE_MS = 10_000

# Message handler type
MessageHandler = Callable[[InboundMessage], Awaitable[Any]]


@dataclass
class QueuedBatch:
    """A batch of messages waiting to be dispatched."""
    messages: list[InboundMessage] = field(default_factory=list)
    timer_handle: asyncio.TimerHandle | None = None
    created_at: float = 0.0


class ChannelMessageQueue:
    """Per-session message debouncer.

    When multiple messages arrive rapidly for the same session,
    batch them together before invoking the handler.

    Usage:
        queue = ChannelMessageQueue(debounce_ms=1500)
        queue.set_handler(auto_reply_engine.handle_message)
        await queue.enqueue(inbound_message)

    Reference: message queue in reference-repo/src/auto-reply/reply/queue/
    """

    def __init__(
        self,
        debounce_ms: int = DEFAULT_DEBOUNCE_MS,
        max_age_ms: int = MAX_QUEUE_AGE_MS,
    ) -> None:
        self._debounce_seconds = debounce_ms / 1000.0
        self._max_age_seconds = max_age_ms / 1000.0
        self._batches: dict[str, QueuedBatch] = {}
        self._handler: MessageHandler | None = None
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def set_handler(self, handler: MessageHandler) -> None:
        """Set the message handler that will receive debounced messages."""
        self._handler = handler

    async def enqueue(self, msg: InboundMessage) -> None:
        """Add a message to the debounce queue.

        The message will be dispatched after the debounce period expires
        with no new messages for the same session.

        Args:
            msg: Inbound message to queue.
        """
        session_key = msg.session_key
        if not session_key:
            # No session key = can't debounce, dispatch immediately
            await self._dispatch_single(msg)
            return

        if self._loop is None:
            self._loop = asyncio.get_running_loop()

        async with self._lock:
            batch = self._batches.get(session_key)

            if batch is None:
                # Create new batch
                batch = QueuedBatch(
                    messages=[msg],
                    created_at=self._loop.time(),
                )
                self._batches[session_key] = batch
            else:
                # Add to existing batch
                batch.messages.append(msg)

                # Cancel previous timer
                if batch.timer_handle is not None:
                    batch.timer_handle.cancel()

            # Check if batch has exceeded max age → force dispatch
            age = self._loop.time() - batch.created_at
            if age >= self._max_age_seconds:
                await self._dispatch_batch(session_key)
                return

            # Set new debounce timer
            batch.timer_handle = self._loop.call_later(
                self._debounce_seconds,
                lambda sk=session_key: asyncio.ensure_future(
                    self._on_debounce_expire(sk)
                ),
            )

    async def _on_debounce_expire(self, session_key: str) -> None:
        """Called when the debounce timer expires for a session."""
        async with self._lock:
            await self._dispatch_batch(session_key)

    async def _dispatch_batch(self, session_key: str) -> None:
        """Dispatch all queued messages for a session as a merged message."""
        batch = self._batches.pop(session_key, None)
        if batch is None or not batch.messages:
            return

        if batch.timer_handle is not None:
            batch.timer_handle.cancel()

        # Merge messages into a single InboundMessage
        merged = self._merge_messages(batch.messages)

        log.info(
            "queue_dispatch",
            session_key=session_key,
            message_count=len(batch.messages),
        )

        await self._dispatch_single(merged)

    async def _dispatch_single(self, msg: InboundMessage) -> None:
        """Dispatch a single message to the handler."""
        if self._handler is None:
            log.warn("queue_no_handler")
            return

        try:
            await self._handler(msg)
        except Exception as e:
            log.error("queue_dispatch_error", error=str(e), session_key=msg.session_key)

    def _merge_messages(self, messages: list[InboundMessage]) -> InboundMessage:
        """Merge multiple messages into one.

        Uses the first message as the base and concatenates bodies.
        Media from all messages is collected.
        """
        if len(messages) == 1:
            return messages[0]

        base = messages[0]
        # Concatenate bodies with newline separators
        bodies = [m.body for m in messages if m.body.strip()]
        merged_body = "\n".join(bodies)

        # Collect all media
        all_media_urls: list[str] = []
        all_media_types: list[str] = []
        for m in messages:
            all_media_urls.extend(m.media_urls)
            all_media_types.extend(m.media_types)

        # Use the latest message's metadata
        latest = messages[-1]

        return InboundMessage(
            body=merged_body,
            raw_body="\n".join(m.raw_body for m in messages if m.raw_body),
            body_for_agent=merged_body,
            command_body=merged_body,
            session_key=base.session_key,
            channel=base.channel,
            chat_type=base.chat_type,
            account_id=base.account_id,
            sender_id=base.sender_id,
            sender_name=base.sender_name,
            sender_username=base.sender_username,
            message_id=latest.message_id,
            thread_id=latest.thread_id,
            was_mentioned=any(m.was_mentioned for m in messages),
            is_command_authorized=any(m.is_command_authorized for m in messages),
            media_urls=all_media_urls,
            media_types=all_media_types,
            provider=base.provider,
            originating_channel=base.originating_channel,
            originating_to=base.originating_to,
            group_subject=base.group_subject,
        )

    async def flush_all(self) -> None:
        """Flush all pending batches immediately (for shutdown)."""
        async with self._lock:
            session_keys = list(self._batches.keys())
            for sk in session_keys:
                await self._dispatch_batch(sk)

    @property
    def pending_count(self) -> int:
        """Number of sessions with pending messages."""
        return len(self._batches)
