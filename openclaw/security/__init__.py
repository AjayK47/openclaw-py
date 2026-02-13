"""
Security: DM Pairing, Allowlists, Access Control
==================================================

Provides:
    - DM pairing flow (code generation → approval → allowlist add)
    - Per-channel allowlists (JSON file storage)
    - Access checking for inbound messages

Reference:
    reference-repo/src/pairing/pairing-store.ts
    reference-repo/src/pairing/pairing-messages.ts
    reference-repo/src/security/
"""

from openclaw.security.allowlist import (
    read_allowlist,
    add_to_allowlist,
    remove_from_allowlist,
    is_allowed,
)
from openclaw.security.pairing import (
    PairingRequest,
    create_pairing_request,
    approve_pairing,
    get_pending_pairings,
    build_pairing_reply,
)

__all__ = [
    "read_allowlist",
    "add_to_allowlist",
    "remove_from_allowlist",
    "is_allowed",
    "PairingRequest",
    "create_pairing_request",
    "approve_pairing",
    "get_pending_pairings",
    "build_pairing_reply",
]
