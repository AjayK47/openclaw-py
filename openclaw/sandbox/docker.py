"""
Docker Sandbox: Container lifecycle management
=================================================

Manages Docker containers for sandboxed agent execution:
  - Create/start/stop/remove containers
  - Workspace volume mounting
  - Hardened security configuration
  - Container registry for tracking

Reference:
    reference-repo/src/agents/sandbox/docker.ts
    reference-repo/src/agents/sandbox/manage.ts
    reference-repo/src/agents/sandbox/context.ts
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from openclaw.sandbox.types import (
    SandboxConfig,
    SandboxContext,
    SandboxDockerConfig,
)
from openclaw.config.paths import get_state_dir
from openclaw.infra import get_logger

log = get_logger("sandbox.docker")


class DockerSandbox:
    """Manages Docker sandbox containers.

    Reference: docker.ts + manage.ts + context.ts
    """

    def __init__(self, config: SandboxConfig | None = None) -> None:
        self._config = config or SandboxConfig()
        self._registry_path = get_state_dir() / "sandbox" / "containers.json"
        self._registry: dict[str, dict[str, Any]] = {}

    @property
    def config(self) -> SandboxConfig:
        return self._config

    # ── Container Lifecycle ────────────────────────────────────────

    async def create_container(
        self,
        *,
        name: str,
        workspace_dir: str | None = None,
        workspace_access: str = "none",
    ) -> dict[str, Any]:
        """Create a new sandbox container.

        Reference: createSandboxContainer() in docker.ts
        """
        docker = self._config.docker
        args = self._build_create_args(
            name=name,
            workspace_dir=workspace_dir,
            workspace_access=workspace_access,
        )

        result = await self._run_docker("create", *args)
        if result["ok"]:
            self._register_container(name)
            log.info("sandbox_container_created", name=name)
        return result

    async def start_container(self, name: str) -> dict[str, Any]:
        """Start an existing container."""
        result = await self._run_docker("start", name)
        if result["ok"]:
            self._update_registry(name, last_used=time.time())
            log.info("sandbox_container_started", name=name)
        return result

    async def stop_container(self, name: str) -> dict[str, Any]:
        """Stop a running container."""
        result = await self._run_docker("stop", "-t", "5", name)
        if result["ok"]:
            log.info("sandbox_container_stopped", name=name)
        return result

    async def remove_container(self, name: str) -> dict[str, Any]:
        """Force-remove a container.

        Reference: removeSandboxContainer() in manage.ts
        """
        result = await self._run_docker("rm", "-f", name)
        if result["ok"]:
            self._deregister_container(name)
            log.info("sandbox_container_removed", name=name)
        return result

    async def inspect_container(self, name: str) -> dict[str, Any] | None:
        """Inspect a container's state."""
        result = await self._run_docker("inspect", name)
        if result["ok"] and result.get("output"):
            try:
                data = json.loads(result["output"])
                return data[0] if isinstance(data, list) and data else data
            except json.JSONDecodeError:
                pass
        return None

    async def is_running(self, name: str) -> bool:
        """Check if a container is running."""
        info = await self.inspect_container(name)
        if info:
            state = info.get("State", {})
            return state.get("Running", False)
        return False

    async def exec_in_container(
        self,
        name: str,
        command: str,
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        """Execute a command inside a sandbox container.

        Reference: buildDockerExecArgs() in bash-tools.shared.ts
        """
        args = ["exec", "-i"]

        if workdir:
            args.extend(["-w", workdir])

        for key, value in (env or {}).items():
            args.extend(["-e", f"{key}={value}"])

        args.extend([name, "sh", "-lc", command])

        return await self._run_docker(*args, timeout=timeout)

    # ── Context Resolution ─────────────────────────────────────────

    def resolve_context(
        self,
        *,
        session_key: str,
        agent_id: str = "main",
        workspace_dir: str = "",
    ) -> SandboxContext:
        """Resolve a full SandboxContext for a session.

        Reference: resolveSandboxContext() in context.ts
        """
        if self._config.mode == "off":
            return SandboxContext(enabled=False)

        if self._config.mode == "non-main" and session_key.endswith(":main"):
            return SandboxContext(enabled=False)

        container_name = self._make_container_name(
            session_key=session_key,
            agent_id=agent_id,
        )

        return SandboxContext(
            enabled=True,
            session_key=session_key,
            workspace_dir=workspace_dir,
            agent_workspace_dir=workspace_dir,
            workspace_access=self._config.workspace_access,
            container_name=container_name,
            container_workdir=self._config.docker.workdir,
            docker=self._config.docker,
            tools=self._config.tools,
        )

    def should_sandbox(self, session_key: str) -> bool:
        """Check if a session should be sandboxed.

        Reference: resolveSandboxRuntimeStatus() in runtime-status.ts
        """
        if self._config.mode == "off":
            return False
        if self._config.mode == "all":
            return True
        if self._config.mode == "non-main":
            return not session_key.endswith(":main")
        return False

    # ── Container List / Prune ─────────────────────────────────────

    async def list_containers(self) -> list[dict[str, str]]:
        """List all sandbox containers.

        Reference: listSandboxContainers() in manage.ts
        """
        prefix = self._config.docker.container_prefix
        result = await self._run_docker(
            "ps", "-a",
            "--filter", f"label=openclaw.sandbox=1",
            "--format", '{{.Names}}\t{{.Status}}\t{{.ID}}',
        )
        containers = []
        if result["ok"] and result.get("output"):
            for line in result["output"].strip().split("\n"):
                parts = line.split("\t")
                if len(parts) >= 2:
                    containers.append({
                        "name": parts[0],
                        "status": parts[1],
                        "id": parts[2] if len(parts) > 2 else "",
                    })
        return containers

    async def prune_idle(self) -> int:
        """Remove idle containers.

        Reference: pruneSandboxes() in prune.ts
        """
        now = time.time()
        idle_cutoff = now - (self._config.prune.idle_hours * 3600)
        age_cutoff = now - (self._config.prune.max_age_days * 86400)

        removed = 0
        for name, info in list(self._registry.items()):
            last_used = info.get("lastUsedAt", 0)
            created = info.get("createdAt", 0)

            if last_used < idle_cutoff or created < age_cutoff:
                await self.remove_container(name)
                removed += 1

        if removed:
            log.info("sandbox_pruned", removed=removed)
        return removed

    # ── Internal Helpers ───────────────────────────────────────────

    def _build_create_args(
        self,
        *,
        name: str,
        workspace_dir: str | None = None,
        workspace_access: str = "none",
    ) -> list[str]:
        """Build docker create arguments.

        Reference: buildSandboxCreateArgs() in docker.ts
        """
        docker = self._config.docker
        args: list[str] = []

        # Container name
        args.extend(["--name", name])

        # Labels
        args.extend(["--label", "openclaw.sandbox=1"])
        args.extend(["--label", f"openclaw.createdAtMs={int(time.time() * 1000)}"])

        # Security hardening
        if docker.read_only_root:
            args.append("--read-only")

        for tmpfs_path in docker.tmpfs:
            args.extend(["--tmpfs", tmpfs_path])

        args.extend(["--network", docker.network])

        for cap in docker.cap_drop:
            args.extend(["--cap-drop", cap])

        args.extend(["--security-opt", "no-new-privileges"])

        # Resource limits
        if docker.pids_limit:
            args.extend(["--pids-limit", str(docker.pids_limit)])
        if docker.memory:
            args.extend(["--memory", docker.memory])
        if docker.cpus:
            args.extend(["--cpus", str(docker.cpus)])

        # Environment
        for key, value in docker.env.items():
            args.extend(["-e", f"{key}={value}"])

        # Workspace mount
        if workspace_dir and workspace_access != "none":
            mount = f"{workspace_dir}:{docker.workdir}"
            if workspace_access == "ro":
                mount += ":ro"
            args.extend(["-v", mount])

        # Image + entrypoint
        args.append(docker.image)
        args.extend(["sleep", "infinity"])

        return args

    def _make_container_name(
        self,
        *,
        session_key: str,
        agent_id: str = "main",
    ) -> str:
        """Generate container name based on scope.

        Reference: Container naming in shared.ts
        """
        prefix = self._config.docker.container_prefix
        scope = self._config.scope

        if scope == "shared":
            slug = "shared"
        elif scope == "agent":
            slug = f"agent-{agent_id}"
        else:  # session
            slug = _slugify(session_key)

        # Hash suffix for uniqueness
        hash_suffix = hashlib.sha1(slug.encode()).hexdigest()[:8]
        name = f"{prefix}{slug}-{hash_suffix}"

        # Truncate to Docker's 63-char limit
        return name[:63]

    async def _run_docker(
        self,
        *args: str,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        """Run a docker command."""
        cmd = ["docker", *args]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=timeout
            )
            return {
                "ok": proc.returncode == 0,
                "output": stdout.decode().strip() if stdout else "",
                "error": stderr.decode().strip() if stderr else "",
                "returncode": proc.returncode,
            }
        except asyncio.TimeoutError:
            return {"ok": False, "error": "timeout", "returncode": -1}
        except FileNotFoundError:
            return {"ok": False, "error": "Docker not found on PATH", "returncode": -1}

    # ── Registry ───────────────────────────────────────────────────

    def _load_registry(self) -> None:
        """Load container registry from disk."""
        if self._registry_path.exists():
            try:
                self._registry = json.loads(self._registry_path.read_text())
            except (json.JSONDecodeError, OSError):
                self._registry = {}

    def _save_registry(self) -> None:
        """Save container registry to disk."""
        self._registry_path.parent.mkdir(parents=True, exist_ok=True)
        self._registry_path.write_text(json.dumps(self._registry, indent=2))

    def _register_container(self, name: str) -> None:
        now = time.time()
        self._registry[name] = {
            "createdAt": now,
            "lastUsedAt": now,
        }
        self._save_registry()

    def _update_registry(self, name: str, **kwargs: Any) -> None:
        if name in self._registry:
            self._registry[name].update(kwargs)
        else:
            self._registry[name] = {"createdAt": time.time(), **kwargs}
        self._save_registry()

    def _deregister_container(self, name: str) -> None:
        self._registry.pop(name, None)
        self._save_registry()


def _slugify(text: str) -> str:
    """Convert text to a Docker-safe slug."""
    slug = re.sub(r"[^a-zA-Z0-9-]", "-", text.lower())
    slug = re.sub(r"-+", "-", slug)
    return slug.strip("-")[:50]
