"""
Exec Approval Forwarder: Forward approval notifications to messaging channels
==============================================================================

Sends exec-approval requests and resolved notifications to configured
delivery targets (Slack, Discord, iMessage, etc.) so users on mobile/messaging
platforms can receive and respond to approval requests.

Reference: reference-repo/src/infra/exec-approval-forwarder.ts (353 lines)

KEY CONCEPTS:
- ForwardingMode: "session" | "targets" | "both"
    - session: forward to the channel where the current chat session lives
    - targets: forward to explicitly configured targets
    - both: forward to session channel AND configured targets
- ForwardTarget: { channel, to, accountId?, threadId? }
- ExecApprovalForwardingConfig: { enabled, mode, targets, agentFilter, sessionFilter }
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from openclaw.infra.logging_config import get_logger

log = get_logger("gateway/exec-approvals")


# =============================================================================
# TYPE DEFINITIONS
# =============================================================================

ForwardingMode = Literal["session", "targets", "both"]


@dataclass
class ExecApprovalForwardTarget:
    """A delivery target for exec-approval notifications."""
    channel: str
    to: str
    account_id: str | None = None
    thread_id: str | None = None
    source: str = "target"  # "session" | "target"

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"channel": self.channel, "to": self.to}
        if self.account_id:
            d["accountId"] = self.account_id
        if self.thread_id:
            d["threadId"] = self.thread_id
        return d


@dataclass
class ExecApprovalForwardingConfig:
    """Configuration for exec-approval forwarding.

    Reference: ExecApprovalForwardingConfig in types.approvals.ts
    """
    enabled: bool = False
    mode: ForwardingMode = "session"
    targets: list[ExecApprovalForwardTarget] = field(default_factory=list)
    agent_filter: list[str] = field(default_factory=list)
    session_filter: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> ExecApprovalForwardingConfig:
        if not d or not isinstance(d, dict):
            return cls()
        targets_raw = d.get("targets", [])
        targets = []
        for t in targets_raw:
            if isinstance(t, dict) and t.get("channel") and t.get("to"):
                targets.append(ExecApprovalForwardTarget(
                    channel=t["channel"],
                    to=t["to"],
                    account_id=t.get("accountId"),
                    thread_id=t.get("threadId"),
                ))
        return cls(
            enabled=bool(d.get("enabled", False)),
            mode=d.get("mode", "session"),
            targets=targets,
            agent_filter=d.get("agentFilter", []),
            session_filter=d.get("sessionFilter", []),
        )


@dataclass
class ExecApprovalRequest:
    """An exec-approval request payload for forwarding."""
    id: str
    request: dict[str, Any]
    created_at_ms: float
    expires_at_ms: float


@dataclass
class ExecApprovalResolved:
    """An exec-approval resolved payload for forwarding."""
    id: str
    decision: str
    resolved_by: str | None = None
    ts: float = 0.0


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

DEFAULT_MODE: ForwardingMode = "session"

# Deliverable message channels
DELIVERABLE_CHANNELS = {"imessage", "discord", "slack", "telegram", "web"}


def _normalize_mode(mode: str | None) -> ForwardingMode:
    """Normalize forwarding mode."""
    if mode in ("session", "targets", "both"):
        return mode  # type: ignore[return-value]
    return DEFAULT_MODE


def _match_session_filter(session_key: str, patterns: list[str]) -> bool:
    """Check if a session key matches any of the filter patterns.

    Reference: matchSessionFilter() in exec-approval-forwarder.ts
    """
    for pattern in patterns:
        try:
            if session_key.find(pattern) >= 0 or re.search(pattern, session_key):
                return True
        except re.error:
            if session_key.find(pattern) >= 0:
                return True
    return False


def _should_forward(
    config: ExecApprovalForwardingConfig | None,
    request: ExecApprovalRequest,
) -> bool:
    """Determine whether an approval request should be forwarded.

    Reference: shouldForward() in exec-approval-forwarder.ts
    """
    if not config or not config.enabled:
        return False

    # Agent filter
    if config.agent_filter:
        agent_id = request.request.get("agentId") or request.request.get("agent_id")
        if not agent_id:
            # Try to extract from session key
            session_key = request.request.get("sessionKey") or request.request.get("session_key")
            if session_key and ":" in session_key:
                agent_id = session_key.split(":")[0]
        if not agent_id:
            return False
        if agent_id not in config.agent_filter:
            return False

    # Session filter
    if config.session_filter:
        session_key = request.request.get("sessionKey") or request.request.get("session_key")
        if not session_key:
            return False
        if not _match_session_filter(session_key, config.session_filter):
            return False

    return True


def _build_target_key(target: ExecApprovalForwardTarget) -> str:
    """Build a deduplication key for a target."""
    channel = target.channel or ""
    to = target.to or ""
    account_id = target.account_id or ""
    thread_id = target.thread_id or ""
    return f"{channel}:{to}:{account_id}:{thread_id}"


def _is_deliverable_channel(channel: str) -> bool:
    """Check if a channel supports message delivery."""
    return channel.lower() in DELIVERABLE_CHANNELS


def _format_approval_command(command: str) -> tuple[bool, str]:
    """Format a command for display in a message.

    Returns (inline, text).

    Reference: formatApprovalCommand() in exec-approval-forwarder.ts
    """
    if "\n" not in command and "`" not in command:
        return True, f"`{command}`"

    fence = "```"
    while fence in command:
        fence += "`"
    return False, f"{fence}\n{command}\n{fence}"


def _build_request_message(request: ExecApprovalRequest, now_ms: float) -> str:
    """Build the notification message for an approval request.

    Reference: buildRequestMessage() in exec-approval-forwarder.ts
    """
    lines = ["🔒 Exec approval required", f"ID: {request.id}"]

    command_text = request.request.get("command", "")
    inline, formatted = _format_approval_command(command_text)
    if inline:
        lines.append(f"Command: {formatted}")
    else:
        lines.append("Command:")
        lines.append(formatted)

    cwd = request.request.get("cwd")
    if cwd:
        lines.append(f"CWD: {cwd}")

    host = request.request.get("host")
    if host:
        lines.append(f"Host: {host}")

    agent_id = request.request.get("agentId") or request.request.get("agent_id")
    if agent_id:
        lines.append(f"Agent: {agent_id}")

    security = request.request.get("security")
    if security:
        lines.append(f"Security: {security}")

    ask = request.request.get("ask")
    if ask:
        lines.append(f"Ask: {ask}")

    expires_in = max(0, round((request.expires_at_ms - now_ms) / 1000))
    lines.append(f"Expires in: {expires_in}s")
    lines.append("Reply with: /approve <id> allow-once|allow-always|deny")

    return "\n".join(lines)


def _decision_label(decision: str) -> str:
    """Human-readable label for a decision.

    Reference: decisionLabel() in exec-approval-forwarder.ts
    """
    if decision == "allow-once":
        return "allowed once"
    if decision == "allow-always":
        return "allowed always"
    return "denied"


def _build_resolved_message(resolved: ExecApprovalResolved) -> str:
    """Build the notification message for a resolved approval.

    Reference: buildResolvedMessage() in exec-approval-forwarder.ts
    """
    base = f"✅ Exec approval {_decision_label(resolved.decision)}."
    by = f" Resolved by {resolved.resolved_by}." if resolved.resolved_by else ""
    return f"{base}{by} ID: {resolved.id}"


def _build_expired_message(request: ExecApprovalRequest) -> str:
    """Build the notification message for an expired approval.

    Reference: buildExpiredMessage() in exec-approval-forwarder.ts
    """
    return f"⏱️ Exec approval expired. ID: {request.id}"


# =============================================================================
# FORWARDER
# =============================================================================

@dataclass
class _PendingApproval:
    """Internal tracking for a pending approval."""
    request: ExecApprovalRequest
    targets: list[ExecApprovalForwardTarget]
    timeout_handle: asyncio.TimerHandle | None = None


DeliverFn = Callable[..., Any]


class ExecApprovalForwarder:
    """Forwards exec-approval requests/resolved events to messaging channels.

    Reference: createExecApprovalForwarder() in exec-approval-forwarder.ts

    Usage:
        forwarder = ExecApprovalForwarder(get_config=load_config)
        await forwarder.handle_requested(request)
        await forwarder.handle_resolved(resolved)
        forwarder.stop()
    """

    def __init__(
        self,
        get_config: Callable[[], Any] | None = None,
        deliver: DeliverFn | None = None,
        now_ms: Callable[[], float] | None = None,
    ) -> None:
        self._get_config = get_config or self._default_get_config
        self._deliver = deliver or self._default_deliver
        self._now_ms = now_ms or (lambda: time.time() * 1000)
        self._pending: dict[str, _PendingApproval] = {}

    @staticmethod
    def _default_get_config() -> dict[str, Any]:
        """Default config loader."""
        try:
            from openclaw.config.loader import load_config
            config = load_config()
            return config.model_dump(by_alias=True) if hasattr(config, 'model_dump') else {}
        except Exception:
            return {}

    @staticmethod
    async def _default_deliver(**kwargs: Any) -> None:
        """Default deliver function (logs only; real delivery needs channel integration)."""
        log.info("exec_approval_forward_deliver", **kwargs)

    def _resolve_forwarding_config(self) -> ExecApprovalForwardingConfig | None:
        """Get the forwarding config from the main config."""
        try:
            cfg = self._get_config()
            if isinstance(cfg, dict):
                approvals = cfg.get("approvals", {})
                exec_config = approvals.get("exec") if isinstance(approvals, dict) else None
            elif hasattr(cfg, 'approvals'):
                approvals = cfg.approvals
                exec_config = getattr(approvals, 'exec', None) if approvals else None
            else:
                exec_config = None

            if exec_config:
                if isinstance(exec_config, dict):
                    return ExecApprovalForwardingConfig.from_dict(exec_config)
                return exec_config
        except Exception:
            pass
        return None

    def _resolve_targets(
        self,
        config: ExecApprovalForwardingConfig,
        request: ExecApprovalRequest,
    ) -> list[ExecApprovalForwardTarget]:
        """Resolve delivery targets based on mode.

        Reference: handleRequested() target resolution in exec-approval-forwarder.ts
        """
        mode = _normalize_mode(config.mode)
        targets: list[ExecApprovalForwardTarget] = []
        seen: set[str] = set()

        # Session mode: resolve from session's channel
        if mode in ("session", "both"):
            session_target = self._resolve_session_target(request)
            if session_target:
                key = _build_target_key(session_target)
                if key not in seen:
                    seen.add(key)
                    session_target.source = "session"
                    targets.append(session_target)

        # Targets mode: use explicitly configured targets
        if mode in ("targets", "both"):
            for target in config.targets:
                key = _build_target_key(target)
                if key not in seen:
                    seen.add(key)
                    target.source = "target"
                    targets.append(target)

        return targets

    def _resolve_session_target(
        self, request: ExecApprovalRequest
    ) -> ExecApprovalForwardTarget | None:
        """Resolve a delivery target from the session's channel.

        Reference: defaultResolveSessionTarget() in exec-approval-forwarder.ts
        """
        session_key = (
            request.request.get("sessionKey")
            or request.request.get("session_key", "")
        )
        if not session_key or not session_key.strip():
            return None

        # Try to find the session's channel from the session store
        try:
            from openclaw.session.store import get_session_store
            store = get_session_store()
            entry = store.get(session_key)
            if entry:
                channel = getattr(entry, 'channel', None) or entry.get('channel', '') if isinstance(entry, dict) else ''
                to = getattr(entry, 'to', None) or entry.get('to', '') if isinstance(entry, dict) else ''
                if channel and to and _is_deliverable_channel(channel):
                    return ExecApprovalForwardTarget(
                        channel=channel,
                        to=to,
                        account_id=getattr(entry, 'account_id', None) or (entry.get('accountId') if isinstance(entry, dict) else None),
                        thread_id=getattr(entry, 'thread_id', None) or (entry.get('threadId') if isinstance(entry, dict) else None),
                    )
        except Exception:
            pass

        return None

    async def _deliver_to_targets(
        self,
        targets: list[ExecApprovalForwardTarget],
        text: str,
        should_send: Callable[[], bool] | None = None,
    ) -> None:
        """Deliver a message to all targets.

        Reference: deliverToTargets() in exec-approval-forwarder.ts
        """
        for target in targets:
            if should_send and not should_send():
                return
            if not _is_deliverable_channel(target.channel):
                continue
            try:
                await self._deliver(
                    channel=target.channel,
                    to=target.to,
                    account_id=target.account_id,
                    thread_id=target.thread_id,
                    text=text,
                )
            except Exception as exc:
                log.error(
                    f"exec approvals: failed to deliver to {target.channel}:{target.to}: {exc}"
                )

    async def handle_requested(self, request: ExecApprovalRequest) -> None:
        """Handle a new exec-approval request — forward to configured channels.

        Reference: handleRequested() in exec-approval-forwarder.ts
        """
        config = self._resolve_forwarding_config()
        if not _should_forward(config, request):
            return

        assert config is not None  # satisfied by _should_forward check
        targets = self._resolve_targets(config, request)
        if not targets:
            return

        now = self._now_ms()
        expires_in_ms = max(0, request.expires_at_ms - now)

        # Set up timeout for expiration
        loop = asyncio.get_running_loop()

        def _on_expired() -> None:
            entry = self._pending.pop(request.id, None)
            if not entry:
                return
            expired_text = _build_expired_message(request)
            asyncio.create_task(
                self._deliver_to_targets(entry.targets, expired_text)
            )

        timeout_handle = loop.call_later(expires_in_ms / 1000.0, _on_expired)

        pending_entry = _PendingApproval(
            request=request,
            targets=targets,
            timeout_handle=timeout_handle,
        )
        self._pending[request.id] = pending_entry

        # Deliver the request message
        text = _build_request_message(request, now)
        await self._deliver_to_targets(
            targets,
            text,
            should_send=lambda: self._pending.get(request.id) is pending_entry,
        )

    async def handle_resolved(self, resolved: ExecApprovalResolved) -> None:
        """Handle a resolved exec-approval — notify channels.

        Reference: handleResolved() in exec-approval-forwarder.ts
        """
        entry = self._pending.pop(resolved.id, None)
        if not entry:
            return

        if entry.timeout_handle:
            entry.timeout_handle.cancel()

        text = _build_resolved_message(resolved)
        await self._deliver_to_targets(entry.targets, text)

    def stop(self) -> None:
        """Stop the forwarder and cancel all pending timeouts.

        Reference: stop() in exec-approval-forwarder.ts
        """
        for entry in self._pending.values():
            if entry.timeout_handle:
                entry.timeout_handle.cancel()
        self._pending.clear()

    @property
    def pending_count(self) -> int:
        """Number of pending approvals being forwarded."""
        return len(self._pending)


# =============================================================================
# CONVENIENCE
# =============================================================================

def should_forward_exec_approval(
    config: ExecApprovalForwardingConfig | None,
    request: ExecApprovalRequest,
) -> bool:
    """Check if an exec-approval request should be forwarded.

    Reference: shouldForwardExecApproval() in exec-approval-forwarder.ts
    """
    return _should_forward(config, request)
