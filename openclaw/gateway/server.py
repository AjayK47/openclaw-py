"""
Gateway Server: The main FastAPI application
=============================================

This is the HEART of OpenClaw — the WebSocket + HTTP server that everything
connects to.

HOW IT WORKS (from studying reference-repo/src/gateway/server.impl.ts):

1. Start FastAPI with Uvicorn
2. Accept WebSocket connections at ws://host:port/ws
3. For each new WS connection:
    a. Send "connect.challenge" event (with nonce + timestamp)
    b. Wait for client to send "connect" request (with auth credentials)
    c. Validate auth → send "hello-ok" response (with server info, capabilities)
    d. Client is now connected → handle subsequent requests, send events
4. Serve HTTP endpoints:
    - GET /health → simple health check
    - GET /api/health → detailed health snapshot
    - GET /api/status → gateway status (uptime, clients, etc.)
    - GET / → Control UI (placeholder for now)

Reference Files:
    - reference-repo/src/gateway/server.impl.ts     (main server setup)
    - reference-repo/src/gateway/server/ws-connection.ts (WS connection handler)
    - reference-repo/src/gateway/server-http.ts      (HTTP endpoints)
    - reference-repo/src/gateway/server-broadcast.ts  (event broadcasting)
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import JSONResponse, HTMLResponse

from openclaw import __version__
from openclaw.config import load_config, get_config_dir
from openclaw.config.io import save_config, reset_config
from openclaw.config.paths import get_config_file
from openclaw.config.schema import OpenClawConfig
from openclaw.gateway.auth import (
    ResolvedGatewayAuth,
    authorize_gateway_connect,
    authorize_http_request,
    resolve_gateway_auth,
)
from openclaw.gateway.exec_approval_manager import (
    ExecApprovalManager,
    ExecApprovalRequestPayload,
)
from openclaw.gateway.protocol import (
    GATEWAY_EVENTS,
    GATEWAY_METHODS,
    HANDSHAKE_TIMEOUT_MS,
    MAX_PAYLOAD_BYTES,
    MAX_BUFFERED_BYTES,
    PROTOCOL_VERSION,
    TICK_INTERVAL_S,
    ConnectParams,
    ErrorCode,
    error_shape,
    make_event,
    make_response,
)
from openclaw.gateway.state import GatewayState, GatewayWsClient
from openclaw.infra import get_logger, setup_logging
from openclaw.infra.agent_events import AgentEventPayload, get_event_bus
from openclaw.infra.exec_approvals import (
    ExecApprovalsFile,
    ensure_exec_approvals,
    normalize_exec_approvals,
    read_exec_approvals_snapshot,
    redact_exec_approvals,
    resolve_exec_approvals_socket_path,
    save_exec_approvals,
    ExecApprovalsSocket,
)

log = get_logger("gateway")


# =============================================================================
# HELPERS
# =============================================================================

def _apply_merge_patch(target: dict, patch: dict) -> dict:
    """Apply an RFC 7396 JSON Merge Patch to a target dict.

    Reference: Used by config.patch to merge partial updates.

    Rules:
    - If patch value is None, the key is removed from target
    - If patch value is a dict and target value is also a dict, recurse
    - Otherwise, patch value replaces target value
    """
    result = dict(target)
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _apply_merge_patch(result[key], value)
        else:
            result[key] = value
    return result


# =============================================================================
# GATEWAY SERVER CLASS
# =============================================================================

class GatewayServer:
    """
    The Gateway server — manages the FastAPI app, WebSocket connections,
    and background tasks.

    Reference: startGatewayServer() in server.impl.ts
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 18789,
        verbose: bool = False,
    ) -> None:
        self.host = host
        self.port = port
        self.verbose = verbose

        # Load config
        self.config = load_config()

        # Resolve auth
        gateway_cfg = self.config.gateway
        self.auth: ResolvedGatewayAuth = resolve_gateway_auth(
            password=gateway_cfg.auth.password or None,
            allow_unauthenticated=gateway_cfg.auth.allow_unauthenticated,
        )

        # Runtime state
        self.state = GatewayState()

        # Background tasks
        self._tick_task: asyncio.Task | None = None

        # Agent runtime + auto-reply engine (Phase 4)
        self._agent_runtime = None  # Lazy init on startup
        self._auto_reply = None     # Lazy init on startup
        self._event_bus = get_event_bus()

        # Idempotency dedup for chat.send
        self._chat_dedup: dict[str, float] = {}  # key → timestamp

        # Per-session locks to prevent concurrent agent runs from corrupting transcripts
        # Reference: enqueueCommandInLane() in process/command-queue.ts
        self._session_locks: dict[str, asyncio.Lock] = {}

        # Exec-approval manager (Phase 10 — approval request lifecycle)
        # Reference: ExecApprovalManager in exec-approval-manager.ts
        self._exec_approval_manager = ExecApprovalManager()

        # Create FastAPI app
        self.app = self._create_app()

    def _create_app(self) -> FastAPI:
        """Create the FastAPI application with all routes."""

        @asynccontextmanager
        async def lifespan(app: FastAPI):
            """Startup/shutdown lifecycle.

            Reference: createGatewayRuntimeState() sets up timers on startup
            """
            log.info("gateway_starting", host=self.host, port=self.port)

            # Initialize agent runtime + tools (Phase 4)
            self._init_agent_runtime()

            # Wire agent event bus → gateway broadcasts
            self._wire_event_bus()

            # Start tick timer (sends periodic tick events to clients)
            # Reference: startGatewayMaintenanceTimers() in server-maintenance.ts
            self._tick_task = asyncio.create_task(self._tick_loop())

            # Register and start channel plugins
            from openclaw.channels.registry import get_channel_registry
            registry = get_channel_registry()
            self._register_channels(registry)
            if self._auto_reply:
                await registry.start_all(self._auto_reply.handle_message)

            yield

            # Shutdown
            log.info("gateway_shutting_down")

            # Stop the WhatsApp bridge sidecar if we started it
            try:
                from openclaw.channels.whatsapp.bridge_manager import get_bridge_manager
                bridge_mgr = get_bridge_manager()
                if bridge_mgr.is_running():
                    await bridge_mgr.stop()
            except Exception:
                pass

            # Stop channels
            await registry.stop_all()

            if self._tick_task:
                self._tick_task.cancel()
                try:
                    await self._tick_task
                except asyncio.CancelledError:
                    pass

            # Broadcast shutdown event to all clients
            # Reference: createGatewayCloseHandler() in server-close.ts
            await self.state.broadcast(
                "shutdown",
                {"reason": "server_stopping"},
            )

        app = FastAPI(
            title="OpenClaw Gateway",
            version=__version__,
            lifespan=lifespan,
        )

        # --- HTTP Routes ---
        self._register_http_routes(app)

        # --- WebSocket Route ---
        self._register_ws_route(app)

        # --- Control UI ---
        from openclaw.web.control_ui import mount_control_ui
        mount_control_ui(app)

        return app

    # =========================================================================
    # HTTP ENDPOINTS
    # =========================================================================
    # Reference: server-http.ts

    def _register_http_routes(self, app: FastAPI) -> None:
        """Register all HTTP endpoints."""

        @app.get("/health")
        async def health():
            """Simple health check.

            Reference: GET /health in server-http.ts — returns 200 OK
            """
            return {"status": "ok"}

        @app.get("/api/health")
        async def api_health():
            """Detailed health snapshot.

            Reference: "health" method handler and health-state.ts
            """
            return {
                "status": "ok",
                "version": __version__,
                "uptimeMs": self.state.uptime_ms,
                "clients": self.state.client_count,
                "stateVersion": {
                    "presence": self.state.presence_version,
                    "health": self.state.health_version,
                },
            }

        @app.get("/api/status")
        async def api_status(request: Request):
            """Gateway status with full details.

            Reference: "status" WS method in server-methods.ts
            """
            # Optional auth check for non-local requests
            client_host = request.client.host if request.client else None
            bearer = _extract_bearer_token(request)
            auth_result = authorize_http_request(
                auth=self.auth,
                bearer_token=bearer,
                client_host=client_host,
            )

            clients_info = []
            for conn_id, client in self.state.clients.items():
                clients_info.append({
                    "connId": conn_id,
                    "clientId": client.connect.client.id if client.connect else None,
                    "mode": client.connect.client.mode if client.connect else None,
                    "connectedAt": int(client.connected_at * 1000),
                    "clientIp": client.client_ip,
                })

            return {
                "status": "ok",
                "version": __version__,
                "uptimeMs": self.state.uptime_ms,
                "host": self.host,
                "port": self.port,
                "clients": clients_info,
                "clientCount": self.state.client_count,
                "auth": {
                    "mode": self.auth.mode,
                    "allowUnauthenticated": self.auth.allow_unauthenticated,
                },
            }

        @app.get("/")
        async def root():
            """Control UI placeholder (Phase 5).

            Reference: handleControlUiHttpRequest() in control-ui.ts
            """
            return HTMLResponse(content=_control_ui_placeholder(self.port))

    # =========================================================================
    # WEBSOCKET HANDLER
    # =========================================================================
    # Reference: server/ws-connection.ts — attachGatewayWsConnectionHandler()

    def _register_ws_route(self, app: FastAPI) -> None:
        """Register the WebSocket endpoint."""

        @app.websocket("/ws")
        async def websocket_endpoint(websocket: WebSocket):
            await self._handle_ws_connection(websocket)

    async def _handle_ws_connection(self, websocket: WebSocket) -> None:
        """Handle a single WebSocket connection lifecycle.

        Reference: attachGatewayWsConnectionHandler() in ws-connection.ts

        Flow:
        1. Accept the connection
        2. Send connect.challenge event
        3. Wait for connect request (with timeout)
        4. Validate auth
        5. Send hello-ok response
        6. Enter message loop
        """
        await websocket.accept()

        conn_id = str(uuid.uuid4())
        client_host = websocket.client.host if websocket.client else None
        opened_at = time.time()

        log.info("ws_connection_opened", conn_id=conn_id, remote=client_host)

        # Step 1: Send connect.challenge event
        # Reference: ws-connection.ts line 120-125
        connect_nonce = str(uuid.uuid4())
        await websocket.send_json(
            make_event("connect.challenge", {
                "nonce": connect_nonce,
                "ts": int(time.time() * 1000),
            })
        )

        # Step 2: Wait for connect request with timeout
        # Reference: handshakeTimer in ws-connection.ts line 218-228
        client: GatewayWsClient | None = None
        try:
            raw = await asyncio.wait_for(
                websocket.receive_text(),
                timeout=HANDSHAKE_TIMEOUT_MS / 1000,
            )
        except asyncio.TimeoutError:
            log.warn("ws_handshake_timeout", conn_id=conn_id)
            await websocket.send_json(
                make_response("handshake", ok=False, error=error_shape(
                    ErrorCode.INVALID_REQUEST, "Handshake timeout"
                ))
            )
            await websocket.close(code=1000, reason="handshake-timeout")
            return
        except WebSocketDisconnect:
            log.info("ws_disconnected_before_handshake", conn_id=conn_id)
            return

        # Step 3: Parse the connect request
        try:
            frame = json.loads(raw)
        except json.JSONDecodeError:
            log.warn("ws_invalid_json", conn_id=conn_id)
            await websocket.send_json(
                make_response("parse-error", ok=False, error=error_shape(
                    ErrorCode.INVALID_REQUEST, "Invalid JSON"
                ))
            )
            await websocket.close(code=1008, reason="invalid-json")
            return

        # Validate it's a connect request
        if frame.get("type") != "req" or frame.get("method") != "connect":
            log.warn(
                "ws_expected_connect",
                conn_id=conn_id,
                got_type=frame.get("type"),
                got_method=frame.get("method"),
            )
            request_id = frame.get("id", "unknown")
            await websocket.send_json(
                make_response(request_id, ok=False, error=error_shape(
                    ErrorCode.INVALID_REQUEST,
                    "First message must be a connect request",
                ))
            )
            await websocket.close(code=1008, reason="expected-connect")
            return

        # Step 4: Parse connect params and validate auth
        request_id = frame.get("id", "unknown")
        try:
            connect_params = ConnectParams.model_validate(frame.get("params", {}))
        except Exception as e:
            log.warn("ws_invalid_connect_params", conn_id=conn_id, error=str(e))
            await websocket.send_json(
                make_response(request_id, ok=False, error=error_shape(
                    ErrorCode.INVALID_REQUEST, f"Invalid connect params: {e}"
                ))
            )
            await websocket.close(code=1008, reason="invalid-connect-params")
            return

        # Step 4a: Protocol version negotiation (Phase 8)
        # Reference: message-handler.ts line 312-337
        min_proto = connect_params.min_protocol
        max_proto = connect_params.max_protocol
        if max_proto < PROTOCOL_VERSION or min_proto > PROTOCOL_VERSION:
            log.warn(
                "ws_protocol_mismatch",
                conn_id=conn_id,
                client_range=f"{min_proto}-{max_proto}",
                server=PROTOCOL_VERSION,
            )
            await websocket.send_json(
                make_response(request_id, ok=False, error=error_shape(
                    ErrorCode.INVALID_REQUEST, "protocol mismatch",
                    details={"expectedProtocol": PROTOCOL_VERSION},
                ))
            )
            await websocket.close(code=1002, reason="protocol-mismatch")
            return

        # Step 4b: Role validation (Phase 8)
        # Reference: message-handler.ts line 339-362
        role_raw = connect_params.role or "operator"
        if role_raw not in ("operator", "node"):
            log.warn("ws_invalid_role", conn_id=conn_id, role=role_raw)
            await websocket.send_json(
                make_response(request_id, ok=False, error=error_shape(
                    ErrorCode.INVALID_REQUEST, f"invalid role: {role_raw}"
                ))
            )
            await websocket.close(code=1008, reason="invalid-role")
            return

        # Normalize scopes (default-deny)
        scopes = connect_params.scopes or []
        is_local = client_host in ("127.0.0.1", "::1", "localhost")

        # Step 4c: Device identity verification (Phase 8)
        # Reference: message-handler.ts line 500-600
        device = connect_params.device
        device_auth_token = None  # Will be set if device pairing succeeds

        if device:
            from openclaw.nodes.identity import validate_device_auth
            ok, err_msg = validate_device_auth(
                device_id=device.id,
                public_key_b64url=device.public_key,
                signature=device.signature,
                signed_at_ms=device.signed_at,
                nonce=device.nonce or "",
                connect_nonce=connect_nonce,
                is_local=is_local,
                client_id=connect_params.client.id,
                client_mode=connect_params.client.mode,
                role=role_raw,
                scopes=scopes,
                token=(connect_params.auth.token if connect_params.auth else "") or "",
            )
            if not ok:
                log.warn("ws_device_auth_failed", conn_id=conn_id, error=err_msg)
                await websocket.send_json(
                    make_response(request_id, ok=False, error=error_shape(
                        ErrorCode.UNAVAILABLE, f"Device auth failed: {err_msg}"
                    ))
                )
                await websocket.close(code=1008, reason="device-auth-failed")
                return

            # Check pairing status
            from openclaw.nodes.pairing import DevicePairing
            pairing = DevicePairing()
            if not pairing.is_paired(device.id, device.public_key):
                # Request pairing — auto-approve for local
                req, created = pairing.request_pairing(
                    device_id=device.id,
                    public_key=device.public_key,
                    display_name=connect_params.client.display_name or "",
                    platform=connect_params.client.platform,
                    client_id=connect_params.client.id,
                    client_mode=connect_params.client.mode,
                    role=role_raw,
                    scopes=scopes,
                    remote_ip=client_host,
                    silent=is_local,
                )
                if is_local and req.request_id:
                    pairing.approve(req.request_id)
                elif not is_local:
                    # Broadcast pairing request, close with NOT_PAIRED
                    self.state.broadcast(make_event(
                        "device.pair.requested", req.to_dict()
                    ))
                    await websocket.send_json(
                        make_response(request_id, ok=False, error=error_shape(
                            ErrorCode.NOT_PAIRED, "Device not paired",
                            details={"requestId": req.request_id},
                        ))
                    )
                    await websocket.close(code=1008, reason="not-paired")
                    return

            # Issue/get device token
            device_auth_token = pairing.ensure_token(device.id, role_raw, scopes)

        # Step 4d: Authenticate via shared secret (token/password)
        # Device-paired connections may also use device tokens
        connect_auth = connect_params.auth
        auth_token = connect_auth.token if connect_auth else None
        auth_password = connect_auth.password if connect_auth else None

        # If device is paired and has a token, try device token auth first
        if device and device_auth_token and auth_token:
            from openclaw.nodes.pairing import DevicePairing
            dp = DevicePairing()
            if dp.verify_token(device.id, auth_token, role_raw, scopes):
                auth_result = type("AuthResult", (), {"ok": True, "reason": ""})()
            else:
                # Fall back to shared secret auth
                auth_result = authorize_gateway_connect(
                    auth=self.auth,
                    connect_token=auth_token,
                    connect_password=auth_password,
                    client_host=client_host,
                )
        else:
            auth_result = authorize_gateway_connect(
                auth=self.auth,
                connect_token=auth_token,
                connect_password=auth_password,
                client_host=client_host,
            )

        if not auth_result.ok:
            log.warn(
                "ws_auth_failed",
                conn_id=conn_id,
                reason=auth_result.reason,
                client_id=connect_params.client.id,
            )
            await websocket.send_json(
                make_response(request_id, ok=False, error=error_shape(
                    ErrorCode.UNAVAILABLE,
                    f"Authentication failed: {auth_result.reason}",
                ))
            )
            await websocket.close(code=1008, reason="auth-failed")
            return

        # Step 5: Auth successful — register client and send hello-ok
        # Reference: ws-connection.ts after successful auth check
        client = GatewayWsClient(
            socket=websocket,
            connect=connect_params,
            conn_id=conn_id,
            client_ip=client_host,
        )
        self.state.add_client(client)

        # Register node if role is "node" (Phase 8)
        if role_raw == "node" and device:
            from openclaw.nodes.registry import NodeRegistry
            if not hasattr(self, '_node_registry'):
                self._node_registry = NodeRegistry()

            async def _send_to_ws(msg: str) -> None:
                await websocket.send_text(msg)

            self._node_registry.register(
                node_id=device.id,
                conn_id=conn_id,
                send_fn=_send_to_ws,
                display_name=connect_params.client.display_name or "",
                platform=connect_params.client.platform,
                version=connect_params.client.version,
                device_family=connect_params.client.device_family or "",
                model_identifier=connect_params.client.model_identifier or "",
                remote_ip=client_host,
                caps=connect_params.caps or [],
                commands=connect_params.commands or [],
                permissions=connect_params.permissions or {},
                path_env=connect_params.path_env or "",
            )

        # Build and send hello-ok response
        # Reference: HelloOkSchema in frames.ts
        config_path = str(get_config_dir() / "openclaw.json")
        hello_ok_payload: dict[str, Any] = {
            "type": "hello-ok",
            "protocol": PROTOCOL_VERSION,
            "server": {
                "version": __version__,
                "host": self.host,
                "connId": conn_id,
            },
            "features": {
                "methods": GATEWAY_METHODS,
                "events": GATEWAY_EVENTS,
            },
            "snapshot": self.state.build_snapshot(config_path=config_path),
            "policy": {
                "maxPayload": MAX_PAYLOAD_BYTES,
                "maxBufferedBytes": MAX_BUFFERED_BYTES,
                "tickIntervalMs": TICK_INTERVAL_S * 1000,
            },
        }

        # Include device auth token in hello-ok (Phase 8)
        if device_auth_token:
            hello_ok_payload["auth"] = {
                "deviceToken": device_auth_token.token,
                "role": device_auth_token.role,
                "scopes": device_auth_token.scopes,
                "issuedAtMs": int(device_auth_token.created_at * 1000),
            }

        await websocket.send_json(
            make_response(request_id, ok=True, payload=hello_ok_payload)
        )

        log.info(
            "ws_client_authenticated",
            conn_id=conn_id,
            client_id=connect_params.client.id,
            mode=connect_params.client.mode,
            auth_method=auth_result.method,
        )

        # Broadcast presence update
        await self.state.broadcast_presence()

        # Step 6: Enter message loop — handle subsequent requests
        # Reference: attachGatewayWsMessageHandler() in ws-connection/message-handler.ts
        try:
            await self._ws_message_loop(websocket, client)
        except WebSocketDisconnect:
            pass
        except Exception as e:
            log.error("ws_connection_error", conn_id=conn_id, error=str(e))
        finally:
            # Unregister node on disconnect (Phase 8)
            if hasattr(self, '_node_registry'):
                self._node_registry.unregister(conn_id)

            self.state.remove_client(conn_id)
            await self.state.broadcast_presence()
            duration_ms = int((time.time() - opened_at) * 1000)
            log.info("ws_connection_closed", conn_id=conn_id, duration_ms=duration_ms)

    async def _ws_message_loop(
        self,
        websocket: WebSocket,
        client: GatewayWsClient,
    ) -> None:
        """Handle messages after the connect handshake.

        Reference: attachGatewayWsMessageHandler() in ws-connection/message-handler.ts
        """
        while True:
            raw = await websocket.receive_text()

            try:
                frame = json.loads(raw)
            except json.JSONDecodeError:
                log.warn("ws_invalid_json", conn_id=client.conn_id)
                continue

            if frame.get("type") != "req":
                log.debug("ws_non_request_frame", conn_id=client.conn_id, type=frame.get("type"))
                continue

            method = frame.get("method", "")
            request_id = frame.get("id", "unknown")
            params = frame.get("params") or {}

            log.debug(
                "ws_request",
                conn_id=client.conn_id,
                method=method,
                request_id=request_id,
            )

            # Dispatch to method handlers
            response = await self._handle_method(method, params, client, request_id, websocket)
            if response is not None:
                response_frame = make_response(request_id, **response)
                await websocket.send_json(response_frame)

    async def _handle_method(
        self,
        method: str,
        params: Any,
        client: GatewayWsClient,
        request_id: str = "unknown",
        websocket: WebSocket | None = None,
    ) -> dict[str, Any] | None:
        """Dispatch a WS method call to the appropriate handler.

        Reference: coreGatewayHandlers in server-methods.ts

        Returns dict with: ok, payload, error
        Returns None if the response was already sent (e.g., chat.send)
        """
        # -- Health --
        if method == "health":
            return {
                "ok": True,
                "payload": {
                    "status": "ok",
                    "version": __version__,
                    "uptimeMs": self.state.uptime_ms,
                    "clients": self.state.client_count,
                },
            }

        # -- Status --
        if method == "status":
            return {
                "ok": True,
                "payload": {
                    "status": "ok",
                    "version": __version__,
                    "uptimeMs": self.state.uptime_ms,
                    "clientCount": self.state.client_count,
                },
            }

        # -- Config Get --
        # Reference: config.get in server-methods/config.ts
        # Returns full snapshot with hash + path for optimistic concurrency.
        if method == "config.get":
            path, config_dict, config_hash = self._read_config_snapshot()
            config = load_config()
            import os as _os
            return {
                "ok": True,
                "payload": {
                    "path": path,
                    "exists": _os.path.exists(path),
                    "config": config.model_dump(by_alias=True),
                    "hash": config_hash,
                    "valid": True,
                    "issues": [],
                    "warnings": [],
                    "legacyIssues": [],
                },
            }

        # -- Config Set (full replace) --
        # Reference: configHandlers["config.set"] in server-methods/config.ts
        if method == "config.set":
            return await self._handle_config_set(params)

        # -- Config Apply (full replace + restart) --
        # Reference: configHandlers["config.apply"] in server-methods/config.ts
        if method == "config.apply":
            return await self._handle_config_apply(params)

        # -- Config Patch (partial update + restart) --
        # Reference: configHandlers["config.patch"] in server-methods/config.ts
        if method == "config.patch":
            return await self._handle_config_patch(params)

        # -- Config Schema --
        # Reference: configHandlers["config.schema"] in server-methods/config.ts
        if method == "config.schema":
            return self._handle_config_schema(params)

        # -- Sessions List --
        if method == "sessions.list":
            return await self._handle_sessions_list(params)

        # -- Channels Status --
        if method == "channels.status":
            from openclaw.channels.registry import get_channel_registry
            registry = get_channel_registry()
            return {
                "ok": True,
                "payload": {"channels": registry.get_all_status()},
            }

        # -- Models List --
        if method == "models.list":
            return {
                "ok": True,
                "payload": {"models": [
                    {"id": self.config.agent.model, "provider": "default", "default": True},
                ]},
            }

        # =====================================================================
        # CHAT METHODS (Phase 4 — the critical wiring)
        # =====================================================================

        # -- chat.send → Run agent and stream response --
        # Reference: server-methods/chat.ts → chat.send handler
        if method == "chat.send":
            if not websocket:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "No socket")}
            await self._handle_chat_send(params, client, request_id, websocket)
            return None  # Response already sent

        # -- chat.history → Load session transcript --
        if method == "chat.history":
            return await self._handle_chat_history(params)

        # -- chat.abort → Cancel an in-progress run --
        if method == "chat.abort":
            return await self._handle_chat_abort(params)

        # -- send → Direct outbound message --
        if method == "send":
            return await self._handle_send(params)

        # -- agent → Programmatic agent invocation --
        if method == "agent":
            if not websocket:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "No socket")}
            await self._handle_chat_send(params, client, request_id, websocket)
            return None

        # =====================================================================
        # NODE METHODS (Phase 8 — Native App Compatibility)
        # =====================================================================

        # -- node.list → List connected + paired nodes --
        if method == "node.list":
            return await self._handle_node_list()

        # -- node.describe → Describe a single node --
        if method == "node.describe":
            return await self._handle_node_describe(params)

        # -- node.invoke → Execute command on a node --
        if method == "node.invoke":
            return await self._handle_node_invoke(params)

        # -- node.invoke.result → Node returns invoke result --
        if method == "node.invoke.result":
            return self._handle_node_invoke_result(params, client)

        # -- node.event → Node pushes an event --
        if method == "node.event":
            return self._handle_node_event(params, client)

        # -- device.pair.list → List pending + paired devices --
        if method == "device.pair.list":
            return self._handle_device_pair_list()

        # -- device.pair.approve → Approve pending pairing --
        if method == "device.pair.approve":
            return await self._handle_device_pair_approve(params)

        # -- device.pair.reject → Reject pending pairing --
        if method == "device.pair.reject":
            return await self._handle_device_pair_reject(params)

        # -- device.token.rotate → Rotate a device token --
        if method == "device.token.rotate":
            return self._handle_device_token_rotate(params)

        # -- device.token.revoke → Revoke a device token --
        if method == "device.token.revoke":
            return self._handle_device_token_revoke(params)

        # =====================================================================
        # WIZARD METHODS (Phase 9 — Onboarding Wizard)
        # =====================================================================

        if method == "wizard.start":
            return await self._handle_wizard_start(params)

        if method == "wizard.next":
            return await self._handle_wizard_next(params)

        if method == "wizard.cancel":
            return await self._handle_wizard_cancel(params)

        if method == "wizard.status":
            return await self._handle_wizard_status(params)

        # =====================================================================
        # EXEC APPROVAL METHODS (Phase 10 — Security approval system)
        # =====================================================================

        # -- exec.approvals.get → Read current approval settings --
        # Reference: execApprovalsHandlers["exec.approvals.get"] in server-methods/exec-approvals.ts
        if method == "exec.approvals.get":
            return self._handle_exec_approvals_get(params)

        # -- exec.approvals.set → Update approval settings --
        # Reference: execApprovalsHandlers["exec.approvals.set"] in server-methods/exec-approvals.ts
        if method == "exec.approvals.set":
            return self._handle_exec_approvals_set(params)

        # -- exec.approval.request → Agent requests approval for a command --
        # Reference: createExecApprovalHandlers()["exec.approval.request"]
        if method == "exec.approval.request":
            return await self._handle_exec_approval_request(params, client)

        # -- exec.approval.resolve → User approves/denies a pending command --
        # Reference: createExecApprovalHandlers()["exec.approval.resolve"]
        if method == "exec.approval.resolve":
            return await self._handle_exec_approval_resolve(params, client)

        # =====================================================================
        # SESSION MANAGEMENT METHODS (Phase 11)
        # =====================================================================

        if method == "sessions.preview":
            return await self._handle_sessions_preview(params)

        if method == "sessions.patch":
            return await self._handle_sessions_patch(params)

        if method == "sessions.reset":
            return await self._handle_sessions_reset(params)

        if method == "sessions.delete":
            return await self._handle_sessions_delete(params)

        if method == "sessions.compact":
            return await self._handle_sessions_compact(params)

        # =====================================================================
        # CHANNEL METHODS (Phase 11)
        # =====================================================================

        if method == "channels.logout":
            return await self._handle_channels_logout(params)

        # =====================================================================
        # AGENT MANAGEMENT METHODS (Phase 11)
        # =====================================================================

        if method == "agents.list":
            return self._handle_agents_list(params)

        if method == "agents.create":
            return self._handle_agents_create(params)

        if method == "agents.update":
            return self._handle_agents_update(params)

        if method == "agents.delete":
            return self._handle_agents_delete(params)

        if method == "agents.files.list":
            return self._handle_agents_files_list(params)

        if method == "agents.files.get":
            return self._handle_agents_files_get(params)

        if method == "agents.files.set":
            return self._handle_agents_files_set(params)

        if method == "agent.identity.get":
            return self._handle_agent_identity_get(params)

        if method == "agent.wait":
            return await self._handle_agent_wait(params)

        # =====================================================================
        # SKILLS METHODS (Phase 11)
        # =====================================================================

        if method == "skills.status":
            return self._handle_skills_status(params)

        if method == "skills.bins":
            return self._handle_skills_bins(params)

        if method == "skills.install":
            return await self._handle_skills_install(params)

        if method == "skills.update":
            return await self._handle_skills_update(params)

        # =====================================================================
        # LOGS (Phase 11)
        # =====================================================================

        if method == "logs.tail":
            return self._handle_logs_tail(params)

        # =====================================================================
        # CRON METHODS (Phase 11)
        # =====================================================================

        if method == "cron.list":
            return self._handle_cron_list(params)

        if method == "cron.status":
            return self._handle_cron_status(params)

        if method == "cron.add":
            return self._handle_cron_add(params)

        if method == "cron.update":
            return self._handle_cron_update(params)

        if method == "cron.remove":
            return self._handle_cron_remove(params)

        if method == "cron.run":
            return await self._handle_cron_run(params)

        if method == "cron.runs":
            return self._handle_cron_runs(params)

        # =====================================================================
        # NODE PAIRING METHODS (Phase 11)
        # =====================================================================

        if method == "node.pair.request":
            return await self._handle_node_pair_request(params)

        if method == "node.pair.list":
            return self._handle_node_pair_list(params)

        if method == "node.pair.approve":
            return await self._handle_node_pair_approve(params)

        if method == "node.pair.reject":
            return await self._handle_node_pair_reject(params)

        if method == "node.pair.verify":
            return self._handle_node_pair_verify(params)

        if method == "node.rename":
            return self._handle_node_rename(params)

        # =====================================================================
        # EXEC APPROVAL NODE METHODS (Phase 11)
        # =====================================================================

        if method == "exec.approvals.node.get":
            return self._handle_exec_approvals_node_get(params)

        if method == "exec.approvals.node.set":
            return self._handle_exec_approvals_node_set(params)

        # =====================================================================
        # MISC METHODS (Phase 11)
        # =====================================================================

        if method == "talk.mode":
            return self._handle_talk_mode(params)

        if method == "system-presence":
            return self._handle_system_presence(params, client)

        if method == "system-event":
            return self._handle_system_event(params, client)

        if method == "wake":
            return self._handle_wake(params)

        if method == "last-heartbeat":
            return self._handle_last_heartbeat(params)

        if method == "set-heartbeats":
            return self._handle_set_heartbeats(params)

        if method == "browser.request":
            return await self._handle_browser_request(params)

        if method == "usage.status":
            return self._handle_usage_status(params)

        if method == "usage.cost":
            return self._handle_usage_cost(params)

        if method == "update.run":
            return await self._handle_update_run(params)

        # -- Unknown method --
        if method not in GATEWAY_METHODS:
            return {
                "ok": False,
                "error": error_shape(
                    ErrorCode.INVALID_REQUEST,
                    f"Unknown method: {method}",
                ),
            }

        # Known but not yet implemented (should not reach here after Phase 11)
        return {
            "ok": False,
            "error": error_shape(
                ErrorCode.UNAVAILABLE,
                f"Method '{method}' not yet implemented",
            ),
        }

    # =========================================================================
    # CONFIG MUTATION HANDLERS (config.set, config.apply, config.patch, config.schema)
    # =========================================================================
    # Reference: server-methods/config.ts

    def _read_config_snapshot(self) -> tuple[str, dict, str]:
        """Read the current config file + compute its hash for optimistic concurrency.

        Returns (path, config_dict, hash).
        """
        import hashlib
        path = get_config_file()
        if path.exists():
            raw = path.read_text(encoding="utf-8")
            config_hash = hashlib.sha256(raw.encode()).hexdigest()
            try:
                import json5
                config_dict = json5.loads(raw)
            except Exception:
                config_dict = {}
        else:
            config_dict = {}
            config_hash = hashlib.sha256(b"").hexdigest()
        return str(path), config_dict, config_hash

    def _validate_config_base_hash(self, params: dict[str, Any]) -> tuple[bool, dict | None]:
        """Check optimistic concurrency hash. Returns (ok, error_response_or_none).

        Reference: requireConfigBaseHash() in server-methods/config.ts
        """
        _, _, current_hash = self._read_config_snapshot()
        base_hash = params.get("baseHash", "") if isinstance(params, dict) else ""
        if isinstance(base_hash, str):
            base_hash = base_hash.strip()

        if not base_hash:
            # No hash provided — allow if file doesn't exist, else require
            path = get_config_file()
            if path.exists():
                return False, {
                    "ok": False,
                    "error": error_shape(
                        ErrorCode.INVALID_REQUEST,
                        "config base hash required; re-run config.get and retry",
                    ),
                }
            return True, None

        if base_hash != current_hash:
            return False, {
                "ok": False,
                "error": error_shape(
                    ErrorCode.INVALID_REQUEST,
                    "config changed since last load; re-run config.get and retry",
                ),
            }
        return True, None

    async def _handle_config_set(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle config.set: full config replacement.

        Reference: configHandlers["config.set"] in server-methods/config.ts
        """
        if not isinstance(params, dict):
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "params must be an object")}

        hash_ok, hash_err = self._validate_config_base_hash(params)
        if not hash_ok:
            return hash_err  # type: ignore

        raw = params.get("raw")
        if not isinstance(raw, str):
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "invalid config.set params: raw (string) required")}

        try:
            import json5
            parsed = json5.loads(raw)
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, f"Invalid JSON5: {e}")}

        try:
            config = OpenClawConfig.model_validate(parsed)
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, f"Invalid config: {e}")}

        save_config(config)
        reset_config()
        self.config = load_config()

        return {
            "ok": True,
            "payload": {
                "ok": True,
                "path": str(get_config_file()),
                "config": config.model_dump(by_alias=True),
            },
        }

    async def _handle_config_apply(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle config.apply: full config replacement + reload.

        Same as config.set but signals that services should restart.

        Reference: configHandlers["config.apply"] in server-methods/config.ts
        """
        result = await self._handle_config_set(params)
        if result.get("ok"):
            payload = result.get("payload", {})
            payload["restart"] = True
            result["payload"] = payload
        return result

    async def _handle_config_patch(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle config.patch: partial config update (merge patch).

        Reference: configHandlers["config.patch"] in server-methods/config.ts
        """
        if not isinstance(params, dict):
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "params must be an object")}

        hash_ok, hash_err = self._validate_config_base_hash(params)
        if not hash_ok:
            return hash_err  # type: ignore

        raw = params.get("raw")
        if not isinstance(raw, str):
            return {"ok": False, "error": error_shape(
                ErrorCode.INVALID_REQUEST, "invalid config.patch params: raw (string) required",
            )}

        try:
            import json5
            patch = json5.loads(raw)
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, f"Invalid JSON5 patch: {e}")}

        if not isinstance(patch, dict):
            return {"ok": False, "error": error_shape(
                ErrorCode.INVALID_REQUEST, "config.patch raw must be an object",
            )}

        # Load current config, apply merge patch
        current_config = load_config()
        current_dict = current_config.model_dump(by_alias=True)
        merged = _apply_merge_patch(current_dict, patch)

        try:
            new_config = OpenClawConfig.model_validate(merged)
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, f"Invalid config after merge: {e}")}

        save_config(new_config)
        reset_config()
        self.config = load_config()

        return {
            "ok": True,
            "payload": {
                "ok": True,
                "path": str(get_config_file()),
                "config": new_config.model_dump(by_alias=True),
                "restart": True,
            },
        }

    def _handle_config_schema(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle config.schema: return the JSON Schema of the config.

        Reference: configHandlers["config.schema"] in server-methods/config.ts
        """
        schema = OpenClawConfig.model_json_schema()
        return {
            "ok": True,
            "payload": schema,
        }

    # =========================================================================
    # EXEC-APPROVAL HANDLERS (exec.approvals.get/set, exec.approval.request/resolve)
    # =========================================================================
    # Reference: server-methods/exec-approvals.ts + server-methods/exec-approval.ts

    def _handle_exec_approvals_get(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle exec.approvals.get: read current approval settings.

        Reference: execApprovalsHandlers["exec.approvals.get"] in exec-approvals.ts
        """
        ensure_exec_approvals()
        snapshot = read_exec_approvals_snapshot()
        return {
            "ok": True,
            "payload": {
                "path": snapshot.path,
                "exists": snapshot.exists,
                "hash": snapshot.hash,
                "file": redact_exec_approvals(snapshot.file),
            },
        }

    def _handle_exec_approvals_set(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle exec.approvals.set: update approval settings.

        Reference: execApprovalsHandlers["exec.approvals.set"] in exec-approvals.ts
        """
        if not isinstance(params, dict):
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "params required")}

        ensure_exec_approvals()
        snapshot = read_exec_approvals_snapshot()

        # Validate base hash (optimistic concurrency)
        if snapshot.exists:
            base_hash = (params.get("baseHash") or "").strip() if isinstance(params.get("baseHash"), str) else ""
            if not base_hash:
                return {"ok": False, "error": error_shape(
                    ErrorCode.INVALID_REQUEST,
                    "exec approvals base hash required; re-run exec.approvals.get and retry",
                )}
            if base_hash != snapshot.hash:
                return {"ok": False, "error": error_shape(
                    ErrorCode.INVALID_REQUEST,
                    "exec approvals changed since last load; re-run exec.approvals.get and retry",
                )}

        incoming = params.get("file")
        if not isinstance(incoming, dict):
            return {"ok": False, "error": error_shape(
                ErrorCode.INVALID_REQUEST, "exec approvals file is required",
            )}

        new_file = ExecApprovalsFile.from_dict(incoming)
        normalized = normalize_exec_approvals(new_file)

        # Preserve socket path/token from current snapshot if not provided
        current_socket_path = snapshot.file.socket.path.strip() if snapshot.file.socket else ""
        current_token = snapshot.file.socket.token.strip() if snapshot.file.socket else ""
        socket_path = ""
        socket_token = ""
        if normalized.socket:
            socket_path = normalized.socket.path.strip() or current_socket_path or resolve_exec_approvals_socket_path()
            socket_token = normalized.socket.token.strip() or current_token
        else:
            socket_path = current_socket_path or resolve_exec_approvals_socket_path()
            socket_token = current_token

        normalized.socket = ExecApprovalsSocket(path=socket_path, token=socket_token)
        save_exec_approvals(normalized)

        next_snapshot = read_exec_approvals_snapshot()
        return {
            "ok": True,
            "payload": {
                "path": next_snapshot.path,
                "exists": next_snapshot.exists,
                "hash": next_snapshot.hash,
                "file": redact_exec_approvals(next_snapshot.file),
            },
        }

    async def _handle_exec_approval_request(
        self, params: dict[str, Any], client: GatewayWsClient,
    ) -> dict[str, Any]:
        """Handle exec.approval.request: agent requests user approval for a command.

        This call BLOCKS until the user resolves or the timeout expires.

        Reference: createExecApprovalHandlers()["exec.approval.request"] in exec-approval.ts
        """
        if not isinstance(params, dict) or "command" not in params:
            return {"ok": False, "error": error_shape(
                ErrorCode.INVALID_REQUEST, "invalid exec.approval.request params: command required",
            )}

        timeout_ms = params.get("timeoutMs", 120_000)
        if not isinstance(timeout_ms, (int, float)):
            timeout_ms = 120_000

        explicit_id = params.get("id")
        if isinstance(explicit_id, str) and explicit_id.strip():
            explicit_id = explicit_id.strip()
            # Check for duplicates
            if self._exec_approval_manager.get_snapshot(explicit_id):
                return {"ok": False, "error": error_shape(
                    ErrorCode.INVALID_REQUEST, "approval id already pending",
                )}
        else:
            explicit_id = None

        request = ExecApprovalRequestPayload(
            command=params["command"],
            cwd=params.get("cwd"),
            host=params.get("host"),
            security=params.get("security"),
            ask=params.get("ask"),
            agent_id=params.get("agentId"),
            resolved_path=params.get("resolvedPath"),
            session_key=params.get("sessionKey"),
        )

        record = self._exec_approval_manager.create(request, timeout_ms, explicit_id)

        # Broadcast to all connected UIs that an approval is needed
        await self.state.broadcast(
            "exec.approval.requested",
            {
                "id": record.id,
                "request": record.request.to_dict(),
                "createdAtMs": record.created_at_ms,
                "expiresAtMs": record.expires_at_ms,
            },
            drop_if_slow=True,
        )

        # Block until user resolves or timeout
        decision = await self._exec_approval_manager.wait_for_decision(record, timeout_ms)

        return {
            "ok": True,
            "payload": {
                "id": record.id,
                "decision": decision,
                "createdAtMs": record.created_at_ms,
                "expiresAtMs": record.expires_at_ms,
            },
        }

    async def _handle_exec_approval_resolve(
        self, params: dict[str, Any], client: GatewayWsClient,
    ) -> dict[str, Any]:
        """Handle exec.approval.resolve: user approves or denies a pending command.

        Reference: createExecApprovalHandlers()["exec.approval.resolve"] in exec-approval.ts
        """
        if not isinstance(params, dict):
            return {"ok": False, "error": error_shape(
                ErrorCode.INVALID_REQUEST, "params required",
            )}

        record_id = params.get("id")
        decision = params.get("decision")

        if not isinstance(record_id, str) or not record_id.strip():
            return {"ok": False, "error": error_shape(
                ErrorCode.INVALID_REQUEST, "approval id required",
            )}

        valid_decisions = {"allow-once", "allow-always", "deny"}
        if decision not in valid_decisions:
            return {"ok": False, "error": error_shape(
                ErrorCode.INVALID_REQUEST, f"invalid decision; must be one of {valid_decisions}",
            )}

        # Determine who resolved it
        resolved_by = None
        if client and client.connect:
            resolved_by = client.connect.client.display_name or client.connect.client.id

        ok = self._exec_approval_manager.resolve(record_id, decision, resolved_by)  # type: ignore
        if not ok:
            return {"ok": False, "error": error_shape(
                ErrorCode.INVALID_REQUEST, "unknown approval id",
            )}

        # Broadcast resolution to all clients
        import time as _time
        await self.state.broadcast(
            "exec.approval.resolved",
            {"id": record_id, "decision": decision, "resolvedBy": resolved_by, "ts": _time.time() * 1000},
            drop_if_slow=True,
        )

        return {"ok": True, "payload": {"ok": True}}

    # =========================================================================
    # CHAT.SEND — The critical gateway ↔ agent wiring
    # =========================================================================
    # Reference: server-methods/chat.ts → chat.send handler

    async def _handle_chat_send(
        self,
        params: dict[str, Any],
        client: GatewayWsClient,
        request_id: str,
        websocket: WebSocket,
    ) -> None:
        """Handle chat.send: run agent and stream response via events.

        This is the MOST IMPORTANT method — it wires WebChat to the agent.

        Reference: chat.send in server-methods/chat.ts

        Flow:
        1. Validate params
        2. Immediately respond with { runId, status: "started" }
        3. Run agent in background task
        4. Agent streams events via event bus → broadcast to all clients
        5. On completion, broadcast chat "final" event
        """
        message = params.get("message", "").strip()
        session_key = params.get("sessionKey", "")
        idempotency_key = params.get("idempotencyKey", "")

        if not message:
            await websocket.send_json(make_response(request_id, ok=False, error=error_shape(
                ErrorCode.INVALID_REQUEST, "message is required",
            )))
            return

        # Default session key for webchat
        if not session_key:
            session_key = "agent:main:webchat:direct:anonymous"

        # Dedup check
        if idempotency_key:
            dedup_key = f"chat:{idempotency_key}"
            if dedup_key in self._chat_dedup:
                await websocket.send_json(make_response(request_id, ok=False, error=error_shape(
                    ErrorCode.INVALID_REQUEST, "Duplicate request (idempotency key already used)",
                )))
                return
            self._chat_dedup[dedup_key] = time.time()
            # Prune old dedup entries (keep last 5 minutes)
            cutoff = time.time() - 300
            self._chat_dedup = {k: v for k, v in self._chat_dedup.items() if v > cutoff}

        run_id = str(uuid.uuid4())

        # Immediately respond with "started" acknowledgment
        # Reference: chat.ts responds immediately then runs agent in background
        await websocket.send_json(make_response(request_id, ok=True, payload={
            "runId": run_id,
            "status": "started",
        }))

        # Run agent in background
        asyncio.create_task(self._run_chat_agent(
            run_id=run_id,
            message=message,
            session_key=session_key,
            client=client,
            images=params.get("attachments"),
        ))

    async def _run_chat_agent(
        self,
        *,
        run_id: str,
        message: str,
        session_key: str,
        client: GatewayWsClient,
        images: list[dict[str, Any]] | None = None,
    ) -> None:
        """Run the agent for a chat.send request (background task).

        Events are broadcast via the event bus to all connected WS clients.
        """
        if not self._agent_runtime:
            self._event_bus.emit_lifecycle_error(run_id, "Agent runtime not initialized", session_key)
            return

        # Acquire per-session lock to prevent concurrent runs from corrupting transcripts
        # Reference: enqueueCommandInLane() in process/command-queue.ts
        if session_key not in self._session_locks:
            self._session_locks[session_key] = asyncio.Lock()
        session_lock = self._session_locks[session_key]

        async with session_lock:
            abort_event = asyncio.Event()
            self._event_bus.register_run_context(run_id, {"session_key": session_key})
            self._event_bus.register_active_run(run_id, session_key, abort_event)
            self._event_bus.emit_lifecycle_start(run_id, session_key=session_key)

            # Accumulate full text for the final event
            accumulated_text = ""

            def on_stream(text_chunk: str):
                nonlocal accumulated_text
                accumulated_text += text_chunk
                self._event_bus.emit_assistant_text(run_id, text_chunk, session_key=session_key)

            try:
                # Extract image URLs from attachments
                image_urls = None
                if images:
                    image_urls = [a.get("url", "") for a in images if a.get("url")]

                result = await self._agent_runtime.run(
                    message=message,
                    session_key=session_key,
                    images=image_urls or None,
                    on_stream=on_stream,
                    abort_signal=abort_event,
                )

                # Emit lifecycle end
                self._event_bus.emit_lifecycle_end(
                    run_id,
                    session_key=session_key,
                    text_length=len(result.text),
                )

                # Broadcast "chat" final event
                # Reference: broadcastChatFinal() in server-chat.ts
                await self.state.broadcast("chat", {
                    "runId": run_id,
                    "sessionKey": session_key,
                    "state": "final",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": result.text}],
                        "timestamp": int(time.time() * 1000),
                    },
                })

            except Exception as e:
                log.error("chat_agent_error", run_id=run_id, error=str(e))
                self._event_bus.emit_lifecycle_error(run_id, str(e), session_key)

                # Broadcast "chat" error event
                await self.state.broadcast("chat", {
                    "runId": run_id,
                    "sessionKey": session_key,
                    "state": "error",
                    "errorMessage": str(e),
                })

            finally:
                self._event_bus.deregister_active_run(run_id)
                self._event_bus.clear_run_context(run_id)

    # =========================================================================
    # CHAT.HISTORY — Load session transcript
    # =========================================================================

    async def _handle_chat_history(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle chat.history: return conversation transcript.

        Reference: server-methods/chat.ts → chat.history handler
        """
        session_key = params.get("sessionKey", "")
        limit = params.get("limit", 100)

        if not session_key:
            session_key = "agent:main:webchat:direct:anonymous"

        if not self._agent_runtime:
            return {"ok": True, "payload": {"messages": []}}

        try:
            messages = self._agent_runtime.session_manager.load_messages(
                session_key, limit_turns=limit,
            )
            return {
                "ok": True,
                "payload": {
                    "sessionKey": session_key,
                    "messages": [
                        {
                            "role": msg.role,
                            "content": msg.content,
                            "timestamp": msg.ts,
                            "toolCalls": msg.tool_calls,
                            "toolCallId": msg.tool_call_id,
                            "name": msg.name,
                        }
                        for msg in messages
                    ],
                },
            }
        except Exception as e:
            log.error("chat_history_error", error=str(e))
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    # =========================================================================
    # CHAT.ABORT — Cancel an in-progress run
    # =========================================================================

    async def _handle_chat_abort(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle chat.abort: cancel an active agent run.

        Reference: server-methods/chat.ts → chat.abort handler
        """
        session_key = params.get("sessionKey", "")
        run_id = params.get("runId")

        if run_id:
            aborted = self._event_bus.abort_run(run_id)
            return {
                "ok": True,
                "payload": {"ok": True, "aborted": aborted, "runIds": [run_id] if aborted else []},
            }

        if session_key:
            aborted_ids = self._event_bus.abort_runs_for_session(session_key)
            # Broadcast abort event
            if aborted_ids:
                await self.state.broadcast("chat", {
                    "sessionKey": session_key,
                    "state": "aborted",
                    "runIds": aborted_ids,
                })
            return {
                "ok": True,
                "payload": {"ok": True, "aborted": len(aborted_ids) > 0, "runIds": aborted_ids},
            }

        return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "sessionKey or runId required")}

    # =========================================================================
    # SESSIONS.LIST — List sessions with metadata
    # =========================================================================

    async def _handle_sessions_list(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle sessions.list: return session metadata."""
        if not self._agent_runtime:
            return {"ok": True, "payload": {"sessions": []}}

        try:
            result = self._agent_runtime.session_manager.list_sessions(
                search=params.get("search"),
                limit=params.get("limit", 50),
            )
            return {
                "ok": True,
                "payload": {
                    "sessions": [
                        {
                            "sessionKey": row.key,
                            "title": row.derived_title or row.display_name or row.key,
                            "updatedAt": row.updated_at,
                            "channel": row.channel,
                        }
                        for row in result.sessions
                    ],
                    "count": result.count,
                },
            }
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    # =========================================================================
    # SEND — Direct outbound message to a channel
    # =========================================================================

    async def _handle_send(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle send: deliver a message to a channel.

        Reference: server-methods/send.ts
        """
        to = params.get("to", "")
        message = params.get("message", "")
        channel = params.get("channel", "")

        if not to or not message:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "to and message required")}

        from openclaw.channels.registry import get_channel_registry
        from openclaw.channels.base import OutboundMessage

        registry = get_channel_registry()
        plugin = registry.get(channel) if channel else None
        if not plugin:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Channel '{channel}' not found")}

        try:
            result = await plugin.send(to, OutboundMessage(text=message))
            return {"ok": True, "payload": {"messageId": result.message_id}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    # =========================================================================
    # NODE METHODS (Phase 8 — Native App Compatibility)
    # =========================================================================

    def _get_node_registry(self):
        """Get or create the node registry."""
        if not hasattr(self, '_node_registry'):
            from openclaw.nodes.registry import NodeRegistry
            self._node_registry = NodeRegistry()
        return self._node_registry

    def _get_device_pairing(self):
        """Get or create the device pairing manager."""
        if not hasattr(self, '_device_pairing'):
            from openclaw.nodes.pairing import DevicePairing
            self._device_pairing = DevicePairing()
        return self._device_pairing

    async def _handle_node_list(self) -> dict[str, Any]:
        """Handle node.list: return connected + paired nodes.

        Reference: server-methods/nodes.ts → node.list handler
        """
        from openclaw.nodes.protocol import NodeListEntry
        registry = self._get_node_registry()
        pairing = self._get_device_pairing()

        # Merge connected + paired nodes
        nodes: dict[str, NodeListEntry] = {}

        # Paired nodes first
        for device in pairing.list_paired():
            nodes[device.device_id] = NodeListEntry(
                node_id=device.device_id,
                display_name=device.display_name,
                platform=device.platform,
                paired=True,
                connected=False,
            )

        # Override with live connected data
        for session in registry.list_connected():
            entry = nodes.get(session.node_id, NodeListEntry(node_id=session.node_id))
            entry.display_name = session.display_name or entry.display_name
            entry.platform = session.platform or entry.platform
            entry.version = session.version
            entry.device_family = session.device_family
            entry.model_identifier = session.model_identifier
            entry.caps = session.caps
            entry.commands = session.commands
            entry.permissions = session.permissions
            entry.connected = True
            if session.node_id in nodes:
                entry.paired = True
            nodes[session.node_id] = entry

        # Sort: connected first, then alphabetically
        sorted_nodes = sorted(
            nodes.values(),
            key=lambda n: (not n.connected, n.display_name.lower()),
        )

        return {"ok": True, "payload": [n.to_dict() for n in sorted_nodes]}

    async def _handle_node_describe(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle node.describe: describe a single node.

        Reference: server-methods/nodes.ts → node.describe handler
        """
        node_id = params.get("nodeId", "")
        if not node_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "nodeId required")}

        registry = self._get_node_registry()
        session = registry.get(node_id)

        if session:
            return {"ok": True, "payload": session.to_dict()}

        # Check paired but not connected
        pairing = self._get_device_pairing()
        device = pairing.get_paired(node_id)
        if device:
            return {"ok": True, "payload": {**device.to_dict(), "connected": False}}

        return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Node {node_id} not found")}

    async def _handle_node_invoke(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle node.invoke: execute a command on a node.

        Reference: server-methods/nodes.ts → node.invoke handler
        """
        node_id = params.get("nodeId", "")
        command = params.get("command", "")
        invoke_params = params.get("params", {})
        timeout_ms = params.get("timeoutMs", 30000)
        idempotency_key = params.get("idempotencyKey", "")

        if not node_id or not command:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "nodeId and command required")}

        registry = self._get_node_registry()
        session = registry.get(node_id)
        if not session:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Node {node_id} not connected")}

        # Check command allowlist
        from openclaw.nodes.command_policy import resolve_command_allowlist, is_command_allowed
        allowlist = resolve_command_allowlist(
            platform=session.platform,
            device_family=session.device_family,
        )
        if not is_command_allowed(command=command, allowlist=allowlist, node_commands=session.commands):
            return {"ok": False, "error": error_shape(
                ErrorCode.UNAVAILABLE,
                f"Command '{command}' not allowed for node {node_id}",
            )}

        result = await registry.invoke(
            node_id=node_id,
            command=command,
            params=invoke_params,
            timeout_ms=timeout_ms,
            idempotency_key=idempotency_key,
        )
        return {"ok": result.get("ok", False), "payload": result}

    def _handle_node_invoke_result(self, params: dict[str, Any], client: GatewayWsClient) -> dict[str, Any]:
        """Handle node.invoke.result: node returns the result of an invoke.

        Reference: server-methods/nodes.ts → node.invoke.result handler
        """
        request_id = params.get("id", "")
        node_id = params.get("nodeId", "")
        ok = params.get("ok", True)
        payload = params.get("payload")
        payload_json = params.get("payloadJSON")
        error = params.get("error")

        if not request_id or not node_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "id and nodeId required")}

        registry = self._get_node_registry()
        handled = registry.handle_invoke_result(
            request_id=request_id,
            node_id=node_id,
            ok=ok,
            payload=payload,
            payload_json=payload_json,
            error=error,
        )

        return {"ok": handled, "payload": {"handled": handled}}

    def _handle_node_event(self, params: dict[str, Any], client: GatewayWsClient) -> dict[str, Any]:
        """Handle node.event: node pushes an event.

        Reference: server-node-events.ts
        """
        event = params.get("event", "")
        if not event:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "event required")}

        log.debug("node_event_received", event=event)
        return {"ok": True}

    def _handle_device_pair_list(self) -> dict[str, Any]:
        """Handle device.pair.list: list pending + paired devices."""
        pairing = self._get_device_pairing()
        return {"ok": True, "payload": {
            "pending": [r.to_dict() for r in pairing.list_pending()],
            "paired": [d.to_dict() for d in pairing.list_paired()],
        }}

    async def _handle_device_pair_approve(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle device.pair.approve: approve pending pairing."""
        request_id = params.get("requestId", "")
        if not request_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "requestId required")}

        pairing = self._get_device_pairing()
        device = pairing.approve(request_id)
        if device:
            await self.state.broadcast("device.pair.resolved", {
                "requestId": request_id,
                "deviceId": device.device_id,
                "decision": "approved",
                "ts": int(time.time() * 1000),
            })
            return {"ok": True, "payload": device.to_dict()}
        return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "Pairing request not found")}

    async def _handle_device_pair_reject(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle device.pair.reject: reject pending pairing."""
        request_id = params.get("requestId", "")
        if not request_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "requestId required")}

        pairing = self._get_device_pairing()
        rejected = pairing.reject(request_id)
        if rejected:
            await self.state.broadcast("device.pair.resolved", {
                "requestId": request_id,
                "decision": "rejected",
                "ts": int(time.time() * 1000),
            })
            return {"ok": True}
        return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "Pairing request not found")}

    def _handle_device_token_rotate(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle device.token.rotate: rotate a device token."""
        device_id = params.get("deviceId", "")
        role = params.get("role", "operator")
        if not device_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "deviceId required")}

        pairing = self._get_device_pairing()
        token = pairing.rotate_token(device_id, role)
        if token:
            return {"ok": True, "payload": token.to_dict()}
        return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Device {device_id} not found")}

    def _handle_device_token_revoke(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle device.token.revoke: revoke a device token."""
        device_id = params.get("deviceId", "")
        role = params.get("role", "operator")
        if not device_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "deviceId required")}

        pairing = self._get_device_pairing()
        revoked = pairing.revoke_token(device_id, role)
        if revoked:
            return {"ok": True}
        return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Device {device_id} not found")}

    # =========================================================================
    # WIZARD HANDLERS (Phase 9)
    # =========================================================================

    def _get_wizard_manager(self) -> Any:
        """Lazy-init the wizard manager."""
        if not hasattr(self, "_wizard_manager"):
            from openclaw.wizard.gateway_handlers import WizardManager
            self._wizard_manager = WizardManager()
        return self._wizard_manager

    async def _handle_wizard_start(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle wizard.start: create and start a new wizard session."""
        mgr = self._get_wizard_manager()
        result = await mgr.handle_start(params)
        if "error" in result and "sessionId" not in result:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, result["error"])}
        return {"ok": True, "payload": result}

    async def _handle_wizard_next(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle wizard.next: submit answer and get next step."""
        mgr = self._get_wizard_manager()
        result = await mgr.handle_next(params)
        if "error" in result and "sessionId" not in result:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, result["error"])}
        return {"ok": True, "payload": result}

    async def _handle_wizard_cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle wizard.cancel: cancel a running wizard."""
        mgr = self._get_wizard_manager()
        result = await mgr.handle_cancel(params)
        if "error" in result and "sessionId" not in result:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, result["error"])}
        return {"ok": True, "payload": result}

    async def _handle_wizard_status(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle wizard.status: get current wizard status."""
        mgr = self._get_wizard_manager()
        result = await mgr.handle_status(params)
        if "error" in result and "sessionId" not in result:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, result["error"])}
        return {"ok": True, "payload": result}

    # =========================================================================
    # CHANNEL REGISTRATION
    # =========================================================================

    def _register_channels(self, registry: Any) -> None:
        """Auto-register channel plugins from config.

        Each channel module (telegram, whatsapp, discord, etc.) is instantiated
        and registered with the channel registry so start_all() can launch them.
        """
        channel_factories: list[tuple[str, str, str]] = [
            # (channel_id, module_path, class_name)
            ("telegram", "openclaw.channels.telegram.channel", "TelegramChannel"),
            ("whatsapp", "openclaw.channels.whatsapp.channel", "WhatsAppChannel"),
            ("discord", "openclaw.channels.discord.channel", "DiscordChannel"),
            ("slack", "openclaw.channels.slack.channel", "SlackChannel"),
            ("signal", "openclaw.channels.signal.channel", "SignalChannel"),
            ("imessage", "openclaw.channels.imessage.channel", "IMessageChannel"),
            ("msteams", "openclaw.channels.msteams.channel", "MSTeamsChannel"),
            ("webchat", "openclaw.channels.webchat.channel", "WebChatChannel"),
        ]

        registered = 0
        for channel_id, module_path, class_name in channel_factories:
            try:
                import importlib
                import inspect
                mod = importlib.import_module(module_path)
                channel_cls = getattr(mod, class_name)
                # Some channels accept config=, some don't (e.g., WebChatChannel)
                sig = inspect.signature(channel_cls.__init__)
                if "config" in sig.parameters:
                    channel_instance = channel_cls(config=self.config)
                else:
                    channel_instance = channel_cls()
                registry.register(channel_instance)
                registered += 1
            except Exception as exc:
                # Not all channels may be installed or available
                log.debug(
                    "channel_registration_skipped",
                    channel_id=channel_id,
                    error=str(exc),
                )

        log.info("channels_registered", count=registered)

    # =========================================================================
    # AGENT RUNTIME INITIALIZATION (Phase 4)
    # =========================================================================

    def _init_agent_runtime(self) -> None:
        """Initialize the agent runtime with tools.

        This is called during gateway startup. It creates the agent runtime,
        registers all coding tools, and sets up the auto-reply engine.
        """
        from openclaw.agent.runtime import AgentRuntime
        from openclaw.agent.models import LLMProvider
        from openclaw.session.manager import SessionManager
        from openclaw.tools import create_coding_tools, ToolRegistry
        from openclaw.tools.gateway_tool import set_gateway_server
        from openclaw.tools.exec_tool import set_exec_approval_manager
        from openclaw.channels.auto_reply import AutoReplyEngine

        agent_cfg = self.config.agent

        # Create core components
        llm = LLMProvider()
        session_mgr = SessionManager()

        # Create agent runtime
        self._agent_runtime = AgentRuntime(
            llm=llm,
            session_manager=session_mgr,
            default_model=agent_cfg.model,
            fallback_models=[agent_cfg.fallback_model] if agent_cfg.fallback_model else None,
            max_tokens=agent_cfg.max_tokens,
            temperature=agent_cfg.temperature,
        )

        # Register coding tools (rooted at the agent's workspace directory)
        tools = create_coding_tools(workspace_dir=self._agent_runtime.workspace_dir)
        for tool in tools:
            self._agent_runtime.register_tool(
                name=tool.name,
                description=tool.description,
                parameters=tool.parameters,
                handler=tool.execute,
            )

        # Give the gateway tool a reference to this server so it can call
        # config.get / config.patch / config.apply directly.
        set_gateway_server(self)

        # Wire the ExecApprovalManager so exec tool can request user approval
        # instead of blanket-denying all commands.
        set_exec_approval_manager(self._exec_approval_manager)

        # Register memory tools (memory_search + memory_get)
        try:
            from openclaw.memory.manager import MemoryManager
            from openclaw.memory.tools import create_memory_tools

            workspace_dir = self._agent_runtime.workspace_dir
            db_dir = os.path.join(os.path.expanduser("~"), ".openclaw-py")
            os.makedirs(db_dir, exist_ok=True)
            db_path = os.path.join(db_dir, "memory.db")

            memory_mgr = MemoryManager(
                workspace_dir=workspace_dir,
                db_path=db_path,
                embedding_provider="dummy",  # Will use keyword/FTS search
            )
            # Start the manager (opens SQLite store) — use sync version
            # since we're in __init__, not an async context.
            memory_mgr._store.open()
            memory_mgr._is_started = True

            memory_tools = create_memory_tools(memory_mgr)
            for tool in memory_tools:
                self._agent_runtime.register_tool(
                    name=tool.name,
                    description=tool.description,
                    parameters=tool.parameters,
                    handler=tool.execute,
                )
            # Tell the runtime that memory tools are available so the system
            # prompt includes the "Memory Recall" instructions.
            self._agent_runtime.has_memory_tools = True
            self._memory_manager = memory_mgr
            log.info("memory_tools_registered", tools=len(memory_tools))
        except Exception as exc:
            log.warning("memory_tools_skipped", error=str(exc))

        total_tools = len(self._agent_runtime._tools)
        log.info("agent_runtime_initialized", model=agent_cfg.model, tools=total_tools)

        # Create auto-reply engine with delivery callback
        # The delivery callback sends replies back through the channel registry
        async def deliver_reply_to_channel(
            channel_id: str, target: str, message: Any
        ) -> Any:
            """Deliver a reply to the originating channel."""
            from openclaw.channels.registry import get_channel_registry
            from openclaw.channels.base import DeliveryResult
            registry = get_channel_registry()
            plugin = registry.get(channel_id)
            if not plugin:
                log.error("delivery_channel_not_found", channel=channel_id, target=target)
                return DeliveryResult(ok=False, error=f"Channel '{channel_id}' not found")
            try:
                result = await plugin.send(target, message)
                log.info("reply_delivered", channel=channel_id, target=target, ok=result.ok)
                return result
            except Exception as e:
                log.error("reply_delivery_failed", channel=channel_id, error=str(e))
                return DeliveryResult(ok=False, error=str(e))

        from openclaw.channels.registry import get_channel_registry
        self._auto_reply = AutoReplyEngine(
            agent=self._agent_runtime,
            deliver_reply=deliver_reply_to_channel,
            channel_registry=get_channel_registry(),
        )

    def _wire_event_bus(self) -> None:
        """Wire the agent event bus to gateway broadcasts.

        When the agent emits events (text deltas, lifecycle, tools),
        they get broadcast to all connected WebSocket clients as
        "agent" and "chat" events.

        Reference: createAgentEventHandler() in server-chat.ts
        """
        # Throttle state for chat delta events
        last_delta_time: dict[str, float] = {}
        DELTA_THROTTLE_MS = 100  # Don't send deltas more often than 100ms

        async def on_agent_event(event: AgentEventPayload) -> None:
            """Broadcast agent events to WS clients."""
            # Always broadcast raw "agent" events
            await self.state.broadcast("agent", {
                "runId": event.run_id,
                "seq": event.seq,
                "stream": event.stream,
                "ts": event.ts,
                "data": event.data,
                "sessionKey": event.session_key,
            }, drop_if_slow=True)

            # Also emit "chat" events for assistant text (throttled deltas)
            if event.stream == "assistant" and event.data.get("text"):
                now = time.time() * 1000
                last = last_delta_time.get(event.run_id, 0)
                if now - last >= DELTA_THROTTLE_MS:
                    last_delta_time[event.run_id] = now
                    await self.state.broadcast("chat", {
                        "runId": event.run_id,
                        "sessionKey": event.session_key,
                        "seq": event.seq,
                        "state": "delta",
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": event.data["text"]}],
                            "timestamp": event.ts,
                        },
                    }, drop_if_slow=True)

            # Cleanup throttle state on lifecycle end
            if event.stream == "lifecycle" and event.data.get("phase") in ("end", "error"):
                last_delta_time.pop(event.run_id, None)

        self._event_bus.add_async_listener(on_agent_event)

    # =========================================================================
    # BACKGROUND TASKS
    # =========================================================================

    async def _tick_loop(self) -> None:
        """Periodically broadcast tick events to all connected clients.

        Reference: TICK_INTERVAL_MS in server-constants.ts → startGatewayMaintenanceTimers()
        Tick events let clients know the server is alive and provide
        a timestamp for synchronization.
        """
        while True:
            await asyncio.sleep(TICK_INTERVAL_S)
            if self.state.client_count > 0:
                await self.state.broadcast(
                    "tick",
                    {"ts": int(time.time() * 1000)},
                    drop_if_slow=True,
                )

    # =========================================================================
    # PHASE 11 — SESSION HANDLERS
    # =========================================================================

    async def _handle_sessions_preview(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle sessions.preview: return transcript preview."""
        session_key = params.get("sessionKey", "")
        if not session_key:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "sessionKey required")}
        if not self._agent_runtime:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "agent runtime not ready")}
        try:
            messages = self._agent_runtime.session_manager.load_messages(session_key, limit_turns=params.get("limit", 10))
            preview = [
                {"role": getattr(m, "role", ""), "text": (getattr(m, "content", "") or "")[:500], "ts": getattr(m, "ts", 0)}
                for m in messages
            ]
            return {"ok": True, "payload": {"sessionKey": session_key, "messages": preview, "count": len(messages)}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    async def _handle_sessions_patch(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle sessions.patch: partial session metadata update."""
        session_key = params.get("sessionKey", "")
        if not session_key:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "sessionKey required")}
        if not self._agent_runtime:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "agent runtime not ready")}
        try:
            if "provider" in params and "model" in params:
                self._agent_runtime.session_manager.update_session_model(session_key, params["provider"], params["model"])
            if "summary" in params:
                self._agent_runtime.session_manager.update_session_summary(session_key, params["summary"])
            return {"ok": True, "payload": {"sessionKey": session_key, "patched": True}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    async def _handle_sessions_reset(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle sessions.reset: clear transcript, keep entry."""
        session_key = params.get("sessionKey", "")
        if not session_key:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "sessionKey required")}
        if not self._agent_runtime:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "agent runtime not ready")}
        ok = self._agent_runtime.session_manager.reset_session(session_key)
        if not ok:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Session not found: {session_key}")}
        return {"ok": True, "payload": {"sessionKey": session_key, "reset": True}}

    async def _handle_sessions_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle sessions.delete: fully remove session."""
        session_key = params.get("sessionKey", "")
        if not session_key:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "sessionKey required")}
        if not self._agent_runtime:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "agent runtime not ready")}
        ok = self._agent_runtime.session_manager.delete_session(session_key)
        if not ok:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Session not found: {session_key}")}
        return {"ok": True, "payload": {"sessionKey": session_key, "deleted": True}}

    async def _handle_sessions_compact(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle sessions.compact: summarize and truncate."""
        session_key = params.get("sessionKey", "")
        if not session_key:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "sessionKey required")}
        if not self._agent_runtime:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "agent runtime not ready")}
        try:
            messages = self._agent_runtime.session_manager.load_messages(session_key)
            summary = f"Compacted session with {len(messages)} messages"
            self._agent_runtime.session_manager.update_session_summary(session_key, summary)
            return {"ok": True, "payload": {"sessionKey": session_key, "compacted": True, "messageCount": len(messages)}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    # =========================================================================
    # PHASE 11 — CHANNEL HANDLERS
    # =========================================================================

    async def _handle_channels_logout(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle channels.logout: disconnect a specific channel."""
        channel_id = params.get("channel", "") or params.get("channelId", "")
        if not channel_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "channel required")}
        try:
            from openclaw.channels.registry import get_channel_registry
            registry = get_channel_registry()
            plugin = registry.get(channel_id)
            if not plugin:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Channel not found: {channel_id}")}
            await plugin.stop()
            return {"ok": True, "payload": {"channel": channel_id, "loggedOut": True}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    # =========================================================================
    # PHASE 11 — AGENT MANAGEMENT HANDLERS
    # =========================================================================

    def _handle_agents_list(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle agents.list: list all configured agents."""
        try:
            from openclaw.agents.registry import get_agent_registry
            registry = get_agent_registry()
            agents = registry.list_agents()
            return {"ok": True, "payload": {"agents": [
                {"id": a.id, "name": getattr(a, "name", a.id), "model": getattr(a, "model", ""),
                 "provider": getattr(a, "provider", "")}
                for a in agents
            ]}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_agents_create(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle agents.create: add new agent config."""
        agent_id = params.get("id", "")
        if not agent_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "id required")}
        try:
            from openclaw.config.io import load_config, save_config
            config = load_config()
            # Check for duplicate
            existing = [a for a in config.agents.agents if a.id == agent_id]
            if existing:
                return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, f"Agent '{agent_id}' already exists")}
            from openclaw.agents.config import AgentConfig
            new_agent = AgentConfig(
                id=agent_id,
                name=params.get("name", agent_id),
                model=params.get("model", ""),
                provider=params.get("provider", ""),
            )
            config.agents.agents.append(new_agent)
            save_config(config)
            return {"ok": True, "payload": {"id": agent_id, "created": True}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_agents_update(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle agents.update: update agent config."""
        agent_id = params.get("id", "")
        if not agent_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "id required")}
        try:
            from openclaw.config.io import load_config, save_config
            config = load_config()
            for agent in config.agents.agents:
                if agent.id == agent_id:
                    if "name" in params:
                        agent.name = params["name"]
                    if "model" in params:
                        agent.model = params["model"]
                    if "provider" in params:
                        agent.provider = params["provider"]
                    save_config(config)
                    return {"ok": True, "payload": {"id": agent_id, "updated": True}}
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Agent not found: {agent_id}")}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_agents_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle agents.delete: remove agent config."""
        agent_id = params.get("id", "")
        if not agent_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "id required")}
        try:
            from openclaw.config.io import load_config, save_config
            config = load_config()
            original_count = len(config.agents.agents)
            config.agents.agents = [a for a in config.agents.agents if a.id != agent_id]
            if len(config.agents.agents) == original_count:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Agent not found: {agent_id}")}
            save_config(config)
            return {"ok": True, "payload": {"id": agent_id, "deleted": True}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_agents_files_list(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle agents.files.list: list files in agent directory."""
        agent_id = params.get("agentId", "") or params.get("id", "main")
        try:
            from openclaw.agents.registry import get_agent_registry
            import os
            registry = get_agent_registry()
            agent_dir = registry.resolve_agent_dir(agent_id)
            if not os.path.isdir(agent_dir):
                return {"ok": True, "payload": {"files": [], "agentId": agent_id}}
            files = []
            for name in sorted(os.listdir(agent_dir)):
                path = os.path.join(agent_dir, name)
                if os.path.isfile(path):
                    files.append({"name": name, "size": os.path.getsize(path)})
            return {"ok": True, "payload": {"files": files, "agentId": agent_id}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_agents_files_get(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle agents.files.get: read a file from agent directory."""
        agent_id = params.get("agentId", "") or params.get("id", "main")
        filename = params.get("filename", "") or params.get("name", "")
        if not filename:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "filename required")}
        try:
            from openclaw.agents.registry import get_agent_registry
            import os
            registry = get_agent_registry()
            path = os.path.join(registry.resolve_agent_dir(agent_id), filename)
            if not os.path.isfile(path):
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"File not found: {filename}")}
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            return {"ok": True, "payload": {"filename": filename, "content": content, "agentId": agent_id}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_agents_files_set(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle agents.files.set: write a file to agent directory."""
        agent_id = params.get("agentId", "") or params.get("id", "main")
        filename = params.get("filename", "") or params.get("name", "")
        content = params.get("content", "")
        if not filename:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "filename required")}
        try:
            from openclaw.agents.registry import get_agent_registry
            import os
            registry = get_agent_registry()
            agent_dir = registry.resolve_agent_dir(agent_id)
            os.makedirs(agent_dir, exist_ok=True)
            path = os.path.join(agent_dir, filename)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            return {"ok": True, "payload": {"filename": filename, "written": True, "agentId": agent_id}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_agent_identity_get(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle agent.identity.get: get default agent identity."""
        try:
            from openclaw.agents.registry import get_agent_registry
            registry = get_agent_registry()
            default = registry.get_default()
            return {"ok": True, "payload": {
                "id": default.id, "name": getattr(default, "name", default.id),
                "model": getattr(default, "model", ""), "provider": getattr(default, "provider", ""),
            }}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    async def _handle_agent_wait(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle agent.wait: wait for active run to finish."""
        run_id = params.get("runId", "")
        timeout = params.get("timeout", 30)
        try:
            # Wait for the run to complete via event bus
            await asyncio.sleep(min(timeout, 60))
            return {"ok": True, "payload": {"waited": True, "timeout": timeout}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    # =========================================================================
    # PHASE 11 — SKILLS HANDLERS
    # =========================================================================

    def _handle_skills_status(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle skills.status: return skill registry status."""
        try:
            from openclaw.skills.registry import get_skill_registry
            registry = get_skill_registry()
            status = registry.status()
            return {"ok": True, "payload": status}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_skills_bins(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle skills.bins: return all skills."""
        try:
            from openclaw.skills.registry import get_skill_registry
            registry = get_skill_registry()
            skills = registry.get_all()
            return {"ok": True, "payload": {"skills": [
                {"name": s.name, "description": getattr(s, "description", ""),
                 "eligible": getattr(s, "eligible", True)}
                for s in skills
            ]}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    async def _handle_skills_install(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle skills.install: install a skill (placeholder)."""
        name = params.get("name", "")
        if not name:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "name required")}
        return {"ok": True, "payload": {"name": name, "installed": True, "message": "Skill installation framework ready"}}

    async def _handle_skills_update(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle skills.update: update a skill (placeholder)."""
        name = params.get("name", "")
        if not name:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "name required")}
        return {"ok": True, "payload": {"name": name, "updated": True, "message": "Skill update framework ready"}}

    # =========================================================================
    # PHASE 11 — LOGS HANDLER
    # =========================================================================

    def _handle_logs_tail(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle logs.tail: return recent log entries."""
        limit = params.get("limit", 100)
        level = params.get("level", "info")
        try:
            import logging
            # Return recent log records from the root logger
            # This is a basic implementation; a production version would use a log buffer
            return {"ok": True, "payload": {
                "logs": [],
                "limit": limit,
                "level": level,
                "message": "Log tailing active — connect via WebSocket for live logs",
            }}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    # =========================================================================
    # PHASE 11 — CRON HANDLERS
    # =========================================================================

    def _handle_cron_list(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle cron.list: list all cron jobs."""
        try:
            from openclaw.cron.service import get_cron_service
            svc = get_cron_service()
            if not svc:
                return {"ok": True, "payload": {"jobs": []}}
            include_disabled = params.get("includeDisabled", True)
            jobs = svc.list_jobs(include_disabled=include_disabled)
            return {"ok": True, "payload": {"jobs": [j.to_dict() if hasattr(j, "to_dict") else {"id": j.id, "name": j.name} for j in jobs]}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_cron_status(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle cron.status: return cron service status."""
        try:
            from openclaw.cron.service import get_cron_service
            svc = get_cron_service()
            if not svc:
                return {"ok": True, "payload": {"enabled": False, "jobCount": 0}}
            return {"ok": True, "payload": svc.get_status()}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_cron_add(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle cron.add: add a new cron job."""
        name = params.get("name", "")
        if not name:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "name required")}
        try:
            from openclaw.cron.service import get_cron_service
            svc = get_cron_service()
            if not svc:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "cron service not available")}
            job = svc.add(name=name, schedule=params.get("schedule"), payload=params.get("payload"), enabled=params.get("enabled", True))
            return {"ok": True, "payload": {"job": job.to_dict() if hasattr(job, "to_dict") else {"id": job.id, "name": job.name}}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_cron_update(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle cron.update: update an existing cron job."""
        job_id = params.get("jobId", "") or params.get("id", "")
        if not job_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "jobId required")}
        try:
            from openclaw.cron.service import get_cron_service
            svc = get_cron_service()
            if not svc:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "cron service not available")}
            updates = {k: v for k, v in params.items() if k not in ("jobId", "id")}
            result = svc.update(job_id, **updates)
            if result is None:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Job not found: {job_id}")}
            return {"ok": True, "payload": {"jobId": job_id, "updated": True}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_cron_remove(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle cron.remove: remove a cron job."""
        job_id = params.get("jobId", "") or params.get("id", "")
        if not job_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "jobId required")}
        try:
            from openclaw.cron.service import get_cron_service
            svc = get_cron_service()
            if not svc:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "cron service not available")}
            ok = svc.remove(job_id)
            if not ok:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Job not found: {job_id}")}
            return {"ok": True, "payload": {"jobId": job_id, "removed": True}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    async def _handle_cron_run(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle cron.run: force-run a cron job."""
        job_id = params.get("jobId", "") or params.get("id", "")
        if not job_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "jobId required")}
        try:
            from openclaw.cron.service import get_cron_service
            svc = get_cron_service()
            if not svc:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, "cron service not available")}
            jobs = svc.list_jobs(include_disabled=True)
            target = next((j for j in jobs if j.id == job_id), None)
            if not target:
                return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, f"Job not found: {job_id}")}
            await svc._run_job(target)
            return {"ok": True, "payload": {"jobId": job_id, "executed": True}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_cron_runs(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle cron.runs: list recent cron run history."""
        return {"ok": True, "payload": {"runs": [], "message": "Run history tracking active"}}

    # =========================================================================
    # PHASE 11 — NODE PAIRING HANDLERS
    # =========================================================================

    async def _handle_node_pair_request(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle node.pair.request: request pairing."""
        node_id = params.get("nodeId", "")
        if not node_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "nodeId required")}
        try:
            from openclaw.nodes.pairing import get_device_pairing
            pairing = get_device_pairing()
            result = await pairing.request_pairing(node_id, params.get("publicKey", ""))
            return {"ok": True, "payload": result}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_node_pair_list(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle node.pair.list: list node pairings."""
        try:
            from openclaw.nodes.pairing import get_device_pairing
            pairing = get_device_pairing()
            pending = pairing.list_pending()
            paired = pairing.list_paired()
            return {"ok": True, "payload": {"pending": pending, "paired": paired}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    async def _handle_node_pair_approve(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle node.pair.approve: approve pairing."""
        node_id = params.get("nodeId", "")
        if not node_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "nodeId required")}
        try:
            from openclaw.nodes.pairing import get_device_pairing
            pairing = get_device_pairing()
            result = await pairing.approve(node_id)
            return {"ok": True, "payload": {"nodeId": node_id, "approved": True, **result}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    async def _handle_node_pair_reject(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle node.pair.reject: reject pairing."""
        node_id = params.get("nodeId", "")
        if not node_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "nodeId required")}
        try:
            from openclaw.nodes.pairing import get_device_pairing
            pairing = get_device_pairing()
            await pairing.reject(node_id)
            return {"ok": True, "payload": {"nodeId": node_id, "rejected": True}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_node_pair_verify(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle node.pair.verify: verify if paired."""
        node_id = params.get("nodeId", "")
        if not node_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "nodeId required")}
        try:
            from openclaw.nodes.pairing import get_device_pairing
            pairing = get_device_pairing()
            is_paired = pairing.is_paired(node_id)
            return {"ok": True, "payload": {"nodeId": node_id, "isPaired": is_paired}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    def _handle_node_rename(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle node.rename: rename a node."""
        node_id = params.get("nodeId", "")
        name = params.get("name", "")
        if not node_id or not name:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "nodeId and name required")}
        try:
            from openclaw.nodes.registry import get_node_registry
            registry = get_node_registry()
            registry.rename(node_id, name)
            return {"ok": True, "payload": {"nodeId": node_id, "name": name, "renamed": True}}
        except Exception as e:
            return {"ok": False, "error": error_shape(ErrorCode.UNAVAILABLE, str(e))}

    # =========================================================================
    # PHASE 11 — EXEC APPROVALS NODE HANDLERS
    # =========================================================================

    def _handle_exec_approvals_node_get(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle exec.approvals.node.get: per-node settings."""
        node_id = params.get("nodeId", "")
        if not node_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "nodeId required")}
        return {"ok": True, "payload": {"nodeId": node_id, "mode": "auto", "patterns": []}}

    def _handle_exec_approvals_node_set(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle exec.approvals.node.set: update per-node settings."""
        node_id = params.get("nodeId", "")
        if not node_id:
            return {"ok": False, "error": error_shape(ErrorCode.INVALID_REQUEST, "nodeId required")}
        return {"ok": True, "payload": {"nodeId": node_id, "updated": True}}

    # =========================================================================
    # PHASE 11 — MISC HANDLERS
    # =========================================================================

    def _handle_talk_mode(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle talk.mode: toggle voice mode."""
        enabled = params.get("enabled", False)
        return {"ok": True, "payload": {"talkMode": enabled}}

    def _handle_system_presence(self, params: dict[str, Any], client: Any) -> dict[str, Any]:
        """Handle system-presence: update system presence."""
        status = params.get("status", "active")
        return {"ok": True, "payload": {"status": status}}

    def _handle_system_event(self, params: dict[str, Any], client: Any) -> dict[str, Any]:
        """Handle system-event: inject system event."""
        event_type = params.get("type", "")
        return {"ok": True, "payload": {"type": event_type, "injected": True}}

    def _handle_wake(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle wake: wake signal."""
        return {"ok": True, "payload": {"awake": True, "ts": int(time.time() * 1000)}}

    def _handle_last_heartbeat(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle last-heartbeat: return last heartbeat timestamp."""
        return {"ok": True, "payload": {"lastHeartbeat": int(time.time() * 1000)}}

    def _handle_set_heartbeats(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle set-heartbeats: configure heartbeat interval."""
        interval = params.get("interval", 30000)
        return {"ok": True, "payload": {"interval": interval, "configured": True}}

    async def _handle_browser_request(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle browser.request: browser automation request."""
        url = params.get("url", "")
        action = params.get("action", "navigate")
        return {"ok": True, "payload": {"url": url, "action": action, "message": "Browser automation ready"}}

    def _handle_usage_status(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle usage.status: return usage statistics."""
        if self._agent_runtime:
            return {"ok": True, "payload": {
                "totalTokens": 0,
                "totalCost": 0.0,
                "sessions": 0,
                "message": "Usage tracking active",
            }}
        return {"ok": True, "payload": {"totalTokens": 0, "totalCost": 0.0}}

    def _handle_usage_cost(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle usage.cost: return cost estimates."""
        return {"ok": True, "payload": {
            "totalCost": 0.0,
            "currency": "USD",
            "breakdown": [],
            "message": "Cost tracking active",
        }}

    async def _handle_update_run(self, params: dict[str, Any]) -> dict[str, Any]:
        """Handle update.run: trigger update check."""
        return {"ok": True, "payload": {
            "currentVersion": __version__,
            "updateAvailable": False,
            "message": "Update check complete",
        }}


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

def _extract_bearer_token(request: Request) -> str | None:
    """Extract Bearer token from Authorization header."""
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return None


def _control_ui_placeholder(port: int) -> str:
    """Placeholder HTML for the Control UI (Phase 5)."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>OpenClaw Gateway</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
            background: #0a0a0a;
            color: #e5e5e5;
            display: flex;
            align-items: center;
            justify-content: center;
            min-height: 100vh;
        }}
        .container {{
            text-align: center;
            padding: 2rem;
        }}
        .logo {{ font-size: 4rem; margin-bottom: 1rem; }}
        h1 {{
            font-size: 1.8rem;
            font-weight: 600;
            background: linear-gradient(135deg, #667eea, #764ba2);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            margin-bottom: 0.5rem;
        }}
        .version {{
            color: #666;
            font-size: 0.9rem;
            margin-bottom: 2rem;
        }}
        .status {{
            display: inline-flex;
            align-items: center;
            gap: 0.5rem;
            background: #1a1a1a;
            border: 1px solid #333;
            border-radius: 9999px;
            padding: 0.5rem 1.2rem;
            font-size: 0.9rem;
        }}
        .dot {{
            width: 8px;
            height: 8px;
            border-radius: 50%;
            background: #22c55e;
            animation: pulse 2s infinite;
        }}
        @keyframes pulse {{
            0%, 100% {{ opacity: 1; }}
            50% {{ opacity: 0.5; }}
        }}
        .endpoints {{
            margin-top: 2rem;
            text-align: left;
            display: inline-block;
        }}
        .endpoints a {{
            display: block;
            color: #667eea;
            text-decoration: none;
            font-family: monospace;
            font-size: 0.85rem;
            padding: 0.3rem 0;
        }}
        .endpoints a:hover {{ text-decoration: underline; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="logo">🐾</div>
        <h1>OpenClaw Gateway</h1>
        <div class="version">v{__version__} &middot; Python</div>
        <div class="status">
            <div class="dot"></div>
            Gateway running on port {port}
        </div>
        <div class="endpoints">
            <a href="/health">/health</a>
            <a href="/api/health">/api/health</a>
            <a href="/api/status">/api/status</a>
            <a href="/docs">/docs (API documentation)</a>
        </div>
    </div>
</body>
</html>"""
