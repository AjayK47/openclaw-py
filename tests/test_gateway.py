"""
Tests for the Gateway Server (Phase 1)
=======================================

Tests cover:
1. Protocol schema validation (frame types, enums)
2. Authentication (password mode, token mode, local requests)
3. HTTP endpoints (/health, /api/health, /api/status)
4. WebSocket connection lifecycle (connect.challenge → connect → hello-ok)
"""

from __future__ import annotations

import json
import pytest
from unittest.mock import patch


# =============================
# 1. Protocol Tests
# =============================

class TestProtocol:
    """Test protocol schemas and helpers."""

    def test_gateway_client_ids(self):
        from openclaw.gateway.protocol import GatewayClientId
        assert GatewayClientId.CLI.value == "cli"
        assert GatewayClientId.WEBCHAT_UI.value == "webchat-ui"
        assert GatewayClientId.MACOS_APP.value == "openclaw-macos"

    def test_gateway_client_modes(self):
        from openclaw.gateway.protocol import GatewayClientMode
        assert GatewayClientMode.CLI.value == "cli"
        assert GatewayClientMode.UI.value == "ui"
        assert GatewayClientMode.BACKEND.value == "backend"

    def test_error_codes(self):
        from openclaw.gateway.protocol import ErrorCode
        assert ErrorCode.INVALID_REQUEST.value == "INVALID_REQUEST"
        assert ErrorCode.UNAVAILABLE.value == "UNAVAILABLE"

    def test_error_shape_helper(self):
        from openclaw.gateway.protocol import error_shape, ErrorCode
        err = error_shape(ErrorCode.INVALID_REQUEST, "bad input")
        assert err["code"] == "INVALID_REQUEST"
        assert err["message"] == "bad input"
        assert "details" not in err

    def test_error_shape_with_details(self):
        from openclaw.gateway.protocol import error_shape, ErrorCode
        err = error_shape(
            ErrorCode.UNAVAILABLE, "try later",
            retryable=True, retry_after_ms=5000
        )
        assert err["retryable"] is True
        assert err["retryAfterMs"] == 5000

    def test_make_response(self):
        from openclaw.gateway.protocol import make_response
        resp = make_response("req-1", ok=True, payload={"status": "ok"})
        assert resp["type"] == "res"
        assert resp["id"] == "req-1"
        assert resp["ok"] is True
        assert resp["payload"]["status"] == "ok"

    def test_make_response_error(self):
        from openclaw.gateway.protocol import make_response
        resp = make_response("req-2", ok=False, error={"code": "ERR", "message": "fail"})
        assert resp["ok"] is False
        assert resp["error"]["code"] == "ERR"

    def test_make_event(self):
        from openclaw.gateway.protocol import make_event
        evt = make_event("tick", {"ts": 12345}, seq=1)
        assert evt["type"] == "event"
        assert evt["event"] == "tick"
        assert evt["payload"]["ts"] == 12345
        assert evt["seq"] == 1

    def test_connect_params_parsing(self):
        from openclaw.gateway.protocol import ConnectParams
        params = ConnectParams.model_validate({
            "minProtocol": 3,
            "maxProtocol": 3,
            "client": {
                "id": "cli",
                "version": "1.0",
                "platform": "macOS",
                "mode": "cli",
            },
            "auth": {
                "password": "secret",
            },
        })
        assert params.min_protocol == 3
        assert params.client.id == "cli"
        assert params.client.mode == "cli"
        assert params.auth.password == "secret"

    def test_connect_params_with_caps(self):
        from openclaw.gateway.protocol import ConnectParams
        params = ConnectParams.model_validate({
            "minProtocol": 3,
            "maxProtocol": 3,
            "client": {
                "id": "webchat-ui",
                "version": "2.0",
                "platform": "web",
                "mode": "webchat",
            },
            "caps": ["tool-events"],
            "role": "operator",
            "scopes": ["operator.admin"],
        })
        assert params.caps == ["tool-events"]
        assert params.role == "operator"
        assert params.scopes == ["operator.admin"]

    def test_constants_match_reference(self):
        from openclaw.gateway.protocol import (
            MAX_PAYLOAD_BYTES,
            MAX_BUFFERED_BYTES,
            HANDSHAKE_TIMEOUT_MS,
            TICK_INTERVAL_S,
        )
        assert MAX_PAYLOAD_BYTES == 512 * 1024
        assert MAX_BUFFERED_BYTES == int(1.5 * 1024 * 1024)
        assert HANDSHAKE_TIMEOUT_MS == 10_000
        assert TICK_INTERVAL_S == 30

    def test_gateway_methods_list_not_empty(self):
        from openclaw.gateway.protocol import GATEWAY_METHODS
        assert len(GATEWAY_METHODS) > 0
        assert "health" in GATEWAY_METHODS
        assert "config.get" in GATEWAY_METHODS
        assert "chat.send" in GATEWAY_METHODS

    def test_gateway_events_list_not_empty(self):
        from openclaw.gateway.protocol import GATEWAY_EVENTS
        assert len(GATEWAY_EVENTS) > 0
        assert "connect.challenge" in GATEWAY_EVENTS
        assert "tick" in GATEWAY_EVENTS
        assert "shutdown" in GATEWAY_EVENTS


# =============================
# 2. Auth Tests
# =============================

class TestAuth:
    """Test gateway authentication."""

    def test_resolve_auth_defaults(self):
        from openclaw.gateway.auth import resolve_gateway_auth
        auth = resolve_gateway_auth()
        assert auth.mode == "token"
        assert auth.token is None
        assert auth.password is None
        assert auth.allow_unauthenticated is False

    def test_resolve_auth_password_mode(self):
        from openclaw.gateway.auth import resolve_gateway_auth
        auth = resolve_gateway_auth(password="secret")
        assert auth.mode == "password"
        assert auth.password == "secret"

    def test_resolve_auth_token_mode(self):
        from openclaw.gateway.auth import resolve_gateway_auth
        auth = resolve_gateway_auth(token="my-token")
        assert auth.mode == "token"
        assert auth.token == "my-token"

    def test_resolve_auth_from_env(self):
        from openclaw.gateway.auth import resolve_gateway_auth
        with patch.dict("os.environ", {"OPENCLAW_GATEWAY_PASSWORD": "env-pass"}):
            auth = resolve_gateway_auth()
            assert auth.mode == "password"
            assert auth.password == "env-pass"

    def test_resolve_auth_from_env_token(self):
        from openclaw.gateway.auth import resolve_gateway_auth
        with patch.dict("os.environ", {"OPENCLAW_GATEWAY_TOKEN": "env-token"}):
            auth = resolve_gateway_auth()
            assert auth.mode == "token"
            assert auth.token == "env-token"

    def test_authorize_unauthenticated(self):
        from openclaw.gateway.auth import ResolvedGatewayAuth, authorize_gateway_connect
        auth = ResolvedGatewayAuth(allow_unauthenticated=True)
        result = authorize_gateway_connect(auth=auth)
        assert result.ok is True
        assert result.method == "unauthenticated"

    def test_authorize_password_success(self):
        from openclaw.gateway.auth import ResolvedGatewayAuth, authorize_gateway_connect
        auth = ResolvedGatewayAuth(mode="password", password="secret")
        result = authorize_gateway_connect(auth=auth, connect_password="secret")
        assert result.ok is True
        assert result.method == "password"

    def test_authorize_password_mismatch(self):
        from openclaw.gateway.auth import ResolvedGatewayAuth, authorize_gateway_connect
        auth = ResolvedGatewayAuth(mode="password", password="secret")
        result = authorize_gateway_connect(auth=auth, connect_password="wrong")
        assert result.ok is False
        assert result.reason == "password_mismatch"

    def test_authorize_password_missing(self):
        from openclaw.gateway.auth import ResolvedGatewayAuth, authorize_gateway_connect
        auth = ResolvedGatewayAuth(mode="password", password="secret")
        result = authorize_gateway_connect(auth=auth)
        assert result.ok is False
        assert result.reason == "password_missing"

    def test_authorize_token_success(self):
        from openclaw.gateway.auth import ResolvedGatewayAuth, authorize_gateway_connect
        auth = ResolvedGatewayAuth(mode="token", token="my-token")
        result = authorize_gateway_connect(auth=auth, connect_token="my-token")
        assert result.ok is True
        assert result.method == "token"

    def test_authorize_token_mismatch(self):
        from openclaw.gateway.auth import ResolvedGatewayAuth, authorize_gateway_connect
        auth = ResolvedGatewayAuth(mode="token", token="my-token")
        result = authorize_gateway_connect(auth=auth, connect_token="bad-token")
        assert result.ok is False
        assert result.reason == "token_mismatch"

    def test_authorize_local_request_no_token(self):
        from openclaw.gateway.auth import ResolvedGatewayAuth, authorize_gateway_connect
        auth = ResolvedGatewayAuth(mode="token", token=None)
        result = authorize_gateway_connect(auth=auth, client_host="127.0.0.1")
        assert result.ok is True
        assert result.method == "local"

    def test_authorize_http_local(self):
        from openclaw.gateway.auth import ResolvedGatewayAuth, authorize_http_request
        auth = ResolvedGatewayAuth(mode="password", password="secret")
        result = authorize_http_request(auth=auth, client_host="127.0.0.1")
        assert result.ok is True
        assert result.method == "local"

    def test_authorize_http_bearer(self):
        from openclaw.gateway.auth import ResolvedGatewayAuth, authorize_http_request
        auth = ResolvedGatewayAuth(mode="token", token="my-token")
        result = authorize_http_request(
            auth=auth, bearer_token="my-token", client_host="192.168.1.1"
        )
        assert result.ok is True

    def test_is_local_request(self):
        from openclaw.gateway.auth import is_local_request
        assert is_local_request("127.0.0.1") is True
        assert is_local_request("::1") is True
        assert is_local_request("localhost") is True
        assert is_local_request("192.168.1.1") is False
        assert is_local_request(None) is False

    def test_timing_safe_comparison(self):
        """Verify our safe comparison works correctly."""
        from openclaw.gateway.auth import _safe_equal
        assert _safe_equal("secret", "secret") is True
        assert _safe_equal("secret", "wrong") is False
        assert _safe_equal("", "") is True


# =============================
# 3. HTTP Endpoint Tests
# =============================

class TestHTTPEndpoints:
    """Test HTTP endpoints using TestClient."""

    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient
        from openclaw.gateway.server import GatewayServer
        server = GatewayServer(host="127.0.0.1", port=18789)
        return TestClient(server.app)

    def test_health_endpoint(self, client):
        response = client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"

    def test_api_health_endpoint(self, client):
        response = client.get("/api/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert "version" in data
        assert "uptimeMs" in data
        assert "clients" in data
        assert data["clients"] == 0

    def test_api_status_endpoint(self, client):
        response = client.get("/api/status")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["port"] == 18789
        assert data["clientCount"] == 0
        assert "auth" in data

    def test_root_returns_html(self, client):
        response = client.get("/")
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        assert "OpenClaw Gateway" in response.text

    def test_docs_endpoint(self, client):
        """FastAPI auto-generates API docs."""
        response = client.get("/docs")
        assert response.status_code == 200


# =============================
# 4. WebSocket Tests
# =============================

class TestWebSocket:
    """Test WebSocket connection lifecycle."""

    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient
        from openclaw.gateway.server import GatewayServer
        server = GatewayServer(host="127.0.0.1", port=18789)
        return TestClient(server.app)

    def test_ws_connect_challenge(self, client):
        """Server should send connect.challenge event immediately."""
        with client.websocket_connect("/ws") as ws:
            data = ws.receive_json()
            assert data["type"] == "event"
            assert data["event"] == "connect.challenge"
            assert "nonce" in data["payload"]
            assert "ts" in data["payload"]

    def test_ws_full_handshake(self, client):
        """Complete handshake: challenge → connect → hello-ok."""
        with client.websocket_connect("/ws") as ws:
            # 1. Receive challenge
            challenge = ws.receive_json()
            assert challenge["event"] == "connect.challenge"

            # 2. Send connect request
            ws.send_json({
                "type": "req",
                "id": "connect-1",
                "method": "connect",
                "params": {
                    "minProtocol": 3,
                    "maxProtocol": 3,
                    "client": {
                        "id": "test",
                        "version": "1.0",
                        "platform": "test",
                        "mode": "test",
                    },
                },
            })

            # 3. Receive hello-ok response
            response = ws.receive_json()
            assert response["type"] == "res"
            assert response["id"] == "connect-1"
            assert response["ok"] is True

            payload = response["payload"]
            assert payload["type"] == "hello-ok"
            assert payload["protocol"] == 3
            assert "server" in payload
            assert "features" in payload
            assert "snapshot" in payload
            assert "policy" in payload

            # Verify server info
            assert payload["server"]["version"] is not None
            assert payload["server"]["connId"] is not None

            # Verify features
            assert "health" in payload["features"]["methods"]
            assert "connect.challenge" in payload["features"]["events"]

            # Verify policy
            assert payload["policy"]["maxPayload"] == 512 * 1024
            assert payload["policy"]["tickIntervalMs"] == 30_000

    def test_ws_handshake_with_password(self, client):
        """Test handshake with password auth."""
        # The default config has allow_unauthenticated=True
        with client.websocket_connect("/ws") as ws:
            challenge = ws.receive_json()

            ws.send_json({
                "type": "req",
                "id": "connect-2",
                "method": "connect",
                "params": {
                    "minProtocol": 3,
                    "maxProtocol": 3,
                    "client": {
                        "id": "cli",
                        "version": "1.0",
                        "platform": "macOS",
                        "mode": "cli",
                    },
                    "auth": {
                        "password": "test-password",
                    },
                },
            })

            response = ws.receive_json()
            assert response["ok"] is True

    def test_ws_method_health(self, client):
        """After connecting, the 'health' method should work."""
        with client.websocket_connect("/ws") as ws:
            # Complete handshake
            ws.receive_json()  # challenge
            ws.send_json({
                "type": "req",
                "id": "connect",
                "method": "connect",
                "params": {
                    "minProtocol": 3,
                    "maxProtocol": 3,
                    "client": {
                        "id": "test",
                        "version": "1.0",
                        "platform": "test",
                        "mode": "test",
                    },
                },
            })
            ws.receive_json()  # hello-ok

            # Skip any presence broadcast event(s)
            # (broadcast might arrive before our health request)

            # Send health request
            ws.send_json({
                "type": "req",
                "id": "health-1",
                "method": "health",
            })

            # We might receive broadcast events before health response
            # Keep reading until we get our response
            while True:
                msg = ws.receive_json()
                if msg.get("type") == "res" and msg.get("id") == "health-1":
                    break

            assert msg["ok"] is True
            assert msg["payload"]["status"] == "ok"

    def test_ws_method_status(self, client):
        """After connecting, the 'status' method should work."""
        with client.websocket_connect("/ws") as ws:
            # Complete handshake
            ws.receive_json()  # challenge
            ws.send_json({
                "type": "req",
                "id": "connect",
                "method": "connect",
                "params": {
                    "minProtocol": 3,
                    "maxProtocol": 3,
                    "client": {
                        "id": "test",
                        "version": "1.0",
                        "platform": "test",
                        "mode": "test",
                    },
                },
            })
            ws.receive_json()  # hello-ok

            # Send status request
            ws.send_json({
                "type": "req",
                "id": "status-1",
                "method": "status",
            })

            # Read until we get our response
            while True:
                msg = ws.receive_json()
                if msg.get("type") == "res" and msg.get("id") == "status-1":
                    break

            assert msg["ok"] is True
            assert msg["payload"]["status"] == "ok"
            assert msg["payload"]["clientCount"] >= 1  # at least us

    def test_ws_unknown_method(self, client):
        """Unknown methods should return an error."""
        with client.websocket_connect("/ws") as ws:
            # Complete handshake
            ws.receive_json()  # challenge
            ws.send_json({
                "type": "req",
                "id": "connect",
                "method": "connect",
                "params": {
                    "minProtocol": 3,
                    "maxProtocol": 3,
                    "client": {
                        "id": "test",
                        "version": "1.0",
                        "platform": "test",
                        "mode": "test",
                    },
                },
            })
            ws.receive_json()  # hello-ok

            # Send unknown method
            ws.send_json({
                "type": "req",
                "id": "bad-1",
                "method": "totally.unknown.method",
            })

            # Read until we get our response
            while True:
                msg = ws.receive_json()
                if msg.get("type") == "res" and msg.get("id") == "bad-1":
                    break

            assert msg["ok"] is False
            assert msg["error"]["code"] == "INVALID_REQUEST"


# =============================
# 5. State Tests
# =============================

class TestGatewayState:
    """Test gateway state management."""

    def test_state_initialization(self):
        from openclaw.gateway.state import GatewayState
        state = GatewayState()
        assert state.client_count == 0
        assert state.presence_version == 1
        assert state.health_version == 1
        assert state.uptime_ms >= 0

    def test_state_version_increment(self):
        from openclaw.gateway.state import GatewayState
        state = GatewayState()
        v1 = state.presence_version
        v2 = state.increment_presence_version()
        assert v2 == v1 + 1
        assert state.presence_version == v2

    def test_build_snapshot(self):
        from openclaw.gateway.state import GatewayState
        state = GatewayState()
        snap = state.build_snapshot(config_path="/test/path")
        assert snap["configPath"] == "/test/path"
        assert snap["presence"] == []
        assert snap["stateVersion"]["presence"] >= 1
        assert snap["uptimeMs"] >= 0
        assert snap["sessionDefaults"]["defaultAgentId"] == "main"
