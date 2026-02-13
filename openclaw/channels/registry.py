"""
Channel Registry: Manages channel plugin lifecycle
=====================================================

The registry is responsible for:
1. Registering channel plugins (Telegram, Discord, etc.)
2. Starting/stopping channels on gateway startup/shutdown
3. Looking up channels by ID
4. Providing status snapshots for the Control UI

Reference:
    reference-repo/src/channels/plugins/index.ts → listChannelPlugins()
    reference-repo/src/channels/registry.ts → CHAT_CHANNEL_ORDER
    reference-repo/src/channels/dock.ts → ChannelDock
"""

from __future__ import annotations

from typing import Any

from openclaw.channels.base import (
    ChannelPlugin,
    ChannelState,
    ChannelStatus,
    InboundMessage,
    OnInboundMessageFn,
)
from openclaw.infra import get_logger

log = get_logger("channels")


# Canonical channel ordering (matches reference-repo/src/channels/registry.ts)
CHANNEL_ORDER = [
    "webchat", "telegram", "whatsapp", "discord", "slack", "signal",
    "imessage", "googlechat", "msteams", "matrix", "irc", "twitch", "line",
]

# Aliases for channel IDs
CHANNEL_ALIASES: dict[str, str] = {
    "tg": "telegram",
    "wa": "whatsapp",
    "dc": "discord",
    "sl": "slack",
    "sig": "signal",
    "web": "webchat",
    "im": "imessage",
    "imsg": "imessage",
    "bb": "imessage",
    "bluebubbles": "imessage",
    "gc": "googlechat",
    "teams": "msteams",
    "mx": "matrix",
}


class ChannelRegistry:
    """Manages all registered channel plugins.

    Reference: PluginRegistry.channels + channel manager lifecycle
    """

    def __init__(self) -> None:
        self._plugins: dict[str, ChannelPlugin] = {}
        self._status: dict[str, ChannelStatus] = {}
        self._on_message: OnInboundMessageFn | None = None

    # --- Registration ---

    def register(self, plugin: ChannelPlugin) -> None:
        """Register a channel plugin."""
        channel_id = plugin.id
        if channel_id in self._plugins:
            log.warn("channel_already_registered", channel_id=channel_id)
            return

        self._plugins[channel_id] = plugin
        self._status[channel_id] = ChannelStatus(
            channel_id=channel_id,
            enabled=plugin.is_enabled(),
            configured=plugin.is_configured(),
        )
        log.info("channel_registered", channel_id=channel_id, label=plugin.meta.label)

    def unregister(self, channel_id: str) -> None:
        """Unregister a channel plugin."""
        self._plugins.pop(channel_id, None)
        self._status.pop(channel_id, None)

    # --- Lookup ---

    def get(self, channel_id: str) -> ChannelPlugin | None:
        """Get a channel plugin by ID (supports aliases)."""
        normalized = normalize_channel_id(channel_id)
        return self._plugins.get(normalized)

    def list_plugins(self) -> list[ChannelPlugin]:
        """List all registered plugins in canonical order."""
        ordered = []
        for cid in CHANNEL_ORDER:
            if cid in self._plugins:
                ordered.append(self._plugins[cid])
        # Add any not in the canonical order
        for cid, plugin in self._plugins.items():
            if cid not in CHANNEL_ORDER:
                ordered.append(plugin)
        return ordered

    def list_channel_ids(self) -> list[str]:
        """List all registered channel IDs."""
        return [p.id for p in self.list_plugins()]

    # --- Lifecycle ---

    async def start_all(self, on_message: OnInboundMessageFn) -> None:
        """Start all enabled and configured channels.

        Args:
            on_message: The auto-reply callback to invoke on inbound messages
        """
        self._on_message = on_message

        for channel_id, plugin in self._plugins.items():
            if not plugin.is_enabled():
                self._status[channel_id].state = ChannelState.DISABLED
                log.info("channel_disabled", channel_id=channel_id)
                continue

            if not plugin.is_configured():
                self._status[channel_id].state = ChannelState.STOPPED
                log.warn("channel_not_configured", channel_id=channel_id)
                continue

            await self._start_channel(channel_id, plugin)

    async def stop_all(self) -> None:
        """Stop all running channels."""
        for channel_id, plugin in self._plugins.items():
            status = self._status.get(channel_id)
            if status and status.state == ChannelState.RUNNING:
                await self._stop_channel(channel_id, plugin)

    async def _start_channel(self, channel_id: str, plugin: ChannelPlugin) -> None:
        """Start a single channel."""
        status = self._status[channel_id]
        status.state = ChannelState.STARTING

        try:
            await plugin.start(self._dispatch_message)
            status.state = ChannelState.RUNNING
            status.connected = True
            log.info("channel_started", channel_id=channel_id)
        except Exception as e:
            status.state = ChannelState.ERROR
            status.error = str(e)
            log.error("channel_start_failed", channel_id=channel_id, error=str(e))

    async def _stop_channel(self, channel_id: str, plugin: ChannelPlugin) -> None:
        """Stop a single channel."""
        try:
            await plugin.stop()
            status = self._status[channel_id]
            status.state = ChannelState.STOPPED
            status.connected = False
            log.info("channel_stopped", channel_id=channel_id)
        except Exception as e:
            log.error("channel_stop_failed", channel_id=channel_id, error=str(e))

    async def _dispatch_message(self, message: InboundMessage) -> None:
        """Dispatch an inbound message to the auto-reply engine."""
        if self._on_message:
            await self._on_message(message)
        else:
            log.warn("no_message_handler", channel=message.channel)

    # --- Status ---

    def get_status(self, channel_id: str) -> ChannelStatus | None:
        normalized = normalize_channel_id(channel_id)
        return self._status.get(normalized)

    def get_all_status(self) -> dict[str, dict[str, Any]]:
        """Get status of all channels as a dict (for API responses)."""
        result = {}
        for cid, status in self._status.items():
            plugin = self._plugins.get(cid)
            result[cid] = {
                "state": status.state.value,
                "enabled": status.enabled,
                "configured": status.configured,
                "connected": status.connected,
                "error": status.error,
                "label": plugin.meta.label if plugin else cid,
            }
        return result


# =============================================================================
# HELPERS
# =============================================================================

def normalize_channel_id(raw: str) -> str:
    """Normalize a channel ID (resolve aliases, lowercase).

    Reference: normalizeAnyChannelId() in registry.ts
    """
    normalized = raw.strip().lower()
    return CHANNEL_ALIASES.get(normalized, normalized)


# =============================================================================
# SINGLETON
# =============================================================================

_registry: ChannelRegistry | None = None


def get_channel_registry() -> ChannelRegistry:
    """Get the global channel registry singleton."""
    global _registry
    if _registry is None:
        _registry = ChannelRegistry()
    return _registry
