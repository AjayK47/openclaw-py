"""Discord channel integration via discord.py.

Provides:
    - DiscordChannel: The channel plugin implementation
    - Discord bot setup, inbound handling, outbound sending
    - Adapter support for outbound, mentions, groups, typing, actions
"""

from openclaw.channels.discord.channel import DiscordChannel

__all__ = ["DiscordChannel"]
