"""WhatsApp channel integration via Meta Cloud API.

Provides:
    - WhatsAppChannel: The channel plugin implementation
    - Meta Cloud API client for sending/receiving
    - Webhook receiver for inbound messages
"""

from openclaw.channels.whatsapp.channel import WhatsAppChannel

__all__ = ["WhatsAppChannel"]
