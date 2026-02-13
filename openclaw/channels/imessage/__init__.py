"""
iMessage Channel Plugin
=========================

Supports two backends:
  1. imsg CLI binary (JSON-RPC over stdio) — direct macOS Messages DB access
  2. BlueBubbles REST API — remote macOS via BlueBubbles companion app

Reference:
    reference-repo/extensions/imessage/
    reference-repo/extensions/bluebubbles/
"""

from openclaw.channels.imessage.channel import IMessageChannel

__all__ = ["IMessageChannel"]
