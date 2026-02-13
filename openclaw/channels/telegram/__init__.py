"""Telegram channel integration via aiogram.

Provides:
    - TelegramChannel: The channel plugin implementation
    - Telegram bot setup, inbound handling, outbound sending
    - Markdown → Telegram HTML formatting
    - Group mention gating, DM access control
"""

from openclaw.channels.telegram.channel import TelegramChannel

__all__ = ["TelegramChannel"]
