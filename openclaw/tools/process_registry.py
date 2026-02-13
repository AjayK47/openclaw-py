"""Process registry — in-memory tracking of running and finished exec sessions.

Reference: bash-process-registry.ts (309 lines)

Manages all background process sessions: output buffering, exit tracking,
TTL-based cleanup (sweeper), and session lifecycle.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import signal
import string
import time
from dataclasses import dataclass, field
from typing import Any, Literal

log = logging.getLogger(__name__)


# =============================================================================
# CONSTANTS
# =============================================================================

DEFAULT_JOB_TTL_S = 30 * 60          # 30 minutes
MIN_JOB_TTL_S = 60                    # 1 minute
MAX_JOB_TTL_S = 3 * 60 * 60          # 3 hours
DEFAULT_PENDING_OUTPUT_CHARS = 30_000
DEFAULT_MAX_OUTPUT_CHARS = 200_000
DEFAULT_TAIL_CHARS = 2000
SLUG_LENGTH = 8
SLUG_ALPHABET = string.ascii_lowercase + string.digits

ProcessStatus = Literal["running", "completed", "failed", "killed"]


# =============================================================================
# DATA CLASSES
# =============================================================================

@dataclass
class ProcessSession:
    """A running process session.

    Reference: ProcessSession interface in bash-process-registry.ts
    """
    id: str
    command: str
    scope_key: str | None = None
    session_key: str | None = None
    notify_on_exit: bool = False
    exit_notified: bool = False

    # asyncio subprocess handle
    process: asyncio.subprocess.Process | None = None
    pid: int | None = None
    started_at: float = field(default_factory=time.time)
    cwd: str | None = None

    # Output management
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS
    pending_max_output_chars: int = DEFAULT_PENDING_OUTPUT_CHARS
    total_output_chars: int = 0
    pending_stdout: list[str] = field(default_factory=list)
    pending_stderr: list[str] = field(default_factory=list)
    pending_stdout_chars: int = 0
    pending_stderr_chars: int = 0
    aggregated: str = ""
    tail: str = ""

    # Exit state
    exit_code: int | None = None
    exit_signal: int | str | None = None
    exited: bool = False
    truncated: bool = False
    backgrounded: bool = False


@dataclass
class FinishedSession:
    """A completed/failed process session preserved for later query.

    Reference: FinishedSession interface in bash-process-registry.ts
    """
    id: str
    command: str
    scope_key: str | None = None
    started_at: float = 0.0
    ended_at: float = 0.0
    cwd: str | None = None
    status: ProcessStatus = "completed"
    exit_code: int | None = None
    exit_signal: int | str | None = None
    aggregated: str = ""
    tail: str = ""
    truncated: bool = False
    total_output_chars: int = 0


# =============================================================================
# PROCESS REGISTRY — singleton in-memory store
# =============================================================================

class ProcessRegistry:
    """Manages all running and recently-finished process sessions.

    Reference: runningSessions + finishedSessions maps in bash-process-registry.ts
    """

    def __init__(self) -> None:
        self._running: dict[str, ProcessSession] = {}
        self._finished: dict[str, FinishedSession] = {}
        self._sweeper_task: asyncio.Task[None] | None = None
        self._job_ttl_s: float = DEFAULT_JOB_TTL_S

    # =========================================================================
    # SLUG GENERATION
    # =========================================================================

    def _is_id_taken(self, session_id: str) -> bool:
        return session_id in self._running or session_id in self._finished

    def create_session_slug(self) -> str:
        """Generate a unique short session slug.

        Reference: createSessionSlug() in bash-process-registry.ts
        """
        for _ in range(100):
            slug = "".join(secrets.choice(SLUG_ALPHABET) for _ in range(SLUG_LENGTH))
            if not self._is_id_taken(slug):
                return slug
        # Fallback: use longer slug
        return secrets.token_hex(8)

    # =========================================================================
    # SESSION CRUD
    # =========================================================================

    def add_session(self, session: ProcessSession) -> None:
        """Register a new running session."""
        self._running[session.id] = session
        self._ensure_sweeper()

    def get_session(self, session_id: str) -> ProcessSession | None:
        """Get a running session by ID."""
        return self._running.get(session_id)

    def get_finished_session(self, session_id: str) -> FinishedSession | None:
        """Get a finished session by ID."""
        return self._finished.get(session_id)

    def delete_session(self, session_id: str) -> None:
        """Remove a session from both running and finished."""
        self._running.pop(session_id, None)
        self._finished.pop(session_id, None)

    # =========================================================================
    # OUTPUT MANAGEMENT — Reference: appendOutput() in bash-process-registry.ts
    # =========================================================================

    def append_output(
        self,
        session: ProcessSession,
        stream: Literal["stdout", "stderr"],
        chunk: str,
    ) -> None:
        """Append output to a session, managing caps and truncation."""
        buffer = session.pending_stdout if stream == "stdout" else session.pending_stderr
        buffer_chars = (
            session.pending_stdout_chars if stream == "stdout"
            else session.pending_stderr_chars
        )

        pending_cap = min(
            session.pending_max_output_chars,
            session.max_output_chars,
        )

        buffer.append(chunk)
        pending_chars = buffer_chars + len(chunk)

        if pending_chars > pending_cap:
            session.truncated = True
            pending_chars = self._cap_pending_buffer(buffer, pending_chars, pending_cap)

        if stream == "stdout":
            session.pending_stdout_chars = pending_chars
        else:
            session.pending_stderr_chars = pending_chars

        session.total_output_chars += len(chunk)

        aggregated = self._trim_with_cap(
            session.aggregated + chunk,
            session.max_output_chars,
        )
        session.truncated = (
            session.truncated
            or len(aggregated) < len(session.aggregated) + len(chunk)
        )
        session.aggregated = aggregated
        session.tail = tail_text(session.aggregated, DEFAULT_TAIL_CHARS)

    def drain_session(self, session: ProcessSession) -> tuple[str, str]:
        """Drain pending stdout and stderr buffers.

        Returns (stdout, stderr).
        Reference: drainSession() in bash-process-registry.ts
        """
        stdout = "".join(session.pending_stdout)
        stderr = "".join(session.pending_stderr)
        session.pending_stdout = []
        session.pending_stderr = []
        session.pending_stdout_chars = 0
        session.pending_stderr_chars = 0
        return stdout, stderr

    # =========================================================================
    # EXIT MANAGEMENT
    # =========================================================================

    def mark_exited(
        self,
        session: ProcessSession,
        exit_code: int | None,
        exit_signal: int | str | None,
        status: ProcessStatus,
    ) -> None:
        """Mark a running session as exited and move to finished.

        Reference: markExited() in bash-process-registry.ts
        """
        session.exited = True
        session.exit_code = exit_code
        session.exit_signal = exit_signal
        session.tail = tail_text(session.aggregated, DEFAULT_TAIL_CHARS)
        self._move_to_finished(session, status)

    def mark_backgrounded(self, session: ProcessSession) -> None:
        """Mark a session as backgrounded.

        Reference: markBackgrounded() in bash-process-registry.ts
        """
        session.backgrounded = True

    # =========================================================================
    # LISTING
    # =========================================================================

    def list_running_sessions(self) -> list[ProcessSession]:
        """List all backgrounded running sessions.

        Reference: listRunningSessions() in bash-process-registry.ts
        """
        return [s for s in self._running.values() if s.backgrounded]

    def list_finished_sessions(self) -> list[FinishedSession]:
        """List all finished sessions."""
        return list(self._finished.values())

    def clear_finished(self) -> None:
        """Clear all finished sessions."""
        self._finished.clear()

    def reset_for_tests(self) -> None:
        """Reset all state for testing."""
        self._running.clear()
        self._finished.clear()
        self._stop_sweeper()

    # =========================================================================
    # TTL AND SWEEPER
    # =========================================================================

    @property
    def job_ttl_s(self) -> float:
        return self._job_ttl_s

    @job_ttl_s.setter
    def job_ttl_s(self, value: float) -> None:
        clamped = max(MIN_JOB_TTL_S, min(value, MAX_JOB_TTL_S))
        self._job_ttl_s = clamped
        self._stop_sweeper()
        self._ensure_sweeper()

    def _prune_finished(self) -> None:
        """Remove finished sessions older than TTL."""
        cutoff = time.time() - self._job_ttl_s
        expired = [
            sid for sid, session in self._finished.items()
            if session.ended_at < cutoff
        ]
        for sid in expired:
            del self._finished[sid]

    def _ensure_sweeper(self) -> None:
        """Start the background sweeper task if not running."""
        if self._sweeper_task is not None:
            return
        try:
            loop = asyncio.get_running_loop()
            interval = max(30.0, self._job_ttl_s / 6)
            self._sweeper_task = loop.create_task(self._sweeper_loop(interval))
        except RuntimeError:
            # No running event loop — skip sweeper (e.g. in tests)
            pass

    async def _sweeper_loop(self, interval: float) -> None:
        """Periodically prune finished sessions."""
        try:
            while True:
                await asyncio.sleep(interval)
                self._prune_finished()
        except asyncio.CancelledError:
            pass

    def _stop_sweeper(self) -> None:
        if self._sweeper_task is not None:
            self._sweeper_task.cancel()
            self._sweeper_task = None

    # =========================================================================
    # PRIVATE HELPERS
    # =========================================================================

    def _move_to_finished(self, session: ProcessSession, status: ProcessStatus) -> None:
        """Move a session from running to finished.

        Reference: moveToFinished() in bash-process-registry.ts
        """
        self._running.pop(session.id, None)

        # Clean up subprocess
        if session.process and session.process.returncode is None:
            try:
                session.process.kill()
            except ProcessLookupError:
                pass

        if not session.backgrounded:
            return

        self._finished[session.id] = FinishedSession(
            id=session.id,
            command=session.command,
            scope_key=session.scope_key,
            started_at=session.started_at,
            ended_at=time.time(),
            cwd=session.cwd,
            status=status,
            exit_code=session.exit_code,
            exit_signal=session.exit_signal,
            aggregated=session.aggregated,
            tail=session.tail,
            truncated=session.truncated,
            total_output_chars=session.total_output_chars,
        )

    @staticmethod
    def _cap_pending_buffer(buffer: list[str], pending_chars: int, cap: int) -> int:
        """Cap the pending output buffer to a maximum size.

        Reference: capPendingBuffer() in bash-process-registry.ts
        """
        if pending_chars <= cap:
            return pending_chars

        last = buffer[-1] if buffer else None
        if last and len(last) >= cap:
            buffer.clear()
            buffer.append(last[len(last) - cap:])
            return cap

        while buffer and pending_chars - len(buffer[0]) >= cap:
            pending_chars -= len(buffer[0])
            buffer.pop(0)

        if buffer and pending_chars > cap:
            overflow = pending_chars - cap
            buffer[0] = buffer[0][overflow:]
            pending_chars = cap

        return pending_chars

    @staticmethod
    def _trim_with_cap(text: str, max_chars: int) -> str:
        """Trim text from the front to stay within max_chars.

        Reference: trimWithCap() in bash-process-registry.ts
        """
        if len(text) <= max_chars:
            return text
        return text[len(text) - max_chars:]


# =============================================================================
# MODULE-LEVEL HELPERS
# =============================================================================

def tail_text(text: str, max_chars: int = DEFAULT_TAIL_CHARS) -> str:
    """Return the last max_chars of text.

    Reference: tail() in bash-process-registry.ts
    """
    if len(text) <= max_chars:
        return text
    return text[len(text) - max_chars:]


def truncate_middle(text: str, max_chars: int) -> str:
    """Truncate text in the middle, keeping the start and end.

    Reference: truncateMiddle() in bash-tools.shared.ts
    """
    if len(text) <= max_chars:
        return text
    half = (max_chars - 3) // 2
    return f"{text[:half]}...{text[-half:]}"


def derive_session_name(command: str) -> str | None:
    """Derive a human-readable session name from a command string.

    Reference: deriveSessionName() in bash-tools.shared.ts
    """
    tokens = _tokenize_command(command)
    if not tokens:
        return None

    verb = tokens[0]
    target = next((t for t in tokens[1:] if not t.startswith("-")), None)
    if target is None:
        target = tokens[1] if len(tokens) > 1 else None

    if target is None:
        return verb

    cleaned = truncate_middle(_strip_quotes(target), 48)
    return f"{_strip_quotes(verb)} {cleaned}"


def slice_log_lines(
    text: str,
    offset: int | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Slice log output by lines with offset/limit support.

    Reference: sliceLogLines() in bash-tools.shared.ts
    """
    if not text:
        return {"slice": "", "total_lines": 0, "total_chars": 0}

    normalized = text.replace("\r\n", "\n")
    lines = normalized.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    total_lines = len(lines)
    total_chars = len(text)

    start = max(0, int(offset)) if isinstance(offset, (int, float)) else 0

    if limit is not None and offset is None:
        tail_count = max(0, int(limit))
        start = max(total_lines - tail_count, 0)

    end = start + max(0, int(limit)) if isinstance(limit, (int, float)) else None

    sliced = lines[start:end]
    return {
        "slice": "\n".join(sliced),
        "total_lines": total_lines,
        "total_chars": total_chars,
    }


def _tokenize_command(command: str) -> list[str]:
    """Tokenize a shell command string."""
    import shlex
    try:
        return shlex.split(command)
    except ValueError:
        # Fallback for malformed strings
        return command.split()


def _strip_quotes(value: str) -> str:
    """Strip surrounding quotes from a string."""
    trimmed = value.strip()
    if (
        (trimmed.startswith('"') and trimmed.endswith('"'))
        or (trimmed.startswith("'") and trimmed.endswith("'"))
    ):
        return trimmed[1:-1]
    return trimmed


# =============================================================================
# GLOBAL REGISTRY INSTANCE
# =============================================================================

# Singleton instance used by all tools
_registry = ProcessRegistry()


def get_process_registry() -> ProcessRegistry:
    """Get the global process registry singleton."""
    return _registry
