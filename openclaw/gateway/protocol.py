"""
Gateway Protocol: Frame types and schemas
==========================================

This module defines the WebSocket protocol — the "language" that clients and
the gateway speak to each other.

HOW THE PROTOCOL WORKS (from studying reference-repo):

    Client connects via WebSocket
        ↓
    Server sends EVENT: {"type": "event", "event": "connect.challenge", "payload": {"nonce": "...", "ts": ...}}
        ↓
    Client sends REQUEST: {"type": "req", "id": "abc", "method": "connect", "params": {...}}
        ↓
    Server authenticates, then sends RESPONSE:
        {"type": "res", "id": "abc", "ok": true, "payload": {"type": "hello-ok", ...}}
        ↓
    Client is now connected. Can send requests, receives events.

THREE FRAME TYPES (discriminated union on "type" field):
    1. RequestFrame  → type: "req"   — Client → Server (asking for something)
    2. ResponseFrame → type: "res"   — Server → Client (answer to a request)
    3. EventFrame    → type: "event" — Server → Client(s) (broadcast notification)

Reference: reference-repo/src/gateway/protocol/schema/frames.ts
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


# =============================================================================
# ENUMS — Valid client identifiers and modes
# =============================================================================
# Reference: reference-repo/src/gateway/protocol/client-info.ts

class GatewayClientId(str, Enum):
    """Which type of client is connecting. Each native app, CLI, or UI has its own ID."""
    WEBCHAT_UI = "webchat-ui"
    CONTROL_UI = "openclaw-control-ui"
    WEBCHAT = "webchat"
    CLI = "cli"
    GATEWAY_CLIENT = "gateway-client"
    MACOS_APP = "openclaw-macos"
    IOS_APP = "openclaw-ios"
    ANDROID_APP = "openclaw-android"
    NODE_HOST = "node-host"
    TEST = "test"
    FINGERPRINT = "fingerprint"
    PROBE = "openclaw-probe"


class GatewayClientMode(str, Enum):
    """What 'mode' the client operates in. Determines capabilities."""
    WEBCHAT = "webchat"
    CLI = "cli"
    UI = "ui"
    BACKEND = "backend"
    NODE = "node"
    PROBE = "probe"
    TEST = "test"


class GatewayClientCap(str, Enum):
    """Capabilities a client can declare."""
    TOOL_EVENTS = "tool-events"


# =============================================================================
# ERROR CODES — Standard error codes for protocol responses
# =============================================================================
# Reference: reference-repo/src/gateway/protocol/schema/error-codes.ts

class ErrorCode(str, Enum):
    NOT_LINKED = "NOT_LINKED"
    NOT_PAIRED = "NOT_PAIRED"
    AGENT_TIMEOUT = "AGENT_TIMEOUT"
    INVALID_REQUEST = "INVALID_REQUEST"
    UNAVAILABLE = "UNAVAILABLE"


# =============================================================================
# PYDANTIC MODELS — Frame schemas
# =============================================================================
# Reference: reference-repo/src/gateway/protocol/schema/frames.ts

class ErrorShape(BaseModel):
    """Error detail inside a response frame."""
    code: str
    message: str
    details: Any | None = None
    retryable: bool | None = None
    retry_after_ms: int | None = Field(None, alias="retryAfterMs")

    model_config = {"populate_by_name": True}


class ClientInfo(BaseModel):
    """Information about a connecting client."""
    id: str  # GatewayClientId value
    display_name: str | None = Field(None, alias="displayName")
    version: str
    platform: str
    device_family: str | None = Field(None, alias="deviceFamily")
    model_identifier: str | None = Field(None, alias="modelIdentifier")
    mode: str  # GatewayClientMode value
    instance_id: str | None = Field(None, alias="instanceId")

    model_config = {"populate_by_name": True}


class DeviceAuth(BaseModel):
    """Device authentication info for native apps."""
    id: str
    public_key: str = Field(alias="publicKey")
    signature: str
    signed_at: int = Field(alias="signedAt")
    nonce: str | None = None

    model_config = {"populate_by_name": True}


class ConnectAuth(BaseModel):
    """Authentication credentials in connect request."""
    token: str | None = None
    password: str | None = None


class ConnectParams(BaseModel):
    """
    Parameters for the 'connect' method — the handshake request.

    Reference: ConnectParamsSchema in frames.ts
    This is what the client sends as the first request after receiving
    the connect.challenge event.
    """
    min_protocol: int = Field(alias="minProtocol", ge=1)
    max_protocol: int = Field(alias="maxProtocol", ge=1)
    client: ClientInfo
    caps: list[str] = Field(default_factory=list)
    commands: list[str] | None = None
    permissions: dict[str, bool] | None = None
    path_env: str | None = Field(None, alias="pathEnv")
    role: str | None = None
    scopes: list[str] | None = None
    device: DeviceAuth | None = None
    auth: ConnectAuth | None = None
    locale: str | None = None
    user_agent: str | None = Field(None, alias="userAgent")

    model_config = {"populate_by_name": True}


# --- Snapshot types (sent in hello-ok) ---
# Reference: reference-repo/src/gateway/protocol/schema/snapshot.ts

class PresenceEntry(BaseModel):
    """A client's presence (online status)."""
    host: str | None = None
    ip: str | None = None
    version: str | None = None
    platform: str | None = None
    device_family: str | None = Field(None, alias="deviceFamily")
    model_identifier: str | None = Field(None, alias="modelIdentifier")
    mode: str | None = None
    last_input_seconds: int | None = Field(None, alias="lastInputSeconds")
    reason: str | None = None
    tags: list[str] | None = None
    text: str | None = None
    ts: int = 0
    device_id: str | None = Field(None, alias="deviceId")
    roles: list[str] | None = None
    scopes: list[str] | None = None
    instance_id: str | None = Field(None, alias="instanceId")

    model_config = {"populate_by_name": True}


class StateVersion(BaseModel):
    """State version counters for optimistic concurrency."""
    presence: int = 0
    health: int = 0


class SessionDefaults(BaseModel):
    """Default session routing info."""
    default_agent_id: str = Field(alias="defaultAgentId")
    main_key: str = Field(alias="mainKey")
    main_session_key: str = Field(alias="mainSessionKey")
    scope: str | None = None

    model_config = {"populate_by_name": True}


class Snapshot(BaseModel):
    """
    Server state snapshot, sent on connect in hello-ok.
    Clients use this to initialize their local state.
    """
    presence: list[PresenceEntry] = Field(default_factory=list)
    health: Any = Field(default_factory=dict)
    state_version: StateVersion = Field(
        default_factory=StateVersion, alias="stateVersion"
    )
    uptime_ms: int = Field(0, alias="uptimeMs")
    config_path: str | None = Field(None, alias="configPath")
    state_dir: str | None = Field(None, alias="stateDir")
    session_defaults: SessionDefaults | None = Field(None, alias="sessionDefaults")

    model_config = {"populate_by_name": True}


class ServerInfo(BaseModel):
    """Server identification in hello-ok."""
    version: str
    commit: str | None = None
    host: str | None = None
    conn_id: str = Field(alias="connId")

    model_config = {"populate_by_name": True}


class Features(BaseModel):
    """Server capabilities advertised in hello-ok."""
    methods: list[str] = Field(default_factory=list)
    events: list[str] = Field(default_factory=list)


class Policy(BaseModel):
    """Server policy limits sent in hello-ok."""
    max_payload: int = Field(alias="maxPayload")
    max_buffered_bytes: int = Field(alias="maxBufferedBytes")
    tick_interval_ms: int = Field(alias="tickIntervalMs")

    model_config = {"populate_by_name": True}


class HelloOk(BaseModel):
    """
    The 'hello-ok' response payload — sent when the connect handshake succeeds.

    Reference: HelloOkSchema in frames.ts
    """
    type: str = "hello-ok"
    protocol: int
    server: ServerInfo
    features: Features
    snapshot: Snapshot
    canvas_host_url: str | None = Field(None, alias="canvasHostUrl")
    auth: dict[str, Any] | None = None
    policy: Policy

    model_config = {"populate_by_name": True}


# --- Frame types ---

class RequestFrame(BaseModel):
    """Client → Server: request with a method call."""
    type: str = "req"
    id: str
    method: str
    params: Any | None = None


class ResponseFrame(BaseModel):
    """Server → Client: response to a request."""
    type: str = "res"
    id: str
    ok: bool
    payload: Any | None = None
    error: ErrorShape | None = None


class EventFrame(BaseModel):
    """Server → Client(s): broadcast event notification."""
    type: str = "event"
    event: str
    payload: Any | None = None
    seq: int | None = None
    state_version: StateVersion | None = Field(None, alias="stateVersion")

    model_config = {"populate_by_name": True}


# =============================================================================
# CONSTANTS — Server settings matching the reference
# =============================================================================
# Reference: reference-repo/src/gateway/server-constants.ts

# Current protocol version (must match native apps: v3)
PROTOCOL_VERSION = 3

# Maximum incoming WebSocket frame size
MAX_PAYLOAD_BYTES = 512 * 1024  # 512 KB

# Per-connection send buffer limit — if exceeded, connection is slow
MAX_BUFFERED_BYTES = int(1.5 * 1024 * 1024)  # 1.5 MB

# Time a client has to complete the connect handshake
HANDSHAKE_TIMEOUT_MS = 10_000  # 10 seconds

# Tick interval — server sends periodic "tick" events
TICK_INTERVAL_S = 30  # 30 seconds

# Health status refresh interval
HEALTH_REFRESH_INTERVAL_S = 60  # 60 seconds

# Deduplication settings
DEDUPE_TTL_S = 5 * 60  # 5 minutes
DEDUPE_MAX = 1000


# =============================================================================
# METHOD & EVENT LISTS — What the gateway supports
# =============================================================================
# Reference: reference-repo/src/gateway/server-methods-list.ts

# Base methods available on the gateway (subset for Phase 1)
# We'll expand this list as we implement more phases
GATEWAY_METHODS = [
    "health",
    "status",
    "config.get",
    "config.set",
    "config.apply",
    "config.patch",
    "config.schema",
    "sessions.list",
    "sessions.preview",
    "sessions.patch",
    "sessions.reset",
    "sessions.delete",
    "sessions.compact",
    "channels.status",
    "channels.logout",
    "models.list",
    "agents.list",
    "agents.create",
    "agents.update",
    "agents.delete",
    "agents.files.list",
    "agents.files.get",
    "agents.files.set",
    "skills.status",
    "skills.bins",
    "skills.install",
    "skills.update",
    "logs.tail",
    "send",
    "agent",
    "agent.identity.get",
    "agent.wait",
    "chat.history",
    "chat.abort",
    "chat.send",
    "cron.list",
    "cron.status",
    "cron.add",
    "cron.update",
    "cron.remove",
    "cron.run",
    "cron.runs",
    "node.list",
    "node.describe",
    "node.invoke",
    "node.invoke.result",
    "node.event",
    "node.pair.request",
    "node.pair.list",
    "node.pair.approve",
    "node.pair.reject",
    "node.pair.verify",
    "node.rename",
    "device.pair.list",
    "device.pair.approve",
    "device.pair.reject",
    "device.token.rotate",
    "device.token.revoke",
    "exec.approvals.get",
    "exec.approvals.set",
    "exec.approvals.node.get",
    "exec.approvals.node.set",
    "exec.approval.request",
    "exec.approval.resolve",
    "wizard.start",
    "wizard.next",
    "wizard.cancel",
    "wizard.status",
    "talk.mode",
    "system-presence",
    "system-event",
    "wake",
    "last-heartbeat",
    "set-heartbeats",
    "browser.request",
    "usage.status",
    "usage.cost",
    "update.run",
]

# Events the server can broadcast
GATEWAY_EVENTS = [
    "connect.challenge",
    "agent",
    "chat",
    "presence",
    "tick",
    "talk.mode",
    "shutdown",
    "health",
    "heartbeat",
    "cron",
    "node.pair.requested",
    "node.pair.resolved",
    "node.invoke.request",
    "device.pair.requested",
    "device.pair.resolved",
    "voicewake.changed",
    "exec.approval.requested",
    "exec.approval.resolved",
]


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

def error_shape(
    code: str,
    message: str,
    *,
    details: Any | None = None,
    retryable: bool | None = None,
    retry_after_ms: int | None = None,
) -> dict[str, Any]:
    """Create a standardized error shape dictionary.

    Reference: errorShape() in error-codes.ts
    """
    result: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        result["details"] = details
    if retryable is not None:
        result["retryable"] = retryable
    if retry_after_ms is not None:
        result["retryAfterMs"] = retry_after_ms
    return result


def make_response(request_id: str, *, ok: bool, payload: Any = None, error: Any = None) -> dict:
    """Build a response frame dict, ready to be JSON-serialized and sent."""
    frame: dict[str, Any] = {"type": "res", "id": request_id, "ok": ok}
    if payload is not None:
        frame["payload"] = payload
    if error is not None:
        frame["error"] = error
    return frame


def make_event(
    event: str,
    payload: Any = None,
    *,
    seq: int | None = None,
    state_version: dict[str, int] | None = None,
) -> dict:
    """Build an event frame dict, ready to be JSON-serialized and sent."""
    frame: dict[str, Any] = {"type": "event", "event": event}
    if payload is not None:
        frame["payload"] = payload
    if seq is not None:
        frame["seq"] = seq
    if state_version is not None:
        frame["stateVersion"] = state_version
    return frame
