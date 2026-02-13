"""
Exec Approvals: Security system for command execution
======================================================

Controls whether the agent is allowed to execute shell commands,
and if so, which commands are allowed.

Reference: reference-repo/src/infra/exec-approvals.ts (1,542 lines)

KEY CONCEPTS:
- SecurityLevel (deny | allowlist | full)
    - deny: block all exec (safest)
    - allowlist: only allow explicitly listed commands
    - full: allow everything (dangerous!)
- AskMode (off | on-miss | always)
    - off: never ask user
    - on-miss: ask when command is not in allowlist
    - always: always ask
- AllowlistEntry: a glob pattern for allowed commands
- ExecApprovalsFile: the JSON file at ~/.openclaw-py/exec-approvals.json

STORAGE:
    ~/.openclaw-py/exec-approvals.json
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from openclaw.config.paths import get_config_dir
from openclaw.infra.logging_config import get_logger

log = get_logger("exec-approvals")

# =============================================================================
# TYPE DEFINITIONS
# =============================================================================

ExecHost = Literal["sandbox", "gateway", "node"]
ExecSecurity = Literal["deny", "allowlist", "full"]
ExecAsk = Literal["off", "on-miss", "always"]
ExecApprovalDecision = Literal["allow-once", "allow-always", "deny"]

# =============================================================================
# DEFAULTS
# =============================================================================

DEFAULT_SECURITY: ExecSecurity = "deny"
DEFAULT_ASK: ExecAsk = "on-miss"
DEFAULT_ASK_FALLBACK: ExecSecurity = "deny"
DEFAULT_AUTO_ALLOW_SKILLS: bool = False

# Safe binaries that are always allowed in allowlist mode
DEFAULT_SAFE_BINS: list[str] = [
    "jq", "grep", "cut", "sort", "uniq", "head", "tail", "tr", "wc",
]


# =============================================================================
# DATA MODELS
# =============================================================================

@dataclass
class ExecAllowlistEntry:
    """A single allowlist entry — a glob pattern for allowed commands.

    Reference: ExecAllowlistEntry in exec-approvals.ts
    """
    pattern: str
    id: str | None = None
    last_used_at: float | None = None
    last_used_command: str | None = None
    last_resolved_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"pattern": self.pattern}
        if self.id:
            d["id"] = self.id
        if self.last_used_at is not None:
            d["lastUsedAt"] = self.last_used_at
        if self.last_used_command:
            d["lastUsedCommand"] = self.last_used_command
        if self.last_resolved_path:
            d["lastResolvedPath"] = self.last_resolved_path
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ExecAllowlistEntry:
        return cls(
            pattern=d.get("pattern", ""),
            id=d.get("id"),
            last_used_at=d.get("lastUsedAt"),
            last_used_command=d.get("lastUsedCommand"),
            last_resolved_path=d.get("lastResolvedPath"),
        )


@dataclass
class ExecApprovalsDefaults:
    """Default approval settings.

    Reference: ExecApprovalsDefaults in exec-approvals.ts
    """
    security: ExecSecurity = DEFAULT_SECURITY
    ask: ExecAsk = DEFAULT_ASK
    ask_fallback: ExecSecurity = DEFAULT_ASK_FALLBACK
    auto_allow_skills: bool = DEFAULT_AUTO_ALLOW_SKILLS

    def to_dict(self) -> dict[str, Any]:
        return {
            "security": self.security,
            "ask": self.ask,
            "askFallback": self.ask_fallback,
            "autoAllowSkills": self.auto_allow_skills,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ExecApprovalsDefaults:
        return cls(
            security=d.get("security", DEFAULT_SECURITY),
            ask=d.get("ask", DEFAULT_ASK),
            ask_fallback=d.get("askFallback", DEFAULT_ASK_FALLBACK),
            auto_allow_skills=d.get("autoAllowSkills", DEFAULT_AUTO_ALLOW_SKILLS),
        )


@dataclass
class ExecApprovalsAgent:
    """Per-agent approval settings + allowlist.

    Reference: ExecApprovalsAgent in exec-approvals.ts
    """
    security: ExecSecurity = DEFAULT_SECURITY
    ask: ExecAsk = DEFAULT_ASK
    ask_fallback: ExecSecurity = DEFAULT_ASK_FALLBACK
    auto_allow_skills: bool = DEFAULT_AUTO_ALLOW_SKILLS
    allowlist: list[ExecAllowlistEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "security": self.security,
            "ask": self.ask,
            "askFallback": self.ask_fallback,
            "autoAllowSkills": self.auto_allow_skills,
        }
        if self.allowlist:
            d["allowlist"] = [e.to_dict() for e in self.allowlist]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ExecApprovalsAgent:
        allowlist_raw = d.get("allowlist", [])
        allowlist = [ExecAllowlistEntry.from_dict(e) for e in allowlist_raw if isinstance(e, dict)]
        return cls(
            security=d.get("security", DEFAULT_SECURITY),
            ask=d.get("ask", DEFAULT_ASK),
            ask_fallback=d.get("askFallback", DEFAULT_ASK_FALLBACK),
            auto_allow_skills=d.get("autoAllowSkills", DEFAULT_AUTO_ALLOW_SKILLS),
            allowlist=allowlist,
        )


@dataclass
class ExecApprovalsSocket:
    """Socket configuration for exec-approval forwarding."""
    path: str = ""
    token: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.path:
            d["path"] = self.path
        if self.token:
            d["token"] = self.token
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ExecApprovalsSocket:
        return cls(
            path=d.get("path", ""),
            token=d.get("token", ""),
        )


@dataclass
class ExecApprovalsFile:
    """The full exec-approvals.json file structure.

    Reference: ExecApprovalsFile in exec-approvals.ts
    """
    version: int = 1
    socket: ExecApprovalsSocket | None = None
    defaults: ExecApprovalsDefaults = field(default_factory=ExecApprovalsDefaults)
    agents: dict[str, ExecApprovalsAgent] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"version": self.version}
        if self.socket:
            d["socket"] = self.socket.to_dict()
        d["defaults"] = self.defaults.to_dict()
        if self.agents:
            d["agents"] = {k: v.to_dict() for k, v in self.agents.items()}
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ExecApprovalsFile:
        socket_raw = d.get("socket")
        socket = ExecApprovalsSocket.from_dict(socket_raw) if isinstance(socket_raw, dict) else None

        defaults_raw = d.get("defaults", {})
        defaults = ExecApprovalsDefaults.from_dict(defaults_raw) if isinstance(defaults_raw, dict) else ExecApprovalsDefaults()

        agents_raw = d.get("agents", {})
        agents = {}
        if isinstance(agents_raw, dict):
            for k, v in agents_raw.items():
                if isinstance(v, dict):
                    agents[k] = ExecApprovalsAgent.from_dict(v)

        return cls(
            version=d.get("version", 1),
            socket=socket,
            defaults=defaults,
            agents=agents,
        )


@dataclass
class ExecApprovalsSnapshot:
    """Snapshot of the exec-approvals file + its hash (for compare-and-swap).

    Reference: ExecApprovalsSnapshot in exec-approvals.ts
    """
    path: str
    exists: bool
    raw: str | None
    file: ExecApprovalsFile
    hash: str


@dataclass
class ExecApprovalsResolved:
    """Fully resolved exec-approvals for a specific agent.

    Reference: ExecApprovalsResolved in exec-approvals.ts
    """
    path: str
    socket_path: str
    token: str
    defaults: ExecApprovalsDefaults
    agent: ExecApprovalsAgent
    allowlist: list[ExecAllowlistEntry]
    file: ExecApprovalsFile


# =============================================================================
# PATH RESOLUTION
# =============================================================================

def resolve_exec_approvals_path() -> str:
    """Path to ~/.openclaw-py/exec-approvals.json."""
    return str(get_config_dir() / "exec-approvals.json")


def resolve_exec_approvals_socket_path() -> str:
    """Default socket path for exec-approval forwarding."""
    return str(get_config_dir() / "exec-approvals.sock")


# =============================================================================
# HASH
# =============================================================================

def _hash_raw(raw: str | None) -> str:
    """SHA-256 hash of the raw file contents (for compare-and-swap)."""
    return hashlib.sha256((raw or "").encode()).hexdigest()


# =============================================================================
# NORMALIZE
# =============================================================================

def normalize_exec_approvals(file: ExecApprovalsFile) -> ExecApprovalsFile:
    """Normalize/sanitize an ExecApprovalsFile.

    Reference: normalizeExecApprovals() in exec-approvals.ts
    """
    # Normalize security values
    valid_security = {"deny", "allowlist", "full"}
    valid_ask = {"off", "on-miss", "always"}

    defaults = file.defaults
    if defaults.security not in valid_security:
        defaults.security = DEFAULT_SECURITY
    if defaults.ask not in valid_ask:
        defaults.ask = DEFAULT_ASK
    if defaults.ask_fallback not in valid_security:
        defaults.ask_fallback = DEFAULT_ASK_FALLBACK

    # Normalize per-agent entries
    for agent_id, agent in file.agents.items():
        if agent.security not in valid_security:
            agent.security = DEFAULT_SECURITY
        if agent.ask not in valid_ask:
            agent.ask = DEFAULT_ASK
        if agent.ask_fallback not in valid_security:
            agent.ask_fallback = DEFAULT_ASK_FALLBACK

        # Clean up allowlist patterns
        clean_allowlist = []
        for entry in agent.allowlist:
            pattern = entry.pattern.strip().lower() if entry.pattern else ""
            if pattern:
                entry.pattern = pattern
                clean_allowlist.append(entry)
        agent.allowlist = clean_allowlist

    return file


# =============================================================================
# READ / WRITE
# =============================================================================

def read_exec_approvals_snapshot() -> ExecApprovalsSnapshot:
    """Read the exec-approvals file from disk and return a snapshot.

    Reference: readExecApprovalsSnapshot() in exec-approvals.ts
    """
    path = resolve_exec_approvals_path()

    if not os.path.exists(path):
        default_file = ExecApprovalsFile()
        return ExecApprovalsSnapshot(
            path=path,
            exists=False,
            raw=None,
            file=default_file,
            hash=_hash_raw(None),
        )

    try:
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
        file = ExecApprovalsFile.from_dict(data)
        return ExecApprovalsSnapshot(
            path=path,
            exists=True,
            raw=raw,
            file=file,
            hash=_hash_raw(raw),
        )
    except Exception as e:
        log.warning("exec_approvals_read_failed", error=str(e))
        default_file = ExecApprovalsFile()
        return ExecApprovalsSnapshot(
            path=path,
            exists=True,
            raw=None,
            file=default_file,
            hash=_hash_raw(None),
        )


def save_exec_approvals(file: ExecApprovalsFile) -> None:
    """Write the exec-approvals file to disk.

    Reference: saveExecApprovals() in exec-approvals.ts
    """
    path = resolve_exec_approvals_path()
    data = file.to_dict()
    raw = json.dumps(data, indent=2, ensure_ascii=False)

    # Ensure parent directory exists
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(raw + "\n", encoding="utf-8")
    log.info("exec_approvals_saved", path=path)


def ensure_exec_approvals() -> ExecApprovalsFile:
    """Ensure the exec-approvals file exists, creating it with defaults if needed.

    Reference: ensureExecApprovals() in exec-approvals.ts
    """
    path = resolve_exec_approvals_path()
    if os.path.exists(path):
        snapshot = read_exec_approvals_snapshot()
        return snapshot.file

    default_file = ExecApprovalsFile(
        socket=ExecApprovalsSocket(
            path=resolve_exec_approvals_socket_path(),
        ),
    )
    save_exec_approvals(default_file)
    log.info("exec_approvals_created", path=path)
    return default_file


def redact_exec_approvals(file: ExecApprovalsFile) -> dict[str, Any]:
    """Redact sensitive fields from exec approvals for API responses.

    Keeps socket path but removes token.

    Reference: redactExecApprovals() in exec-approvals.ts
    """
    d = file.to_dict()
    if "socket" in d:
        socket_path = d["socket"].get("path", "").strip()
        d["socket"] = {"path": socket_path} if socket_path else {}
    return d


# =============================================================================
# RESOLUTION — Resolve settings for a specific agent
# =============================================================================

def resolve_exec_approvals(
    *,
    agent_id: str = "main",
    file: ExecApprovalsFile | None = None,
) -> ExecApprovalsResolved:
    """Resolve exec-approvals for a given agent.

    Merges global defaults with per-agent overrides and returns the
    fully resolved configuration.

    Reference: resolveExecApprovals() in exec-approvals.ts
    """
    if file is None:
        snapshot = read_exec_approvals_snapshot()
        file = snapshot.file

    path = resolve_exec_approvals_path()

    # Socket path
    socket_path = ""
    socket_token = ""
    if file.socket:
        socket_path = file.socket.path or resolve_exec_approvals_socket_path()
        socket_token = file.socket.token or ""

    # Merge defaults
    defaults = file.defaults

    # Agent-specific overrides
    agent = file.agents.get(agent_id, ExecApprovalsAgent(
        security=defaults.security,
        ask=defaults.ask,
        ask_fallback=defaults.ask_fallback,
        auto_allow_skills=defaults.auto_allow_skills,
    ))

    return ExecApprovalsResolved(
        path=path,
        socket_path=socket_path,
        token=socket_token,
        defaults=defaults,
        agent=agent,
        allowlist=agent.allowlist,
        file=file,
    )


# =============================================================================
# COMMAND EVALUATION
# =============================================================================

def requires_exec_approval(
    *,
    command: str,
    resolved: ExecApprovalsResolved,
) -> bool:
    """Check if a command requires user approval.

    Reference: Based on the security + ask logic in exec-approvals.ts

    Returns True if the command should be presented for user approval.
    """
    security = resolved.agent.security
    ask = resolved.agent.ask

    # Full access — no approval needed
    if security == "full":
        return ask == "always"

    # Deny all — always needs approval (will be denied)
    if security == "deny":
        return True

    # Allowlist mode — check if command matches
    if security == "allowlist":
        if _matches_allowlist(command, resolved.allowlist):
            return ask == "always"
        # Not in allowlist
        if ask == "off":
            # Fall through to ask_fallback
            return resolved.agent.ask_fallback != "full"
        # on-miss or always → needs approval
        return True

    return True


def _matches_allowlist(command: str, allowlist: list[ExecAllowlistEntry]) -> bool:
    """Check if a command matches any allowlist pattern.

    Uses simple glob-like matching:
    - '*' matches any sequence of non-separator characters
    - '**' matches any sequence of characters (including separators)

    Reference: evaluateShellAllowlist() in exec-approvals.ts
    """
    import fnmatch

    command_lower = command.strip().lower()
    # Extract the first token (binary name)
    first_token = command_lower.split()[0] if command_lower else ""

    for entry in allowlist:
        pattern = entry.pattern.strip().lower()
        if not pattern:
            continue

        # Match against full command
        if fnmatch.fnmatch(command_lower, pattern):
            return True

        # Match against first token (binary name)
        if fnmatch.fnmatch(first_token, pattern):
            return True

    return False
