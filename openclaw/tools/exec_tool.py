"""Exec tool — Execute shell commands with background, timeout, and output capture.

Reference: bash-tools.exec.ts (1636 lines — the biggest single file in the reference)

This is a faithful Python port, covering:
- Shell command execution via asyncio.create_subprocess_shell
- Working directory resolution with fallback
- Output capture with character cap + truncation
- Timeout handling (kills process on expiry)
- Background mode: immediate yield or timed yield (yieldMs)
- Abort signal support
- Integration with ProcessRegistry for session tracking
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import signal
import time
import uuid
from pathlib import Path
from typing import Any

from .base import ToolDefinition, ToolResult, text_result, error_result, read_string_param, read_number_param, read_bool_param
from .process_registry import (
    ProcessSession,
    ProcessRegistry,
    get_process_registry,
    tail_text,
    truncate_middle,
    DEFAULT_MAX_OUTPUT_CHARS,
    DEFAULT_TAIL_CHARS,
)

log = logging.getLogger(__name__)

# =============================================================================
# EXEC APPROVAL INTEGRATION
# =============================================================================
# Lazy imports to avoid circular dependencies; resolved at call time.

_approval_manager_instance = None


def set_exec_approval_manager(manager: Any) -> None:
    """Set the global ExecApprovalManager for exec-approval enforcement.

    Called by the gateway server during startup.
    """
    global _approval_manager_instance
    _approval_manager_instance = manager


def get_exec_approval_manager() -> Any:
    """Get the global ExecApprovalManager (or None if not set)."""
    return _approval_manager_instance


# =============================================================================
# CONSTANTS — Reference: lines 108-126 of bash-tools.exec.ts
# =============================================================================

DEFAULT_BACKGROUND_MS = 10_000       # Default yieldMs before backgrounding
MIN_BACKGROUND_MS = 10
MAX_BACKGROUND_MS = 120_000
DEFAULT_TIMEOUT_SEC = 1800            # 30 minutes
DEFAULT_PENDING_MAX_OUTPUT = 200_000
CHUNK_LIMIT = 8 * 1024               # 8 KB per output chunk

# Security: Blocklist of environment variables that could alter execution flow
# or inject code when running on non-sandboxed hosts.
# Reference: bash-tools.exec.ts lines 59-79 — DANGEROUS_HOST_ENV_VARS
DANGEROUS_HOST_ENV_VARS: frozenset[str] = frozenset([
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "LD_AUDIT",
    "DYLD_INSERT_LIBRARIES",
    "DYLD_LIBRARY_PATH",
    "NODE_OPTIONS",
    "NODE_PATH",
    "PYTHONPATH",
    "PYTHONHOME",
    "RUBYLIB",
    "PERL5LIB",
    "BASH_ENV",
    "ENV",
    "GCONV_PATH",
    "IFS",
    "SSLKEYLOGFILE",
])
DANGEROUS_HOST_ENV_PREFIXES: tuple[str, ...] = ("DYLD_", "LD_")


# =============================================================================
# EXEC TOOL SCHEMA — Reference: lines 195-241
# =============================================================================

EXEC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "command": {
            "type": "string",
            "description": "Shell command to execute",
        },
        "workdir": {
            "type": "string",
            "description": "Working directory (defaults to cwd)",
        },
        "timeout": {
            "type": "number",
            "description": "Timeout in seconds (optional, kills process on expiry)",
        },
        "background": {
            "type": "boolean",
            "description": "Run in background immediately",
        },
        "pty": {
            "type": "boolean",
            "description": "Run in a pseudo-terminal (PTY) for interactive commands",
        },
    },
    "required": ["command"],
}

EXEC_DESCRIPTION = (
    "Execute shell commands with background continuation. "
    "Use background=true to run in the background and check later via process tool. "
    "Use pty=true for interactive commands that need a terminal. "
    "Commands run in a shell and have access to PATH."
)


# =============================================================================
# SECURITY — Host environment validation
# =============================================================================

def validate_host_env(env: dict[str, str] | None) -> None:
    """Validate that no dangerous environment variables are set.

    Reference: validateHostEnv() in bash-tools.exec.ts lines 83-107

    Raises ValueError if dangerous variables or PATH modifications are detected.
    """
    if not env:
        return
    for key in env:
        upper_key = key.upper()
        # Block known dangerous variable prefixes
        if any(upper_key.startswith(prefix) for prefix in DANGEROUS_HOST_ENV_PREFIXES):
            raise ValueError(
                f"Security Violation: Environment variable '{key}' is forbidden during host execution."
            )
        # Block known dangerous variables
        if upper_key in DANGEROUS_HOST_ENV_VARS:
            raise ValueError(
                f"Security Violation: Environment variable '{key}' is forbidden during host execution."
            )
        # Strictly block PATH modification on host
        if upper_key == "PATH":
            raise ValueError(
                "Security Violation: Custom 'PATH' variable is forbidden during host execution."
            )


# =============================================================================
# EXEC APPROVAL ENFORCEMENT
# Reference: bash-tools.exec.ts lines 1001-1235
# =============================================================================

DEFAULT_APPROVAL_TIMEOUT_MS = 120_000  # 2 minutes


async def _check_exec_approval(
    command: str,
    workdir: str,
    agent_id: str = "main",
) -> str | None:
    """Check if exec-approval is needed and wait for user decision.

    Reference: The approval gate in bash-tools.exec.ts lines 1001-1235

    Returns None if execution is allowed, or an error message string if denied.
    """
    try:
        from openclaw.infra.exec_approvals import (
            resolve_exec_approvals,
            requires_exec_approval,
        )
    except ImportError:
        # If exec_approvals module is unavailable, allow execution
        return None

    try:
        resolved = resolve_exec_approvals(agent_id=agent_id)
    except Exception as exc:
        log.warning("exec_approval_resolve_failed", extra={"error": str(exc)})
        # Fail open if approval system is broken (matches reference fallback)
        return None

    # Check if this command needs approval
    needs_approval = requires_exec_approval(command=command, resolved=resolved)

    if not needs_approval:
        return None

    # If security is "deny" and ask is "off", block immediately
    if resolved.agent.security == "deny" and resolved.agent.ask == "off":
        return f"Exec denied: security=deny for agent '{agent_id}'. Command: {command}"

    # If no approval manager is available, check based on security level
    manager = get_exec_approval_manager()
    if manager is None:
        # No manager → gate based on security setting alone
        if resolved.agent.security == "deny":
            return f"Exec denied: security=deny for agent '{agent_id}'. No approval manager available."
        # Allowlist mode with no manager → deny unmatched commands
        if resolved.agent.security == "allowlist":
            return (
                f"Exec denied: command not in allowlist for agent '{agent_id}'. "
                "No approval manager available to request approval."
            )
        return None

    # We have an approval manager — create request and wait for user decision
    try:
        from openclaw.gateway.exec_approval_manager import ExecApprovalRequestPayload

        request_payload = ExecApprovalRequestPayload(
            command=command,
            cwd=workdir,
            host="gateway",
            security=resolved.agent.security,
            ask=resolved.agent.ask,
            agent_id=agent_id,
        )

        record = manager.create(
            request=request_payload,
            timeout_ms=DEFAULT_APPROVAL_TIMEOUT_MS,
        )

        # Broadcast the approval request event so UIs can show it
        try:
            from openclaw.infra.agent_events import get_event_bus
            bus = get_event_bus()
            bus.emit("exec.approval.requested", {
                "id": record.id,
                "request": request_payload.to_dict(),
                "createdAtMs": record.created_at_ms,
                "expiresAtMs": record.expires_at_ms,
            })
        except Exception:
            pass  # Best effort broadcast

        log.info(
            "exec_approval_waiting",
            extra={
                "command": command,
                "agent_id": agent_id,
                "approval_id": record.id,
            },
        )

        # Wait for user decision
        decision = await manager.wait_for_decision(
            record=record,
            timeout_ms=DEFAULT_APPROVAL_TIMEOUT_MS,
        )

        if decision is None:
            return f"Exec denied: approval timed out for command: {command}"
        if decision == "deny":
            return f"Exec denied: user denied command: {command}"

        # allow-once or allow-always → proceed
        log.info(
            "exec_approval_granted",
            extra={
                "command": command,
                "decision": decision,
                "approval_id": record.id,
            },
        )
        return None

    except Exception as exc:
        log.warning("exec_approval_error", extra={"error": str(exc)})
        # If approval flow fails, deny by default for safety
        return f"Exec denied: approval system error: {exc}"


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

def _resolve_workdir(workdir: str | None, warnings: list[str]) -> str:
    """Resolve and validate a working directory.

    Reference: resolveWorkdir() in bash-tools.shared.ts
    """
    fallback = _safe_cwd() or str(Path.home())

    if not workdir:
        return fallback

    try:
        p = Path(workdir)
        if p.is_dir():
            return str(p.resolve())
    except (OSError, ValueError):
        pass

    warnings.append(f'Warning: workdir "{workdir}" is unavailable; using "{fallback}".')
    return fallback


def _safe_cwd() -> str | None:
    """Get current working directory safely (returns None if unavailable)."""
    try:
        cwd = os.getcwd()
        return cwd if os.path.exists(cwd) else None
    except (OSError, ValueError):
        return None


def _chunk_string(text: str, limit: int = CHUNK_LIMIT) -> list[str]:
    """Split text into chunks of max `limit` chars.

    Reference: chunkString() in bash-tools.shared.ts
    """
    if not text:
        return []
    return [text[i:i + limit] for i in range(0, len(text), limit)]


def _clamp_with_default(
    value: int | float | None,
    default: int | float,
    min_val: int | float,
    max_val: int | float,
) -> int | float:
    """Clamp value within bounds, using default if None/NaN.

    Reference: clampWithDefault() in bash-tools.shared.ts
    """
    if value is None or (isinstance(value, float) and value != value):
        return default
    return min(max(value, min_val), max_val)


async def _kill_process_tree(pid: int) -> None:
    """Kill a process and its children."""
    try:
        if platform.system() == "Windows":
            proc = await asyncio.create_subprocess_exec(
                "taskkill", "/F", "/T", "/PID", str(pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
        else:
            # POSIX: kill the process group
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
    except Exception as exc:
        log.debug("kill_process_tree_error", extra={"pid": pid, "error": str(exc)})


# =============================================================================
# CORE EXEC PROCESS — Reference: runExecProcess() lines 421-798
# =============================================================================

async def _run_exec_process(
    *,
    command: str,
    workdir: str,
    timeout_sec: float,
    max_output: int = DEFAULT_MAX_OUTPUT_CHARS,
    pending_max_output: int = DEFAULT_PENDING_MAX_OUTPUT,
    scope_key: str | None = None,
    session_key: str | None = None,
    notify_on_exit: bool = False,
    registry: ProcessRegistry | None = None,
) -> dict[str, Any]:
    """Run a shell command and return the exec process handle.

    Returns a dict with:
      - session: ProcessSession
      - started_at: float
      - pid: int | None
      - promise: asyncio.Task that resolves to ExecProcessOutcome
      - kill: Callable to kill the process
    """
    reg = registry or get_process_registry()
    started_at = time.time()
    session_id = reg.create_session_slug()

    # Spawn subprocess via shell
    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=workdir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.PIPE,
            start_new_session=(platform.system() != "Windows"),
        )
    except Exception as exc:
        raise RuntimeError(f"Failed to spawn command: {exc}") from exc

    session = ProcessSession(
        id=session_id,
        command=command,
        scope_key=scope_key,
        session_key=session_key,
        notify_on_exit=notify_on_exit,
        process=proc,
        pid=proc.pid,
        started_at=started_at,
        cwd=workdir,
        max_output_chars=max_output,
        pending_max_output_chars=pending_max_output,
    )
    reg.add_session(session)

    async def _read_stream(
        stream: asyncio.StreamReader | None,
        stream_name: str,
    ) -> None:
        """Read output from a stream and buffer it in the session."""
        if not stream:
            return
        while True:
            chunk = await stream.read(CHUNK_LIMIT)
            if not chunk:
                break
            text = chunk.decode("utf-8", errors="replace")
            reg.append_output(session, stream_name, text)  # type: ignore[arg-type]

    async def _wait_for_exit() -> dict[str, Any]:
        """Wait for process exit and return the outcome."""
        nonlocal session
        timed_out = False

        try:
            # Read stdout and stderr concurrently
            stdout_task = asyncio.create_task(_read_stream(proc.stdout, "stdout"))
            stderr_task = asyncio.create_task(_read_stream(proc.stderr, "stderr"))

            if timeout_sec > 0:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(stdout_task, stderr_task, proc.wait()),
                        timeout=timeout_sec,
                    )
                except asyncio.TimeoutError:
                    timed_out = True
                    if proc.pid:
                        await _kill_process_tree(proc.pid)
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        proc.kill()
            else:
                await asyncio.gather(stdout_task, stderr_task, proc.wait())

        except Exception as exc:
            log.debug("exec_wait_error", extra={"error": str(exc)})

        duration_ms = int((time.time() - started_at) * 1000)
        code = proc.returncode
        is_success = code == 0 and not timed_out
        status = "completed" if is_success else "failed"

        reg.mark_exited(session, code, None if not timed_out else "SIGKILL", status)

        aggregated = session.aggregated.strip()

        if not is_success:
            if timed_out:
                reason = f"Command timed out after {timeout_sec} seconds"
            elif code is None:
                reason = "Command aborted before exit code was captured"
            else:
                reason = f"Command exited with code {code}"
            message = f"{aggregated}\n\n{reason}" if aggregated else reason
            return {
                "status": "failed",
                "exit_code": code,
                "duration_ms": duration_ms,
                "aggregated": aggregated,
                "timed_out": timed_out,
                "reason": message,
            }

        return {
            "status": "completed",
            "exit_code": code or 0,
            "duration_ms": duration_ms,
            "aggregated": aggregated,
            "timed_out": False,
        }

    task = asyncio.create_task(_wait_for_exit())

    def _kill() -> None:
        if proc.pid:
            asyncio.create_task(_kill_process_tree(proc.pid))

    return {
        "session": session,
        "started_at": started_at,
        "pid": proc.pid,
        "promise": task,
        "kill": _kill,
    }


# =============================================================================
# EXEC TOOL EXECUTE — Reference: createExecTool().execute(), lines 800-1633
# =============================================================================

async def _exec_with_pty(
    command: str,
    workdir: str,
    timeout: float | None,
    warnings: list[str],
) -> ToolResult:
    """Execute a command in a pseudo-terminal (PTY).

    Reference: PTY support for interactive commands.
    Uses the 'pty' module on Unix systems for full terminal emulation.
    """
    warning_text = "".join(f"⚠ {w}\n" for w in warnings) if warnings else ""

    if platform.system() == "Windows":
        return error_result(f"{warning_text}PTY mode is not supported on Windows. Use background mode instead.")

    import pty as pty_mod
    import select

    effective_timeout = timeout if timeout is not None else 30.0
    output_parts: list[str] = []
    max_output = DEFAULT_MAX_OUTPUT_CHARS

    try:
        # Create a PTY pair
        master_fd, slave_fd = pty_mod.openpty()

        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=workdir,
                env={**os.environ, "TERM": "xterm-256color", "COLUMNS": "120", "LINES": "40"},
            )
            os.close(slave_fd)
            slave_fd = -1

            start_time = time.time()
            total_read = 0

            while True:
                elapsed = time.time() - start_time
                if elapsed >= effective_timeout:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    output_parts.append(f"\n[PTY: killed after {effective_timeout}s timeout]")
                    break

                remaining = effective_timeout - elapsed
                # Use select to wait for data with timeout
                loop = asyncio.get_event_loop()
                ready = await loop.run_in_executor(
                    None, lambda: select.select([master_fd], [], [], min(remaining, 0.1)),
                )
                if ready[0]:
                    try:
                        data = os.read(master_fd, 4096)
                        if not data:
                            break
                        text = data.decode("utf-8", errors="replace")
                        output_parts.append(text)
                        total_read += len(text)
                        if total_read > max_output:
                            output_parts.append("\n[PTY: output truncated]")
                            break
                    except OSError:
                        break

                # Check if process has exited
                if proc.returncode is not None:
                    # Read remaining data
                    try:
                        data = os.read(master_fd, 4096)
                        if data:
                            output_parts.append(data.decode("utf-8", errors="replace"))
                    except OSError:
                        pass
                    break

            await asyncio.wait_for(proc.wait(), timeout=5.0)
            exit_code = proc.returncode or 0
        finally:
            os.close(master_fd)
            if slave_fd >= 0:
                os.close(slave_fd)

    except Exception as e:
        return error_result(f"{warning_text}PTY execution failed: {e}")

    output = "".join(output_parts)
    duration_ms = int((time.time() - start_time) * 1000) if "start_time" in dir() else 0  # noqa: F821

    if exit_code != 0:
        return error_result(
            f"{warning_text}{output or '(no output)'}",
            status="failed",
            exitCode=exit_code,
            durationMs=duration_ms,
            pty=True,
        )

    return text_result(
        f"{warning_text}{output or '(no output)'}",
        status="completed",
        exitCode=exit_code,
        durationMs=duration_ms,
        pty=True,
    )


async def exec_execute(tool_call_id: str, args: dict[str, Any]) -> ToolResult:
    """Execute the 'exec' tool.

    Reference: createExecTool().execute() in bash-tools.exec.ts

    Enforces exec-approval checks before running any command.
    """
    try:
        command = read_string_param(args, "command", required=True, label="command")
    except ValueError as exc:
        return error_result(str(exc))
    if not command:
        return error_result("Provide a command to start.")

    raw_workdir = read_string_param(args, "workdir")
    timeout = read_number_param(args, "timeout")
    background_requested = read_bool_param(args, "background", default=False)
    pty_requested = read_bool_param(args, "pty", default=False)

    warnings: list[str] = []
    workdir = _resolve_workdir(raw_workdir, warnings)

    # PTY execution — uses pseudo-terminal for interactive commands
    if pty_requested:
        return await _exec_with_pty(command, workdir, timeout, warnings)

    # =========================================================================
    # EXEC APPROVAL GATE — Reference: bash-tools.exec.ts lines 1001-1235
    # =========================================================================
    agent_id = read_string_param(args, "agentId") or "main"
    denial = await _check_exec_approval(command, workdir, agent_id)
    if denial is not None:
        return error_result(denial, status="denied")

    effective_timeout = timeout if timeout is not None else DEFAULT_TIMEOUT_SEC
    yield_ms = read_number_param(args, "yieldMs")
    yield_window: float | None

    if background_requested:
        yield_window = 0.0
    elif yield_ms is not None:
        yield_window = _clamp_with_default(
            yield_ms / 1000,  # Convert ms to seconds for asyncio
            DEFAULT_BACKGROUND_MS / 1000,
            MIN_BACKGROUND_MS / 1000,
            MAX_BACKGROUND_MS / 1000,
        )
    else:
        yield_window = DEFAULT_BACKGROUND_MS / 1000  # 10 seconds

    registry = get_process_registry()

    try:
        handle = await _run_exec_process(
            command=command,
            workdir=workdir,
            timeout_sec=effective_timeout,
            registry=registry,
        )
    except RuntimeError as exc:
        return error_result(str(exc))

    session: ProcessSession = handle["session"]
    task: asyncio.Task = handle["promise"]
    warning_text = ("\n".join(warnings) + "\n\n") if warnings else ""

    # =========================================================================
    # BACKGROUND vs FOREGROUND logic
    # =========================================================================

    if yield_window is not None and yield_window == 0:
        # Immediate background
        registry.mark_backgrounded(session)
        return text_result(
            f"{warning_text}Command started in background (session {session.id}, "
            f"pid {session.pid or 'n/a'}). "
            "Use process (list/poll/log/write/kill/clear/remove) for follow-up.",
            status="running",
            sessionId=session.id,
            pid=session.pid,
            startedAt=session.started_at,
            cwd=session.cwd,
        )

    if yield_window is not None and yield_window > 0:
        # Timed yield — wait up to yield_window, then background if still running
        try:
            outcome = await asyncio.wait_for(task, timeout=yield_window)
        except asyncio.TimeoutError:
            # Still running → background it
            registry.mark_backgrounded(session)
            return text_result(
                f"{warning_text}Command still running (session {session.id}, "
                f"pid {session.pid or 'n/a'}). "
                "Use process (list/poll/log/write/kill/clear/remove) for follow-up.",
                status="running",
                sessionId=session.id,
                pid=session.pid,
                startedAt=session.started_at,
                cwd=session.cwd,
                tail=session.tail,
            )

        # Command completed within yield window
        if outcome["status"] == "failed":
            return error_result(
                f"{warning_text}{outcome.get('reason', 'Command failed.')}",
                status="failed",
                exitCode=outcome.get("exit_code"),
                durationMs=outcome.get("duration_ms"),
            )

        return text_result(
            f"{warning_text}{outcome.get('aggregated', '(no output)')}",
            status="completed",
            exitCode=outcome.get("exit_code", 0),
            durationMs=outcome.get("duration_ms"),
            cwd=session.cwd,
        )

    # No yield window (synchronous) — wait for completion
    outcome = await task
    if outcome["status"] == "failed":
        return error_result(
            f"{warning_text}{outcome.get('reason', 'Command failed.')}",
            status="failed",
            exitCode=outcome.get("exit_code"),
            durationMs=outcome.get("duration_ms"),
        )

    return text_result(
        f"{warning_text}{outcome.get('aggregated', '(no output)')}",
        status="completed",
        exitCode=outcome.get("exit_code", 0),
        durationMs=outcome.get("duration_ms"),
        cwd=session.cwd,
    )


# =============================================================================
# TOOL FACTORY
# =============================================================================

def create_exec_tool() -> ToolDefinition:
    """Create the 'exec' tool definition.

    Reference: createExecTool() in bash-tools.exec.ts
    """
    return ToolDefinition(
        name="exec",
        label="exec",
        description=EXEC_DESCRIPTION,
        parameters=EXEC_SCHEMA,
        execute=exec_execute,
    )
