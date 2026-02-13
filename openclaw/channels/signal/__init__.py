"""Signal channel integration via signal-cli REST API.

Provides:
    - SignalChannel: The channel plugin implementation
    - HTTP-based communication with signal-cli REST daemon
"""

from openclaw.channels.signal.channel import SignalChannel

__all__ = ["SignalChannel"]
