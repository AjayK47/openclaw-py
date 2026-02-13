"""
Gateway State: Runtime state and client tracking
==================================================

This module manages the live state of the gateway server:
- Connected WebSocket clients
- Presence tracking (who's online)
- Health snapshot versioning
- Event sequence numbers for broadcast ordering

Reference:
    - reference-repo/src/gateway/server/ws-types.ts     (GatewayWsClient)
    - reference-repo/src/gateway/server/health-state.ts  (health/presence versioning)
    - reference-repo/src/gateway/server-broadcast.ts     (broadcasting)
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from starlette.websockets import WebSocket

from openclaw.gateway.protocol import (
    MAX_BUFFERED_BYTES,
    ConnectParams,
    make_event,
)
from openclaw.infra import get_logger

log = get_logger("gateway")


# =============================================================================
# CLIENT TRACKING
# =============================================================================

@dataclass
class GatewayWsClient:
    """A connected WebSocket client.

    Reference: GatewayWsClient in ws-types.ts
    """
    socket: WebSocket
    connect: ConnectParams
    conn_id: str
    presence_key: str | None = None
    client_ip: str | None = None
    connected_at: float = field(default_factory=time.time)


# =============================================================================
# GATEWAY RUNTIME STATE
# =============================================================================

class GatewayState:
    """
    Holds all runtime state for the gateway server.

    Reference:
        - createGatewayRuntimeState() in server-runtime-state.ts
        - health-state.ts (presence/health versioning)
        - server-broadcast.ts (broadcasting)
    """

    def __init__(self) -> None:
        # Connected clients
        self.clients: dict[str, GatewayWsClient] = {}

        # Presence tracking
        self.presence: list[dict[str, Any]] = []
        self._presence_version: int = 1
        self._health_version: int = 1

        # Event sequence counter (for broadcast ordering)
        self._event_seq: int = 0

        # Server start time
        self._started_at: float = time.time()

    # --- Client management ---

    def add_client(self, client: GatewayWsClient) -> None:
        """Register a newly connected client."""
        self.clients[client.conn_id] = client
        self._presence_version += 1
        log.info(
            "client_connected",
            conn_id=client.conn_id,
            client_id=client.connect.client.id if client.connect else "unknown",
            total_clients=len(self.clients),
        )

    def remove_client(self, conn_id: str) -> GatewayWsClient | None:
        """Unregister a disconnected client."""
        client = self.clients.pop(conn_id, None)
        if client:
            self._presence_version += 1
            log.info(
                "client_disconnected",
                conn_id=conn_id,
                total_clients=len(self.clients),
            )
        return client

    def get_client(self, conn_id: str) -> GatewayWsClient | None:
        """Get a client by connection ID."""
        return self.clients.get(conn_id)

    @property
    def client_count(self) -> int:
        return len(self.clients)

    # --- Presence & Health versioning ---
    # Reference: health-state.ts

    @property
    def presence_version(self) -> int:
        return self._presence_version

    @property
    def health_version(self) -> int:
        return self._health_version

    def increment_presence_version(self) -> int:
        self._presence_version += 1
        return self._presence_version

    def increment_health_version(self) -> int:
        self._health_version += 1
        return self._health_version

    @property
    def uptime_ms(self) -> int:
        """Server uptime in milliseconds."""
        return int((time.time() - self._started_at) * 1000)

    # --- Broadcasting ---
    # Reference: server-broadcast.ts

    async def broadcast(
        self,
        event: str,
        payload: Any = None,
        *,
        drop_if_slow: bool = False,
        state_version: dict[str, int] | None = None,
        target_conn_ids: set[str] | None = None,
    ) -> None:
        """Broadcast an event to all (or targeted) connected clients.

        Reference: createGatewayBroadcaster() in server-broadcast.ts

        Args:
            event: Event name (e.g., "presence", "tick", "agent")
            payload: Event payload data
            drop_if_slow: If True, skip slow clients instead of disconnecting
            state_version: Optional presence/health version for state sync
            target_conn_ids: If set, only send to these specific connections
        """
        # Only increment seq for non-targeted broadcasts
        seq = None
        if target_conn_ids is None:
            self._event_seq += 1
            seq = self._event_seq

        frame = make_event(event, payload, seq=seq, state_version=state_version)
        frame_json = json.dumps(frame)

        clients_to_remove: list[str] = []

        for conn_id, client in self.clients.items():
            # Skip if targeted and not in target set
            if target_conn_ids is not None and conn_id not in target_conn_ids:
                continue

            try:
                await client.socket.send_json(frame)
            except Exception:
                # Client disconnected or errored
                clients_to_remove.append(conn_id)

        # Clean up disconnected clients
        for conn_id in clients_to_remove:
            self.remove_client(conn_id)

    async def broadcast_presence(self) -> None:
        """Broadcast current presence to all clients.

        Reference: presence broadcast in ws-connection.ts on disconnect
        """
        await self.broadcast(
            "presence",
            {"presence": self.presence},
            drop_if_slow=True,
            state_version={
                "presence": self._presence_version,
                "health": self._health_version,
            },
        )

    def build_snapshot(self, *, config_path: str | None = None) -> dict[str, Any]:
        """Build a gateway state snapshot for hello-ok.

        Reference: buildGatewaySnapshot() in health-state.ts
        """
        return {
            "presence": self.presence,
            "health": {},
            "stateVersion": {
                "presence": self._presence_version,
                "health": self._health_version,
            },
            "uptimeMs": self.uptime_ms,
            "configPath": config_path,
            "sessionDefaults": {
                "defaultAgentId": "main",
                "mainKey": "main",
                "mainSessionKey": "main:webchat:anonymous",
                "scope": "per-sender",
            },
        }
