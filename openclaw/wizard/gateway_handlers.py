"""
Wizard: Gateway WebSocket Handlers
====================================

Implements the wizard.start / wizard.next / wizard.cancel / wizard.status
RPC methods for driving the onboarding wizard via the WebSocket protocol.

Only one wizard session can run at a time per gateway instance.

Reference:
    reference-repo/src/gateway/server-methods/wizard.ts
    reference-repo/src/gateway/server-wizard-sessions.ts
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

from openclaw.wizard.session import WizardSession
from openclaw.wizard.types import WizardSessionStatus, WizardStep, WizardStepOption
from openclaw.wizard.onboarding import run_onboarding_wizard


@dataclass
class WizardStartParams:
    """Parameters for wizard.start."""
    mode: str | None = None          # "quickstart" or "advanced"
    workspace: str | None = None     # Override workspace dir


@dataclass
class WizardNextParams:
    """Parameters for wizard.next."""
    session_id: str = ""
    answer: dict[str, Any] | None = None  # {"stepId": ..., "value": ...}


@dataclass
class WizardCancelParams:
    """Parameters for wizard.cancel."""
    session_id: str = ""


@dataclass
class WizardStatusParams:
    """Parameters for wizard.status."""
    session_id: str = ""


class WizardManager:
    """Manages wizard sessions for the gateway.

    Ensures only one wizard runs at a time. Provides methods
    that map directly to the RPC protocol.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, WizardSession] = {}

    def find_running(self) -> WizardSession | None:
        """Find a currently running wizard session."""
        for session in self._sessions.values():
            if session.is_running:
                return session
        return None

    async def handle_start(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Handle wizard.start — create and start a new wizard session.

        Returns:
            {"sessionId": ..., "done": bool, "step": {...}, "status": ...}
        """
        # Check if one is already running
        running = self.find_running()
        if running:
            return {
                "error": "wizard already running",
                "sessionId": running.session_id,
            }

        # Create session
        session = WizardSession()
        self._sessions[session.session_id] = session

        # Start the wizard runner
        session.start(run_onboarding_wizard)

        # Give the runner a moment to produce the first step
        import asyncio
        await asyncio.sleep(0.05)

        result = session.next()
        return _serialize_result(session.session_id, result)

    async def handle_next(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle wizard.next — submit an answer and get the next step.

        Params:
            sessionId: The session ID
            answer: {"stepId": ..., "value": ...} (optional)
        """
        session_id = params.get("sessionId", "")
        session = self._sessions.get(session_id)

        if not session:
            return {"error": f"wizard session not found: {session_id}"}

        # Submit answer if provided
        answer = params.get("answer")
        if answer and isinstance(answer, dict):
            step_id = answer.get("stepId", "")
            value = answer.get("value")
            try:
                session.answer(step_id, value)
            except (ValueError, RuntimeError) as exc:
                return {"error": str(exc)}

        # Give the runner a moment to produce the next step
        import asyncio
        await asyncio.sleep(0.05)

        result = session.next()
        return _serialize_result(session.session_id, result)

    async def handle_cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle wizard.cancel — cancel a running wizard."""
        session_id = params.get("sessionId", "")
        session = self._sessions.get(session_id)

        if not session:
            return {"error": f"wizard session not found: {session_id}"}

        session.cancel()
        return {
            "sessionId": session_id,
            "status": session.status.value,
        }

    async def handle_status(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle wizard.status — get current wizard status."""
        session_id = params.get("sessionId", "")
        session = self._sessions.get(session_id)

        if not session:
            return {"error": f"wizard session not found: {session_id}"}

        result = session.get_status()
        return _serialize_result(session.session_id, result)

    def cleanup_finished(self) -> int:
        """Remove finished sessions. Returns count of removed sessions."""
        finished = [
            sid for sid, s in self._sessions.items()
            if not s.is_running
        ]
        for sid in finished:
            del self._sessions[sid]
        return len(finished)


# =============================================================================
# SERIALIZATION
# =============================================================================

def _serialize_step(step: WizardStep) -> dict[str, Any]:
    """Serialize a WizardStep for JSON transport."""
    result: dict[str, Any] = {
        "id": step.id,
        "type": step.type,
    }
    if step.title:
        result["title"] = step.title
    if step.message:
        result["message"] = step.message
    if step.options:
        result["options"] = [
            {"value": o.value, "label": o.label, **({"hint": o.hint} if o.hint else {})}
            for o in step.options
        ]
    if step.initial_value is not None:
        result["initialValue"] = step.initial_value
    if step.placeholder:
        result["placeholder"] = step.placeholder
    if step.sensitive:
        result["sensitive"] = step.sensitive
    if step.executor:
        result["executor"] = step.executor
    return result


def _serialize_result(session_id: str, result: Any) -> dict[str, Any]:
    """Serialize a WizardNextResult for JSON transport."""
    from openclaw.wizard.types import WizardNextResult
    if not isinstance(result, WizardNextResult):
        return {"sessionId": session_id, "error": "invalid result"}

    data: dict[str, Any] = {
        "sessionId": session_id,
        "done": result.done,
        "status": result.status.value,
    }
    if result.step:
        data["step"] = _serialize_step(result.step)
    if result.error:
        data["error"] = result.error
    return data
