"""
Exec Approval Manager: Pending approval requests
=================================================

Manages the lifecycle of exec-approval requests:
1. Agent wants to run a command → create() a pending approval
2. Request is broadcast to connected UIs
3. User approves/denies → resolve() the pending approval
4. Agent receives the decision and proceeds or aborts

Reference: reference-repo/src/gateway/exec-approval-manager.ts (83 lines)
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from openclaw.infra.exec_approvals import ExecApprovalDecision
from openclaw.infra.logging_config import get_logger

log = get_logger("exec-approval-manager")


# =============================================================================
# DATA MODELS
# =============================================================================

@dataclass
class ExecApprovalRequestPayload:
    """Payload of an exec-approval request.

    Reference: ExecApprovalRequestPayload in exec-approval-manager.ts
    """
    command: str
    cwd: str | None = None
    host: str | None = None
    security: str | None = None
    ask: str | None = None
    agent_id: str | None = None
    resolved_path: str | None = None
    session_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "cwd": self.cwd,
            "host": self.host,
            "security": self.security,
            "ask": self.ask,
            "agentId": self.agent_id,
            "resolvedPath": self.resolved_path,
            "sessionKey": self.session_key,
        }


@dataclass
class ExecApprovalRecord:
    """A single approval request record.

    Reference: ExecApprovalRecord in exec-approval-manager.ts
    """
    id: str
    request: ExecApprovalRequestPayload
    created_at_ms: float
    expires_at_ms: float
    resolved_at_ms: float | None = None
    decision: ExecApprovalDecision | None = None
    resolved_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "request": self.request.to_dict(),
            "createdAtMs": self.created_at_ms,
            "expiresAtMs": self.expires_at_ms,
            "resolvedAtMs": self.resolved_at_ms,
            "decision": self.decision,
            "resolvedBy": self.resolved_by,
        }


# Internal pending entry (holds the asyncio Future)
@dataclass
class _PendingEntry:
    record: ExecApprovalRecord
    future: asyncio.Future[ExecApprovalDecision | None]
    timer_handle: asyncio.TimerHandle | None = None


# =============================================================================
# MANAGER
# =============================================================================

class ExecApprovalManager:
    """Manages pending exec-approval requests.

    Reference: ExecApprovalManager in exec-approval-manager.ts

    Usage:
        manager = ExecApprovalManager()

        # Agent requests approval
        record = manager.create(request_payload, timeout_ms=120_000)
        decision = await manager.wait_for_decision(record, timeout_ms=120_000)

        # User resolves
        manager.resolve(record.id, "allow-once", resolved_by="user@example.com")
    """

    def __init__(self) -> None:
        self._pending: dict[str, _PendingEntry] = {}

    def create(
        self,
        request: ExecApprovalRequestPayload,
        timeout_ms: float,
        explicit_id: str | None = None,
    ) -> ExecApprovalRecord:
        """Create a new pending approval record.

        Reference: create() in exec-approval-manager.ts
        """
        now = time.time() * 1000  # ms
        record_id = explicit_id.strip() if explicit_id and explicit_id.strip() else str(uuid.uuid4())

        record = ExecApprovalRecord(
            id=record_id,
            request=request,
            created_at_ms=now,
            expires_at_ms=now + timeout_ms,
        )
        return record

    async def wait_for_decision(
        self,
        record: ExecApprovalRecord,
        timeout_ms: float,
    ) -> ExecApprovalDecision | None:
        """Wait for a user decision on a pending approval.

        Returns the decision, or None if it timed out.

        Reference: waitForDecision() in exec-approval-manager.ts
        """
        loop = asyncio.get_running_loop()
        future: asyncio.Future[ExecApprovalDecision | None] = loop.create_future()

        def _on_timeout() -> None:
            if not future.done():
                self._pending.pop(record.id, None)
                future.set_result(None)

        timer_handle = loop.call_later(timeout_ms / 1000.0, _on_timeout)

        entry = _PendingEntry(
            record=record,
            future=future,
            timer_handle=timer_handle,
        )
        self._pending[record.id] = entry

        return await future

    def resolve(
        self,
        record_id: str,
        decision: ExecApprovalDecision,
        resolved_by: str | None = None,
    ) -> bool:
        """Resolve a pending approval with a user decision.

        Returns True if the approval was found and resolved, False otherwise.

        Reference: resolve() in exec-approval-manager.ts
        """
        entry = self._pending.pop(record_id, None)
        if entry is None:
            return False

        # Cancel timeout
        if entry.timer_handle:
            entry.timer_handle.cancel()

        # Update the record
        entry.record.resolved_at_ms = time.time() * 1000
        entry.record.decision = decision
        entry.record.resolved_by = resolved_by

        # Resolve the future
        if not entry.future.done():
            entry.future.set_result(decision)

        log.info(
            "approval_resolved",
            id=record_id,
            decision=decision,
            resolved_by=resolved_by,
        )
        return True

    def get_snapshot(self, record_id: str) -> ExecApprovalRecord | None:
        """Get the record for a pending approval (or None).

        Reference: getSnapshot() in exec-approval-manager.ts
        """
        entry = self._pending.get(record_id)
        return entry.record if entry else None

    @property
    def pending_count(self) -> int:
        """Number of approvals currently pending."""
        return len(self._pending)

    def list_pending(self) -> list[ExecApprovalRecord]:
        """List all pending approval records."""
        return [e.record for e in self._pending.values()]
