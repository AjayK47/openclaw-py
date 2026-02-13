"""Channel directory — List peers and groups across channels.

Reference: ChannelDirectoryAdapter in types.adapters.ts

Provides a unified interface to list peers, groups, and members
across all connected channels. Used by:
  - Control UI to show conversation targets
  - Agent tools for channel awareness
  - Session routing
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from openclaw.channels.base import ChannelPlugin
from openclaw.channels.adapters import ChannelDirectoryAdapter

log = logging.getLogger(__name__)


@dataclass
class DirectoryEntry:
    """A peer or group in the channel directory."""
    id: str
    name: str = ""
    channel_id: str = ""
    account_id: str = ""
    type: str = "user"  # "user", "group", "channel"
    avatar_url: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DirectoryResult:
    """Result of a directory listing."""
    entries: list[DirectoryEntry] = field(default_factory=list)
    channel_id: str = ""
    total: int = 0


class ChannelDirectory:
    """Unified directory across all channels.

    Queries each channel's ChannelDirectoryAdapter (if available)
    and aggregates results.
    """

    def __init__(self) -> None:
        self._adapters: dict[str, ChannelDirectoryAdapter] = {}

    def register_adapter(self, channel_id: str, adapter: ChannelDirectoryAdapter) -> None:
        """Register a directory adapter for a channel."""
        self._adapters[channel_id] = adapter

    def unregister_adapter(self, channel_id: str) -> None:
        """Remove a directory adapter."""
        self._adapters.pop(channel_id, None)

    async def list_peers(
        self,
        *,
        channel_id: str = "",
        account_id: str = "",
        limit: int = 100,
    ) -> list[DirectoryEntry]:
        """List peers across channels.

        Args:
            channel_id: Optional filter by channel
            account_id: Optional filter by account
            limit: Maximum entries to return
        """
        if channel_id and channel_id in self._adapters:
            adapters = {channel_id: self._adapters[channel_id]}
        else:
            adapters = dict(self._adapters)

        all_entries: list[DirectoryEntry] = []

        for cid, adapter in adapters.items():
            try:
                peers = await adapter.list_peers(
                    account_id=account_id,
                    limit=limit,
                )
                for peer in peers:
                    all_entries.append(DirectoryEntry(
                        id=peer.get("id", ""),
                        name=peer.get("name", ""),
                        channel_id=cid,
                        account_id=peer.get("account_id", account_id),
                        type="user",
                        avatar_url=peer.get("avatar_url", ""),
                        metadata=peer,
                    ))
            except Exception as exc:
                log.error("directory_list_peers_error", extra={
                    "channel_id": cid,
                    "error": str(exc),
                })

        return all_entries[:limit]

    async def list_groups(
        self,
        *,
        channel_id: str = "",
        account_id: str = "",
        limit: int = 100,
    ) -> list[DirectoryEntry]:
        """List groups across channels."""
        if channel_id and channel_id in self._adapters:
            adapters = {channel_id: self._adapters[channel_id]}
        else:
            adapters = dict(self._adapters)

        all_entries: list[DirectoryEntry] = []

        for cid, adapter in adapters.items():
            try:
                groups = await adapter.list_groups(
                    account_id=account_id,
                    limit=limit,
                )
                for group in groups:
                    all_entries.append(DirectoryEntry(
                        id=group.get("id", ""),
                        name=group.get("name", ""),
                        channel_id=cid,
                        account_id=group.get("account_id", account_id),
                        type="group",
                        metadata=group,
                    ))
            except Exception as exc:
                log.error("directory_list_groups_error", extra={
                    "channel_id": cid,
                    "error": str(exc),
                })

        return all_entries[:limit]

    async def list_group_members(
        self,
        channel_id: str,
        group_id: str,
        *,
        account_id: str = "",
    ) -> list[DirectoryEntry]:
        """List members of a specific group."""
        adapter = self._adapters.get(channel_id)
        if not adapter:
            return []

        try:
            members = await adapter.list_group_members(
                group_id,
                account_id=account_id,
            )
            return [
                DirectoryEntry(
                    id=m.get("id", ""),
                    name=m.get("name", ""),
                    channel_id=channel_id,
                    type="user",
                    metadata=m,
                )
                for m in members
            ]
        except Exception as exc:
            log.error("directory_list_members_error", extra={
                "channel_id": channel_id,
                "group_id": group_id,
                "error": str(exc),
            })
            return []

    async def search(
        self,
        query: str,
        *,
        channel_id: str = "",
        limit: int = 50,
    ) -> list[DirectoryEntry]:
        """Search across peers and groups."""
        query_lower = query.lower()

        peers = await self.list_peers(channel_id=channel_id, limit=100)
        groups = await self.list_groups(channel_id=channel_id, limit=100)

        results: list[DirectoryEntry] = []
        for entry in [*peers, *groups]:
            if (
                query_lower in entry.name.lower()
                or query_lower in entry.id.lower()
            ):
                results.append(entry)

        return results[:limit]

    def registered_channels(self) -> list[str]:
        """List channels with registered directory adapters."""
        return list(self._adapters.keys())

    def clear(self) -> None:
        """Clear all adapters (for testing)."""
        self._adapters.clear()


# =============================================================================
# SINGLETON
# =============================================================================

_directory: ChannelDirectory | None = None


def get_channel_directory() -> ChannelDirectory:
    """Get or create the global ChannelDirectory singleton."""
    global _directory
    if _directory is None:
        _directory = ChannelDirectory()
    return _directory


def reset_channel_directory() -> None:
    """Reset the global directory (for testing)."""
    global _directory
    _directory = None
