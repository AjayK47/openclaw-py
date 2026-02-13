"""Slack channel integration via slack-bolt.

Provides:
    - SlackChannel: The channel plugin implementation
    - Socket Mode for real-time events
    - Dual-token support (bot + user tokens)
"""

from openclaw.channels.slack.channel import SlackChannel

__all__ = ["SlackChannel"]
