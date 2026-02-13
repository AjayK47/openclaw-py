"""Multi-account support per channel.

Reference: Account management in reference-repo/src/channels/plugins/types.adapters.ts

Allows each channel to manage multiple accounts (e.g., multiple Telegram bots,
multiple WhatsApp phone numbers). Each account has its own config, state, and
lifecycle.

Architecture:
  - AccountEntry: Config + runtime state for a single account
  - MultiAccountManager: Registry + lifecycle for per-channel accounts
  - Channels that support multi-account implement ChannelConfigAdapter.list_accounts()
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

from openclaw.channels.base import (
    ChannelState,
    ChannelStatus,
    InboundMessage,
    OnInboundMessageFn,
)

log = logging.getLogger(__name__)


@dataclass
class AccountEntry:
    """A single account within a channel.

    Reference: Account concept from ChannelConfigAdapter
    """
    account_id: str
    channel_id: str
    label: str = ""
    config: dict[str, Any] = field(default_factory=dict)
    state: ChannelState = ChannelState.STOPPED
    enabled: bool = True
    error: str = ""
    last_message_at: float = 0.0
    connected: bool = False
    # Runtime handle (channel-specific monitor/client)
    handle: Any = None


class MultiAccountManager:
    """Manages multiple accounts per channel.

    Reference: Account lifecycle in reference-repo channels

    Each channel can register multiple accounts. The manager handles:
      - Account registration and lookup
      - Starting/stopping individual accounts
      - Routing messages to the correct account
      - Status reporting
    """

    def __init__(self) -> None:
        self._accounts: dict[str, dict[str, AccountEntry]] = {}  # channel_id -> account_id -> entry
        self._start_fn: dict[str, Callable[..., Awaitable[None]]] = {}  # channel_id -> start_account_fn
        self._stop_fn: dict[str, Callable[..., Awaitable[None]]] = {}   # channel_id -> stop_account_fn

    # ---- Registration ----

    def register_channel(
        self,
        channel_id: str,
        *,
        start_account_fn: Callable[..., Awaitable[None]] | None = None,
        stop_account_fn: Callable[..., Awaitable[None]] | None = None,
    ) -> None:
        """Register a channel for multi-account support.

        Args:
            channel_id: Channel identifier
            start_account_fn: Async function(account_entry, on_message) to start an account
            stop_account_fn: Async function(account_entry) to stop an account
        """
        if channel_id not in self._accounts:
            self._accounts[channel_id] = {}
        if start_account_fn:
            self._start_fn[channel_id] = start_account_fn
        if stop_account_fn:
            self._stop_fn[channel_id] = stop_account_fn

    def add_account(
        self,
        channel_id: str,
        account_id: str,
        *,
        label: str = "",
        config: dict[str, Any] | None = None,
        enabled: bool = True,
    ) -> AccountEntry:
        """Add an account to a channel.

        Returns the created AccountEntry.
        """
        if channel_id not in self._accounts:
            self._accounts[channel_id] = {}

        entry = AccountEntry(
            account_id=account_id,
            channel_id=channel_id,
            label=label or account_id,
            config=config or {},
            enabled=enabled,
        )
        self._accounts[channel_id][account_id] = entry

        log.info("account_added", extra={
            "channel_id": channel_id,
            "account_id": account_id,
        })
        return entry

    def remove_account(self, channel_id: str, account_id: str) -> bool:
        """Remove an account from a channel."""
        accounts = self._accounts.get(channel_id, {})
        if account_id in accounts:
            del accounts[account_id]
            return True
        return False

    # ---- Lookup ----

    def get_account(self, channel_id: str, account_id: str) -> AccountEntry | None:
        """Get a specific account."""
        return self._accounts.get(channel_id, {}).get(account_id)

    def list_accounts(self, channel_id: str) -> list[AccountEntry]:
        """List all accounts for a channel."""
        return list(self._accounts.get(channel_id, {}).values())

    def list_all_accounts(self) -> list[AccountEntry]:
        """List all accounts across all channels."""
        return [
            entry
            for channel_accounts in self._accounts.values()
            for entry in channel_accounts.values()
        ]

    def get_default_account(self, channel_id: str) -> AccountEntry | None:
        """Get the first enabled account for a channel (default)."""
        for entry in self._accounts.get(channel_id, {}).values():
            if entry.enabled:
                return entry
        return None

    # ---- Lifecycle ----

    async def start_account(
        self,
        channel_id: str,
        account_id: str,
        on_message: OnInboundMessageFn | None = None,
    ) -> bool:
        """Start a specific account.

        Uses the channel's registered start_account_fn.
        """
        entry = self.get_account(channel_id, account_id)
        if not entry:
            log.error("account_not_found", extra={
                "channel_id": channel_id,
                "account_id": account_id,
            })
            return False

        if not entry.enabled:
            entry.state = ChannelState.DISABLED
            return False

        start_fn = self._start_fn.get(channel_id)
        if not start_fn:
            log.warning("no_start_fn_for_channel", extra={"channel_id": channel_id})
            return False

        entry.state = ChannelState.STARTING
        try:
            await start_fn(entry, on_message)
            entry.state = ChannelState.RUNNING
            entry.connected = True
            entry.error = ""
            log.info("account_started", extra={
                "channel_id": channel_id,
                "account_id": account_id,
            })
            return True
        except Exception as exc:
            entry.state = ChannelState.ERROR
            entry.error = str(exc)
            log.error("account_start_error", extra={
                "channel_id": channel_id,
                "account_id": account_id,
                "error": str(exc),
            })
            return False

    async def stop_account(self, channel_id: str, account_id: str) -> bool:
        """Stop a specific account."""
        entry = self.get_account(channel_id, account_id)
        if not entry:
            return False

        stop_fn = self._stop_fn.get(channel_id)
        if stop_fn:
            try:
                await stop_fn(entry)
            except Exception as exc:
                log.error("account_stop_error", extra={
                    "channel_id": channel_id,
                    "account_id": account_id,
                    "error": str(exc),
                })

        entry.state = ChannelState.STOPPED
        entry.connected = False
        return True

    async def start_all(
        self,
        channel_id: str,
        on_message: OnInboundMessageFn | None = None,
    ) -> int:
        """Start all enabled accounts for a channel.

        Returns number of successfully started accounts.
        """
        started = 0
        for entry in self._accounts.get(channel_id, {}).values():
            if entry.enabled and entry.state != ChannelState.RUNNING:
                ok = await self.start_account(channel_id, entry.account_id, on_message)
                if ok:
                    started += 1
        return started

    async def stop_all(self, channel_id: str) -> int:
        """Stop all running accounts for a channel."""
        stopped = 0
        for entry in self._accounts.get(channel_id, {}).values():
            if entry.state == ChannelState.RUNNING:
                await self.stop_account(channel_id, entry.account_id)
                stopped += 1
        return stopped

    # ---- Status ----

    def get_status(self, channel_id: str) -> list[dict[str, Any]]:
        """Get status of all accounts for a channel."""
        return [
            {
                "account_id": e.account_id,
                "label": e.label,
                "state": e.state.value,
                "enabled": e.enabled,
                "connected": e.connected,
                "error": e.error,
                "last_message_at": e.last_message_at,
            }
            for e in self._accounts.get(channel_id, {}).values()
        ]

    def summary(self) -> dict[str, Any]:
        """Get a summary of all managed accounts."""
        result: dict[str, Any] = {}
        for channel_id, accounts in self._accounts.items():
            result[channel_id] = {
                "total": len(accounts),
                "running": sum(1 for a in accounts.values() if a.state == ChannelState.RUNNING),
                "accounts": [a.account_id for a in accounts.values()],
            }
        return result

    def clear(self) -> None:
        """Clear all accounts (for testing)."""
        self._accounts.clear()
        self._start_fn.clear()
        self._stop_fn.clear()


# =============================================================================
# SINGLETON
# =============================================================================

_manager: MultiAccountManager | None = None


def get_multi_account_manager() -> MultiAccountManager:
    """Get or create the global MultiAccountManager singleton."""
    global _manager
    if _manager is None:
        _manager = MultiAccountManager()
    return _manager


def reset_multi_account_manager() -> None:
    """Reset the global manager (for testing)."""
    global _manager
    _manager = None
