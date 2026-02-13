"""
DM Pairing: Code-based approval flow for new users
====================================================

When an unknown user DMs the bot, we:
1. Generate a unique 8-char pairing code
2. Reply asking them to get the owner to approve
3. Owner runs: openclaw-py pairing approve <channel> <code>
4. User is added to the channel's allowlist

Reference:
    reference-repo/src/pairing/pairing-store.ts
    reference-repo/src/pairing/pairing-messages.ts
"""

from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openclaw.config.paths import get_credentials_dir
from openclaw.security.allowlist import add_to_allowlist
from openclaw.infra import get_logger

log = get_logger("security.pairing")

# Pairing code alphabet — no ambiguous chars (0/O, 1/I)
# Reference: pairing-store.ts alphabet
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_LENGTH = 8
_MAX_PENDING = 3  # Max pending requests per channel
_TTL_SECONDS = 3600  # 1 hour


@dataclass
class PairingRequest:
    """A pending DM pairing request.

    Reference: PairingRequest type in pairing-store.ts
    """
    id: str            # Sender ID (user who DMed)
    code: str          # 8-char pairing code
    created_at: float  # Unix timestamp
    last_seen_at: float
    channel: str
    meta: dict[str, str] = field(default_factory=dict)  # Extra info (name, username)


def _pairing_store_path(channel: str) -> Path:
    """Get the path to a channel's pairing store."""
    return get_credentials_dir() / f"{channel}-pairing.json"


def _read_store(channel: str) -> list[dict[str, Any]]:
    """Read the pairing store for a channel."""
    path = _pairing_store_path(channel)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
        return data.get("requests", [])
    except (json.JSONDecodeError, OSError):
        return []


def _write_store(channel: str, requests: list[dict[str, Any]]) -> None:
    """Write the pairing store."""
    path = _pairing_store_path(channel)
    path.parent.mkdir(parents=True, exist_ok=True)
    store = {"version": 1, "requests": requests}
    path.write_text(json.dumps(store, indent=2) + "\n")


def _generate_code() -> str:
    """Generate a random 8-char pairing code.

    Reference: pairing-store.ts code generation
    """
    return "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_LENGTH))


def _prune_expired(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove expired pairing requests."""
    now = time.time()
    return [r for r in requests if now - r.get("created_at", 0) < _TTL_SECONDS]


def create_pairing_request(
    channel: str,
    sender_id: str,
    *,
    sender_name: str = "",
    sender_username: str = "",
) -> PairingRequest:
    """Create or update a pairing request for a sender.

    If the sender already has a pending request, update last_seen_at.
    If max pending reached, evict the oldest.

    Reference: upsertChannelPairingRequest() in pairing-store.ts
    """
    requests = _read_store(channel)
    requests = _prune_expired(requests)

    # Check for existing request from this sender
    for req in requests:
        if req.get("id") == sender_id:
            req["last_seen_at"] = time.time()
            _write_store(channel, requests)
            return PairingRequest(
                id=req["id"],
                code=req["code"],
                created_at=req["created_at"],
                last_seen_at=req["last_seen_at"],
                channel=channel,
                meta=req.get("meta", {}),
            )

    # Create new request
    code = _generate_code()

    # Evict oldest if at capacity
    if len(requests) >= _MAX_PENDING:
        requests.sort(key=lambda r: r.get("created_at", 0))
        requests = requests[-((_MAX_PENDING - 1)):]

    now = time.time()
    new_req = {
        "id": sender_id,
        "code": code,
        "created_at": now,
        "last_seen_at": now,
        "meta": {},
    }
    if sender_name:
        new_req["meta"]["name"] = sender_name
    if sender_username:
        new_req["meta"]["username"] = sender_username

    requests.append(new_req)
    _write_store(channel, requests)

    log.info("pairing_request_created", channel=channel, sender_id=sender_id, code=code)

    return PairingRequest(
        id=sender_id,
        code=code,
        created_at=now,
        last_seen_at=now,
        channel=channel,
        meta=new_req["meta"],
    )


def approve_pairing(channel: str, code: str) -> PairingRequest | None:
    """Approve a pairing request by code.

    Removes the request and adds the sender to the allowlist.
    Returns the approved request, or None if not found.

    Reference: approveChannelPairingCode() in pairing-store.ts
    """
    requests = _read_store(channel)
    requests = _prune_expired(requests)

    code_upper = code.upper().strip()
    matched = None

    for req in requests:
        if req.get("code", "").upper() == code_upper:
            matched = req
            break

    if matched is None:
        return None

    # Remove from store
    requests = [r for r in requests if r.get("code", "").upper() != code_upper]
    _write_store(channel, requests)

    # Add to allowlist
    add_to_allowlist(channel, matched["id"])

    log.info("pairing_approved", channel=channel, sender_id=matched["id"], code=code_upper)

    return PairingRequest(
        id=matched["id"],
        code=matched["code"],
        created_at=matched["created_at"],
        last_seen_at=matched.get("last_seen_at", matched["created_at"]),
        channel=channel,
        meta=matched.get("meta", {}),
    )


def get_pending_pairings(channel: str) -> list[PairingRequest]:
    """Get all pending pairing requests for a channel."""
    requests = _read_store(channel)
    requests = _prune_expired(requests)
    return [
        PairingRequest(
            id=r["id"],
            code=r["code"],
            created_at=r["created_at"],
            last_seen_at=r.get("last_seen_at", r["created_at"]),
            channel=channel,
            meta=r.get("meta", {}),
        )
        for r in requests
    ]


def build_pairing_reply(request: PairingRequest) -> str:
    """Build the reply message for a pairing request.

    Reference: buildPairingReply() in pairing-messages.ts
    """
    lines = [
        "**OpenClaw:** Access not configured for this user.",
        "",
        f"**Pairing Code:** `{request.code}`",
        "",
        "Ask the bot owner to approve with:",
        f"```",
        f"openclaw-py pairing approve {request.channel} {request.code}",
        f"```",
    ]
    return "\n".join(lines)
