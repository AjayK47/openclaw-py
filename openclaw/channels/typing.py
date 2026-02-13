"""
Typing Indicators: Lifecycle management for "typing..." indicators
===================================================================

When the bot is processing a message, it should show a typing indicator
to the user so they know a response is coming. This module manages
the lifecycle of typing indicators.

Flow:
    1. Message arrives → start typing indicator
    2. While agent is processing → keep typing alive (re-send every interval)
    3. Reply delivered → stop typing indicator
    4. Error → cleanup typing indicator

Reference:
    reference-repo/src/channels/typing.ts → createTypingCallbacks()
"""

from __future__ import annotations

import asyncio
from typing import Any

from openclaw.infra import get_logger

log = get_logger("channels.typing")

# Re-send typing indicator every 4 seconds (Telegram expires after ~5s)
TYPING_INTERVAL_SECONDS = 4.0


class TypingController:
    """Manages typing indicator lifecycle for a single reply.

    Usage:
        async with TypingController(channel, target) as typing:
            # typing indicator is active
            result = await agent.run(...)
        # typing indicator is stopped on exit

    Or manually:
        controller = TypingController(channel, target)
        await controller.start()
        # ... do work ...
        await controller.stop()
    """

    def __init__(
        self,
        channel: Any,
        target: str,
        *,
        account_id: str = "",
        interval: float = TYPING_INTERVAL_SECONDS,
    ) -> None:
        self._channel = channel
        self._target = target
        self._account_id = account_id
        self._interval = interval
        self._task: asyncio.Task | None = None
        self._stopped = False

    async def start(self) -> None:
        """Start sending typing indicators at regular intervals."""
        typing_adapter = getattr(self._channel, "typing", None)
        if typing_adapter is None:
            return  # Channel doesn't support typing indicators

        self._stopped = False
        self._task = asyncio.create_task(
            self._typing_loop(typing_adapter),
            name=f"typing-{self._target}",
        )

    async def stop(self) -> None:
        """Stop the typing indicator."""
        self._stopped = True
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

        # Explicitly stop typing if the adapter supports it
        typing_adapter = getattr(self._channel, "typing", None)
        if typing_adapter is not None:
            try:
                await typing_adapter.stop_typing(
                    self._target, account_id=self._account_id,
                )
            except Exception:
                pass

    async def _typing_loop(self, typing_adapter: Any) -> None:
        """Periodically send typing indicator."""
        try:
            while not self._stopped:
                try:
                    await typing_adapter.send_typing(
                        self._target, account_id=self._account_id,
                    )
                except Exception as e:
                    log.debug("typing_send_error", target=self._target, error=str(e))
                await asyncio.sleep(self._interval)
        except asyncio.CancelledError:
            pass

    async def __aenter__(self) -> TypingController:
        await self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.stop()
