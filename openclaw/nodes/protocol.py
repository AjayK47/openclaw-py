"""
Node Invoke Protocol: Request/result types
============================================

Defines the data structures for node command invocation.

Reference:
    reference-repo/src/gateway/protocol/schema/nodes.ts
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class NodeInvokeRequest:
    """A command invocation request sent to a node.

    Reference: NodeInvokeParamsSchema in protocol/schema/nodes.ts
    """
    id: str                         # Unique request UUID
    node_id: str                    # Target node
    command: str                    # Command to execute (e.g., "camera.snap")
    params: dict[str, Any] = field(default_factory=dict)
    params_json: str | None = None  # Serialized params
    timeout_ms: int = 30000
    idempotency_key: str = ""

    def to_event_payload(self) -> dict[str, Any]:
        """Convert to the event payload format sent over WebSocket."""
        import json
        return {
            "id": self.id,
            "nodeId": self.node_id,
            "command": self.command,
            "paramsJSON": self.params_json or (json.dumps(self.params) if self.params else None),
            "timeoutMs": self.timeout_ms,
            "idempotencyKey": self.idempotency_key or None,
        }


@dataclass
class NodeInvokeResult:
    """A result returned by a node after executing a command.

    Reference: NodeInvokeResultParamsSchema in protocol/schema/nodes.ts
    """
    id: str                             # Request ID (matches NodeInvokeRequest.id)
    node_id: str                        # Node that executed the command
    ok: bool = True                     # Success/failure
    payload: Any = None                 # Result data
    payload_json: str | None = None     # Serialized result
    error: dict[str, str] | None = None # Error details if ok=False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "nodeId": self.node_id,
            "ok": self.ok,
        }
        if self.payload is not None:
            d["payload"] = self.payload
        if self.payload_json:
            d["payloadJSON"] = self.payload_json
        if self.error:
            d["error"] = self.error
        return d


@dataclass
class NodeEventParams:
    """An event sent by a node to the gateway.

    Reference: NodeEventParamsSchema in protocol/schema/nodes.ts
    """
    event: str                          # Event type (e.g., "voice.transcript")
    payload: Any = None
    payload_json: str | None = None

    # Known node event types
    VOICE_TRANSCRIPT = "voice.transcript"
    AGENT_REQUEST = "agent.request"
    CHAT_SUBSCRIBE = "chat.subscribe"
    CHAT_UNSUBSCRIBE = "chat.unsubscribe"
    EXEC_STARTED = "exec.started"
    EXEC_FINISHED = "exec.finished"
    EXEC_DENIED = "exec.denied"


@dataclass
class NodeListEntry:
    """A node entry for node.list responses.

    Reference: NodeListNode in nodes-utils.ts
    """
    node_id: str
    display_name: str = ""
    platform: str = ""
    version: str = ""
    device_family: str = ""
    model_identifier: str = ""
    remote_ip: str = ""
    caps: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    permissions: dict[str, bool] = field(default_factory=dict)
    paired: bool = False
    connected: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodeId": self.node_id,
            "displayName": self.display_name,
            "platform": self.platform,
            "version": self.version,
            "deviceFamily": self.device_family,
            "modelIdentifier": self.model_identifier,
            "caps": self.caps,
            "commands": self.commands,
            "permissions": self.permissions,
            "paired": self.paired,
            "connected": self.connected,
        }
