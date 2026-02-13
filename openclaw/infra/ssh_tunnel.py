"""SSH tunnel integration — Expose gateway via SSH tunnels.

Reference: src/infra/ssh-tunnel.ts

Provides:
  - SSH target parsing with security checks
  - Ephemeral port allocation
  - SSH tunnel spawning (-L forward)
  - Health checking via local port connection
  - Clean shutdown
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import subprocess
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)


@dataclass
class SshTarget:
    """Parsed SSH target."""
    user: str = ""
    host: str = ""
    port: int = 22


@dataclass
class SshTunnel:
    """A running SSH tunnel.

    Reference: SshTunnel type in ssh-tunnel.ts
    """
    target: SshTarget
    local_port: int
    remote_port: int
    pid: int = 0
    _process: subprocess.Popen | None = None

    async def stop(self) -> None:
        """Stop the SSH tunnel."""
        if self._process and self._process.poll() is None:
            try:
                self._process.terminate()
                await asyncio.sleep(0.5)
                if self._process.poll() is None:
                    self._process.kill()
            except Exception as exc:
                log.debug("ssh_tunnel_stop_error", extra={"error": str(exc)})
        log.info("ssh_tunnel_stopped", extra={
            "local_port": self.local_port,
            "remote_port": self.remote_port,
        })

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None


def parse_ssh_target(raw: str) -> SshTarget:
    """Parse an SSH target string: [user@]host[:port].

    Reference: parseSshTarget() in ssh-tunnel.ts

    Security: Rejects hostnames starting with '-' to prevent option injection.
    """
    raw = raw.strip()
    if not raw:
        raise ValueError("Empty SSH target")

    user = ""
    host = raw
    port = 22

    # Extract user@
    if "@" in host:
        user, host = host.rsplit("@", 1)
        if not user or user.startswith("-"):
            raise ValueError(f"Invalid SSH user: {user}")

    # Extract :port
    if ":" in host and not host.startswith("["):
        host, port_str = host.rsplit(":", 1)
        try:
            port = int(port_str)
        except ValueError:
            raise ValueError(f"Invalid SSH port: {port_str}")

    # Security check
    if host.startswith("-"):
        raise ValueError(f"Invalid SSH host (starts with -): {host}")

    if not host:
        raise ValueError("Empty SSH host")

    return SshTarget(user=user, host=host, port=port)


def allocate_ephemeral_port() -> int:
    """Allocate an ephemeral port for the tunnel's local endpoint."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def can_connect_local(port: int, timeout: float = 3.0) -> bool:
    """Check if a local port is accepting connections (health check)."""
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port),
            timeout=timeout,
        )
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False


async def create_ssh_tunnel(
    target_str: str,
    remote_port: int,
    *,
    local_port: int = 0,
    connect_timeout: int = 10,
    health_check: bool = True,
) -> SshTunnel:
    """Create an SSH tunnel to forward a remote port.

    Reference: SSH tunnel creation in ssh-tunnel.ts

    Args:
        target_str: SSH target (user@host:port)
        remote_port: Remote port to forward
        local_port: Local port (0 = ephemeral)
        connect_timeout: SSH connection timeout
        health_check: Whether to verify tunnel is working

    Returns: SshTunnel instance
    """
    target = parse_ssh_target(target_str)

    if local_port == 0:
        local_port = allocate_ephemeral_port()

    # Build SSH command
    ssh_cmd = [
        "ssh", "-N",
        "-L", f"{local_port}:127.0.0.1:{remote_port}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", f"ConnectTimeout={connect_timeout}",
    ]

    if target.port != 22:
        ssh_cmd.extend(["-p", str(target.port)])

    ssh_target = f"{target.user}@{target.host}" if target.user else target.host
    ssh_cmd.append(ssh_target)

    log.info("ssh_tunnel_starting", extra={
        "target": ssh_target,
        "local_port": local_port,
        "remote_port": remote_port,
    })

    # Spawn SSH process
    try:
        process = subprocess.Popen(
            ssh_cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            preexec_fn=os.setsid if hasattr(os, "setsid") else None,
        )
    except FileNotFoundError:
        raise RuntimeError("SSH binary not found — install OpenSSH")

    tunnel = SshTunnel(
        target=target,
        local_port=local_port,
        remote_port=remote_port,
        pid=process.pid,
        _process=process,
    )

    # Wait for tunnel to establish
    if health_check:
        await asyncio.sleep(1.0)
        for _attempt in range(5):
            if await can_connect_local(local_port, timeout=2.0):
                log.info("ssh_tunnel_established", extra={
                    "local_port": local_port,
                    "remote_port": remote_port,
                    "pid": process.pid,
                })
                return tunnel
            if process.poll() is not None:
                stderr = process.stderr.read().decode() if process.stderr else ""
                raise RuntimeError(f"SSH tunnel exited: {stderr[:500]}")
            await asyncio.sleep(1.0)

        log.warning("ssh_tunnel_health_check_timeout", extra={
            "local_port": local_port,
        })

    return tunnel
