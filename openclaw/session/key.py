"""
Session Key Utilities
=====================

Session keys uniquely identify a conversation. They encode who's talking
to which agent, via which channel.

Reference:
    reference-repo/src/routing/session-key.ts     → parseAgentSessionKey()
    reference-repo/src/sessions/session-key-utils.ts → isCronRunSessionKey()
    reference-repo/src/gateway/session-utils.ts    → resolveSessionStoreKey()

Key format:
    agent:<agentId>:<channel>:<type>:<peerId>

Examples:
    agent:main:webchat:direct:anonymous
    agent:main:telegram:direct:123456789
    agent:main:discord:group:server-channel
    agent:main:cli:direct:local
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Pattern to match agent-prefixed session keys
AGENT_KEY_RE = re.compile(r"^agent:([^:]+):(.+)$")

# Pattern for cron-run sessions (to exclude from listing)
CRON_RUN_RE = re.compile(r"^cron[-:]run:", re.IGNORECASE)


@dataclass
class ParsedSessionKey:
    """Result of parsing an agent session key.

    Reference: parseAgentSessionKey() in session-key.ts
    """
    agent_id: str
    rest: str  # everything after "agent:<agentId>:"


def normalize_agent_id(agent_id: str) -> str:
    """Normalize an agent ID to lowercase, trimmed.

    Reference: normalizeAgentId() in session-key.ts
    """
    return agent_id.strip().lower() if agent_id else "main"


def normalize_main_key(raw: str | None) -> str:
    """Normalize the main session key.

    Reference: normalizeMainKey() in session-key.ts
    """
    return (raw or "").strip() or "main"


def parse_agent_session_key(key: str) -> ParsedSessionKey | None:
    """Parse an agent session key like 'agent:main:telegram:direct:123'.

    Reference: parseAgentSessionKey() in session-key.ts
    """
    match = AGENT_KEY_RE.match(key)
    if not match:
        return None
    return ParsedSessionKey(
        agent_id=normalize_agent_id(match.group(1)),
        rest=match.group(2),
    )


def is_cron_run_session_key(key: str) -> bool:
    """Check if a session key is for a cron run.

    Reference: isCronRunSessionKey() in session-key-utils.ts
    """
    return bool(CRON_RUN_RE.match(key))


def build_session_key(
    agent_id: str = "main",
    channel: str = "webchat",
    kind: str = "direct",
    peer_id: str = "anonymous",
) -> str:
    """Build a canonical session key.

    Format: agent:<agentId>:<channel>:<kind>:<peerId>
    """
    return f"agent:{normalize_agent_id(agent_id)}:{channel}:{kind}:{peer_id}"


def classify_session_key(key: str) -> str:
    """Classify a session key as 'global', 'unknown', 'group', or 'direct'.

    Reference: classifySessionKey() in session-utils.ts
    """
    if key == "global":
        return "global"
    if key == "unknown":
        return "unknown"
    if ":group:" in key or ":channel:" in key:
        return "group"
    return "direct"
