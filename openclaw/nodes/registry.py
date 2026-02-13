"""
Node Registry: Track connected remote device nodes
=====================================================

Manages the lifecycle of connected node devices:
  - Register on WebSocket connect (role="node")
  - Unregister on WebSocket close
  - Lookup by nodeId or connId
  - Invoke commands on nodes (async request/response)
  - Send events to specific nodes

Reference:
    reference-repo/src/gateway/node-registry.ts
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from openclaw.infra import get_logger

log = get_logger("nodes.registry")


@dataclass
class NodeSession:
    """A connected remote node device.

    Reference: NodeSession in node-registry.ts
    """
    node_id: str
    conn_id: str
    display_name: str = ""
    platform: str = ""          # "ios", "android", "darwin", "linux", etc.
    version: str = ""
    device_family: str = ""     # "iPhone", "Mac", etc.
    model_identifier: str = ""
    remote_ip: str = ""
    caps: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)   # Declared capabilities
    permissions: dict[str, bool] = field(default_factory=dict)
    path_env: str = ""
    connected_at: float = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodeId": self.node_id,
            "connId": self.conn_id,
            "displayName": self.display_name,
            "platform": self.platform,
            "version": self.version,
            "deviceFamily": self.device_family,
            "modelIdentifier": self.model_identifier,
            "caps": self.caps,
            "commands": self.commands,
            "permissions": self.permissions,
            "connected": True,
            "connectedAtMs": int(self.connected_at * 1000),
        }


@dataclass
class PendingInvoke:
    """An in-flight invoke request waiting for a node response."""
    request_id: str
    node_id: str
    command: str
    future: asyncio.Future[dict[str, Any]]
    timer: asyncio.TimerHandle | None = None


class NodeRegistry:
    """Central registry for connected node devices.

    Reference: NodeRegistry class in node-registry.ts
    """

    def __init__(self) -> None:
        self._nodes_by_id: dict[str, NodeSession] = {}
        self._nodes_by_conn: dict[str, str] = {}  # conn_id → node_id
        self._pending_invokes: dict[str, PendingInvoke] = {}
        self._send_callbacks: dict[str, Any] = {}  # conn_id → send function

    # ── Registration ───────────────────────────────────────────────

    def register(
        self,
        *,
        node_id: str,
        conn_id: str,
        send_fn: Any = None,
        display_name: str = "",
        platform: str = "",
        version: str = "",
        device_family: str = "",
        model_identifier: str = "",
        remote_ip: str = "",
        caps: list[str] | None = None,
        commands: list[str] | None = None,
        permissions: dict[str, bool] | None = None,
        path_env: str = "",
    ) -> NodeSession:
        """Register a new node device.

        Reference: register() in node-registry.ts
        """
        session = NodeSession(
            node_id=node_id,
            conn_id=conn_id,
            display_name=display_name,
            platform=platform,
            version=version,
            device_family=device_family,
            model_identifier=model_identifier,
            remote_ip=remote_ip,
            caps=caps or [],
            commands=commands or [],
            permissions=permissions or {},
            path_env=path_env,
            connected_at=time.time(),
        )

        self._nodes_by_id[node_id] = session
        self._nodes_by_conn[conn_id] = node_id

        if send_fn:
            self._send_callbacks[conn_id] = send_fn

        log.info(
            "node_registered",
            node_id=node_id,
            platform=platform,
            commands_count=len(session.commands),
        )
        return session

    def unregister(self, conn_id: str) -> str | None:
        """Unregister a node when its WebSocket closes.

        Reference: unregister() in node-registry.ts
        Rejects all pending invokes for this node.
        """
        node_id = self._nodes_by_conn.pop(conn_id, None)
        if not node_id:
            return None

        self._nodes_by_id.pop(node_id, None)
        self._send_callbacks.pop(conn_id, None)

        # Reject all pending invokes for this node
        to_reject = [
            rid for rid, p in self._pending_invokes.items()
            if p.node_id == node_id
        ]
        for rid in to_reject:
            pending = self._pending_invokes.pop(rid)
            if pending.timer:
                pending.timer.cancel()
            if not pending.future.done():
                pending.future.set_result({
                    "ok": False,
                    "error": {"code": "DISCONNECTED", "message": "node disconnected"},
                })

        log.info("node_unregistered", node_id=node_id, rejected=len(to_reject))
        return node_id

    # ── Lookup ─────────────────────────────────────────────────────

    def get(self, node_id: str) -> NodeSession | None:
        """Get a node session by ID."""
        return self._nodes_by_id.get(node_id)

    def get_by_conn(self, conn_id: str) -> NodeSession | None:
        """Get a node session by connection ID."""
        node_id = self._nodes_by_conn.get(conn_id)
        return self._nodes_by_id.get(node_id) if node_id else None

    def list_connected(self) -> list[NodeSession]:
        """List all currently connected nodes."""
        return list(self._nodes_by_id.values())

    def is_connected(self, node_id: str) -> bool:
        """Check if a node is currently connected."""
        return node_id in self._nodes_by_id

    # ── Invoke ─────────────────────────────────────────────────────

    async def invoke(
        self,
        *,
        node_id: str,
        command: str,
        params: dict[str, Any] | None = None,
        timeout_ms: int = 30000,
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        """Send an invoke request to a node and wait for the result.

        Reference: invoke() in node-registry.ts

        Returns:
            {ok: bool, payload?, error?}
        """
        session = self._nodes_by_id.get(node_id)
        if not session:
            return {
                "ok": False,
                "error": {"code": "NOT_CONNECTED", "message": f"node {node_id} not connected"},
            }

        send_fn = self._send_callbacks.get(session.conn_id)
        if not send_fn:
            return {
                "ok": False,
                "error": {"code": "UNAVAILABLE", "message": "no send channel for node"},
            }

        request_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()

        # Setup timeout
        def _on_timeout() -> None:
            pending = self._pending_invokes.pop(request_id, None)
            if pending and not pending.future.done():
                pending.future.set_result({
                    "ok": False,
                    "error": {"code": "TIMEOUT", "message": f"invoke timed out after {timeout_ms}ms"},
                })

        timer = loop.call_later(timeout_ms / 1000, _on_timeout)

        self._pending_invokes[request_id] = PendingInvoke(
            request_id=request_id,
            node_id=node_id,
            command=command,
            future=future,
            timer=timer,
        )

        # Send the invoke request event to the node
        import json
        event_payload = {
            "type": "event",
            "event": "node.invoke.request",
            "payload": {
                "id": request_id,
                "nodeId": node_id,
                "command": command,
                "paramsJSON": json.dumps(params) if params else None,
                "timeoutMs": timeout_ms,
                "idempotencyKey": idempotency_key or None,
            },
        }

        try:
            await send_fn(json.dumps(event_payload))
        except Exception as exc:
            self._pending_invokes.pop(request_id, None)
            timer.cancel()
            return {
                "ok": False,
                "error": {"code": "SEND_FAILED", "message": str(exc)},
            }

        log.debug("node_invoke_sent", node_id=node_id, command=command, request_id=request_id)
        return await future

    def handle_invoke_result(
        self,
        *,
        request_id: str,
        node_id: str,
        ok: bool,
        payload: Any = None,
        payload_json: str | None = None,
        error: dict[str, str] | None = None,
    ) -> bool:
        """Handle a node's invoke result.

        Reference: handleInvokeResult() in node-registry.ts
        """
        pending = self._pending_invokes.pop(request_id, None)
        if not pending:
            log.debug("invoke_result_orphaned", request_id=request_id)
            return False

        if pending.node_id != node_id:
            log.warning("invoke_result_node_mismatch", expected=pending.node_id, got=node_id)
            return False

        if pending.timer:
            pending.timer.cancel()

        import json
        result_payload = payload
        if payload_json:
            try:
                result_payload = json.loads(payload_json)
            except json.JSONDecodeError:
                result_payload = payload_json

        if not pending.future.done():
            pending.future.set_result({
                "ok": ok,
                "payload": result_payload,
                "error": error,
            })

        log.debug("node_invoke_result", request_id=request_id, ok=ok)
        return True

    # ── Events ─────────────────────────────────────────────────────

    async def send_event(
        self,
        node_id: str,
        event: str,
        payload: Any = None,
    ) -> bool:
        """Send an event to a specific connected node."""
        session = self._nodes_by_id.get(node_id)
        if not session:
            return False

        send_fn = self._send_callbacks.get(session.conn_id)
        if not send_fn:
            return False

        import json
        msg = json.dumps({
            "type": "event",
            "event": event,
            "payload": payload,
        })
        try:
            await send_fn(msg)
            return True
        except Exception:
            return False

    # ── Status ─────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        return {
            "connectedNodes": len(self._nodes_by_id),
            "pendingInvokes": len(self._pending_invokes),
            "nodes": [s.to_dict() for s in self._nodes_by_id.values()],
        }
