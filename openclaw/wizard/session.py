"""
Wizard: Session Engine
=======================

The WizardSession is a coroutine-based state machine that decouples
wizard logic from rendering. It works like this:

1. A runner function (e.g., run_onboarding_wizard) runs in a background task,
   calling prompter methods (select, text, confirm, etc.)
2. Each prompter call pushes a WizardStep and waits for an answer
3. The client (CLI or Web UI) gets the pending step via next()
4. The client provides an answer via answer()
5. The runner resumes, processes the answer, and produces the next step

This design allows the same wizard flow to work in:
- Terminal (CLI) — using Rich/Typer prompts
- Web UI — via Gateway WebSocket protocol (wizard.start/next/cancel)

Reference:
    reference-repo/src/wizard/session.ts
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Callable, Awaitable

from openclaw.wizard.types import (
    WizardCancelledError,
    WizardNextResult,
    WizardSessionStatus,
    WizardStep,
    WizardStepOption,
)


class WizardSession:
    """A stateful wizard session that coordinates step-by-step flows.

    The session acts as a bridge between the wizard runner (produces steps)
    and the client (renders steps and collects answers).
    """

    def __init__(self, session_id: str | None = None) -> None:
        self.session_id = session_id or str(uuid.uuid4())
        self.status = WizardSessionStatus.RUNNING
        self.error: str | None = None

        # Current pending step (waiting for answer)
        self._pending_step: WizardStep | None = None
        self._pending_future: asyncio.Future[Any] | None = None

        # Results collected from all steps
        self.results: dict[str, Any] = {}

        # The runner task
        self._runner_task: asyncio.Task[None] | None = None

    # =========================================================================
    # CLIENT-FACING API (called by CLI or WebSocket handler)
    # =========================================================================

    def get_status(self) -> WizardNextResult:
        """Get the current status without advancing."""
        return WizardNextResult(
            done=self.status in (WizardSessionStatus.DONE, WizardSessionStatus.CANCELLED, WizardSessionStatus.ERROR),
            step=self._pending_step,
            status=self.status,
            error=self.error,
        )

    def next(self) -> WizardNextResult:
        """Get the current pending step.

        Returns the next step the client should render.
        """
        if self.status != WizardSessionStatus.RUNNING:
            return WizardNextResult(
                done=True,
                status=self.status,
                error=self.error,
            )

        return WizardNextResult(
            done=False,
            step=self._pending_step,
            status=self.status,
        )

    def answer(self, step_id: str, value: Any) -> None:
        """Provide an answer for the current pending step.

        Args:
            step_id: Must match the pending step's ID
            value: The user's answer
        """
        if not self._pending_step or self._pending_step.id != step_id:
            raise ValueError(
                f"No pending step with id={step_id!r}. "
                f"Current pending: {self._pending_step.id if self._pending_step else 'none'}"
            )

        if not self._pending_future or self._pending_future.done():
            raise RuntimeError("No pending future for this step")

        # Store result and resolve the future
        self.results[step_id] = value
        self._pending_future.set_result(value)
        self._pending_step = None
        self._pending_future = None

    def cancel(self) -> None:
        """Cancel the wizard session."""
        self.status = WizardSessionStatus.CANCELLED

        if self._pending_future and not self._pending_future.done():
            self._pending_future.set_exception(
                WizardCancelledError("wizard cancelled by user")
            )

        if self._runner_task and not self._runner_task.done():
            self._runner_task.cancel()

        self._pending_step = None
        self._pending_future = None

    # =========================================================================
    # RUNNER-FACING API (called by the wizard flow function)
    # =========================================================================

    async def await_answer(self, step: WizardStep) -> Any:
        """Push a step and wait for the client to answer.

        This is called by the wizard runner. It:
        1. Sets the pending step
        2. Creates a future for the answer
        3. Awaits the future (blocks the runner until client answers)
        """
        if self.status != WizardSessionStatus.RUNNING:
            raise WizardCancelledError("session is not running")

        loop = asyncio.get_event_loop()
        future: asyncio.Future[Any] = loop.create_future()

        self._pending_step = step
        self._pending_future = future

        try:
            result = await future
            return result
        except asyncio.CancelledError:
            raise WizardCancelledError("wizard cancelled")

    async def show_note(self, step_id: str, title: str | None, message: str) -> None:
        """Show a note step (informational, no answer needed).

        For CLI: displayed immediately. For WebSocket: sent as a step
        that the client acknowledges.
        """
        step = WizardStep(
            id=step_id,
            type="note",
            title=title,
            message=message,
        )
        await self.await_answer(step)

    async def select(
        self,
        step_id: str,
        message: str,
        options: list[WizardStepOption],
        *,
        title: str | None = None,
        initial_value: Any = None,
    ) -> Any:
        """Show a select step and return the chosen value."""
        step = WizardStep(
            id=step_id,
            type="select",
            title=title,
            message=message,
            options=options,
            initial_value=initial_value,
        )
        return await self.await_answer(step)

    async def text(
        self,
        step_id: str,
        message: str,
        *,
        title: str | None = None,
        placeholder: str | None = None,
        initial_value: str | None = None,
        sensitive: bool = False,
    ) -> str:
        """Show a text input step and return the entered value."""
        step = WizardStep(
            id=step_id,
            type="text",
            title=title,
            message=message,
            placeholder=placeholder,
            initial_value=initial_value,
            sensitive=sensitive,
        )
        return await self.await_answer(step)

    async def confirm(
        self,
        step_id: str,
        message: str,
        *,
        title: str | None = None,
        initial_value: bool = False,
    ) -> bool:
        """Show a confirm step and return True/False."""
        step = WizardStep(
            id=step_id,
            type="confirm",
            title=title,
            message=message,
            initial_value=initial_value,
        )
        return await self.await_answer(step)

    async def multiselect(
        self,
        step_id: str,
        message: str,
        options: list[WizardStepOption],
        *,
        title: str | None = None,
    ) -> list[Any]:
        """Show a multiselect step and return selected values."""
        step = WizardStep(
            id=step_id,
            type="multiselect",
            title=title,
            message=message,
            options=options,
        )
        return await self.await_answer(step)

    # =========================================================================
    # LIFECYCLE
    # =========================================================================

    def start(
        self,
        runner: Callable[["WizardSession"], Awaitable[None]],
    ) -> None:
        """Start the wizard with the given runner function.

        The runner is an async function that calls session methods
        (select, text, confirm, etc.) to drive the wizard flow.
        """
        async def _run() -> None:
            try:
                await runner(self)
                self.status = WizardSessionStatus.DONE
            except WizardCancelledError:
                self.status = WizardSessionStatus.CANCELLED
            except Exception as exc:
                self.status = WizardSessionStatus.ERROR
                self.error = str(exc)

        self._runner_task = asyncio.ensure_future(_run())

    @property
    def is_running(self) -> bool:
        """Check if the session is still active."""
        return self.status == WizardSessionStatus.RUNNING
