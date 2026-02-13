"""
Allowlist Management: Per-channel access control lists
=======================================================

Each channel has a JSON file at:
  <credentials-dir>/<channel>-allowFrom.json

Format:
  { "version": 1, "allowFrom": ["user123", "user456"] }

Reference:
    reference-repo/src/pairing/pairing-store.ts → readChannelAllowFromStore()
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openclaw.config.paths import get_credentials_dir
from openclaw.infra import get_logger

log = get_logger("security.allowlist")


def _allowlist_path(channel: str) -> Path:
    """Get the path to a channel's allowlist file."""
    return get_credentials_dir() / f"{channel}-allowFrom.json"


def _read_store(channel: str) -> dict[str, Any]:
    """Read the raw allowlist store file."""
    path = _allowlist_path(channel)
    if not path.exists():
        return {"version": 1, "allowFrom": []}
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as e:
        log.error("allowlist_read_error", channel=channel, error=str(e))
        return {"version": 1, "allowFrom": []}


def _write_store(channel: str, store: dict[str, Any]) -> None:
    """Write the allowlist store file."""
    path = _allowlist_path(channel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, indent=2) + "\n")


def read_allowlist(channel: str) -> list[str]:
    """Read the allowlist for a channel.

    Returns list of allowed user IDs/usernames.
    """
    store = _read_store(channel)
    return [str(e).strip() for e in store.get("allowFrom", []) if e]


def add_to_allowlist(channel: str, entry: str) -> bool:
    """Add an entry to a channel's allowlist.

    Returns True if added, False if already present.

    Reference: addChannelAllowFromStoreEntry() in pairing-store.ts
    """
    entry = entry.strip()
    if not entry:
        return False

    store = _read_store(channel)
    existing = store.get("allowFrom", [])

    # Normalize for dedup
    normalized = [str(e).strip().lower() for e in existing]
    if entry.lower() in normalized:
        log.debug("allowlist_already_exists", channel=channel, entry=entry)
        return False

    existing.append(entry)
    store["allowFrom"] = existing
    _write_store(channel, store)
    log.info("allowlist_added", channel=channel, entry=entry)
    return True


def remove_from_allowlist(channel: str, entry: str) -> bool:
    """Remove an entry from a channel's allowlist.

    Returns True if removed, False if not found.
    """
    entry = entry.strip()
    store = _read_store(channel)
    existing = store.get("allowFrom", [])

    new_list = [e for e in existing if str(e).strip().lower() != entry.lower()]
    if len(new_list) == len(existing):
        return False

    store["allowFrom"] = new_list
    _write_store(channel, store)
    log.info("allowlist_removed", channel=channel, entry=entry)
    return True


def is_allowed(
    channel: str,
    sender_id: str,
    *,
    config_allowlist: list[str] | None = None,
) -> bool:
    """Check if a sender is allowed to use the bot on this channel.

    Checks both:
    1. Config-based allowFrom (from openclaw.json channels config)
    2. File-based allowFrom (from pairing approvals)

    If both lists are empty, access is open (allow all).

    Reference: Allowlist checking in channel monitors
    """
    sender_normalized = sender_id.strip().lower()

    # Check config allowlist
    config_list = config_allowlist or []
    file_list = read_allowlist(channel)

    # If no allowlists defined, access is open
    if not config_list and not file_list:
        return True

    # Check config list
    for entry in config_list:
        if str(entry).strip().lower() == sender_normalized:
            return True

    # Check file list
    for entry in file_list:
        if entry.strip().lower() == sender_normalized:
            return True

    return False
