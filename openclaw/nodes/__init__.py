"""
Nodes: Remote device management and tool execution
=====================================================

Provides:
  - Node device registry (register/unregister/lookup connected nodes)
  - Node invoke protocol (gateway → node → result)
  - Platform-specific command allowlists (iOS/Android/macOS/Linux)
  - Device identity (Ed25519 keypairs, signature verification)
  - Device pairing flow (request → approve/reject → token)

Reference:
    reference-repo/src/gateway/node-registry.ts
    reference-repo/src/gateway/node-command-policy.ts
    reference-repo/src/gateway/server-methods/nodes.ts
    reference-repo/src/infra/device-identity.ts
    reference-repo/src/infra/device-pairing.ts
"""

from openclaw.nodes.registry import NodeRegistry, NodeSession
from openclaw.nodes.command_policy import (
    is_command_allowed,
    resolve_command_allowlist,
)
from openclaw.nodes.protocol import NodeInvokeRequest, NodeInvokeResult
from openclaw.nodes.identity import DeviceIdentity, verify_device_signature
from openclaw.nodes.pairing import DevicePairing

__all__ = [
    "NodeRegistry",
    "NodeSession",
    "NodeInvokeRequest",
    "NodeInvokeResult",
    "is_command_allowed",
    "resolve_command_allowlist",
    "DeviceIdentity",
    "verify_device_signature",
    "DevicePairing",
]
