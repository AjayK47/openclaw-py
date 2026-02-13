"""
Tests for Phase 8: Native App Compatibility
=============================================

Tests cover:
1. Node registry (register/unregister/lookup/invoke)
2. Node protocol types (invoke request, result, events)
3. Command policy (platform detection, allowlists, enforcement)
4. Device identity (Ed25519 keypair, signing, verification)
5. Device pairing (request, approve, reject, tokens)
6. Gateway protocol version (PROTOCOL_VERSION = 3)
"""

from __future__ import annotations

import asyncio
import json
import time
import tempfile
import pytest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


# ============================
# 1. Node Registry
# ============================

class TestNodeRegistry:
    """Test node device registry."""

    def test_register_node(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        session = reg.register(
            node_id="device-abc",
            conn_id="conn-1",
            display_name="My iPhone",
            platform="ios",
            commands=["camera.snap", "location.get"],
        )
        assert session.node_id == "device-abc"
        assert session.platform == "ios"
        assert len(session.commands) == 2

    def test_unregister_node(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        reg.register(node_id="d1", conn_id="c1")
        result = reg.unregister("c1")
        assert result == "d1"
        assert reg.get("d1") is None

    def test_unregister_unknown(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        assert reg.unregister("unknown") is None

    def test_get_node(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        reg.register(node_id="d1", conn_id="c1", platform="android")
        assert reg.get("d1").platform == "android"
        assert reg.get("nonexistent") is None

    def test_get_by_conn(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        reg.register(node_id="d1", conn_id="c1")
        assert reg.get_by_conn("c1").node_id == "d1"
        assert reg.get_by_conn("unknown") is None

    def test_list_connected(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        reg.register(node_id="d1", conn_id="c1")
        reg.register(node_id="d2", conn_id="c2")
        assert len(reg.list_connected()) == 2

    def test_is_connected(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        reg.register(node_id="d1", conn_id="c1")
        assert reg.is_connected("d1") is True
        assert reg.is_connected("d2") is False

    def test_node_session_to_dict(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        session = reg.register(
            node_id="d1",
            conn_id="c1",
            display_name="Test Phone",
            platform="ios",
            caps=["canvas"],
        )
        d = session.to_dict()
        assert d["nodeId"] == "d1"
        assert d["displayName"] == "Test Phone"
        assert d["connected"] is True

    def test_status(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        reg.register(node_id="d1", conn_id="c1")
        status = reg.status()
        assert status["connectedNodes"] == 1
        assert status["pendingInvokes"] == 0

    @pytest.mark.asyncio
    async def test_invoke_not_connected(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        result = await reg.invoke(node_id="unknown", command="test")
        assert result["ok"] is False
        assert "NOT_CONNECTED" in result["error"]["code"]

    def test_handle_invoke_result_orphaned(self):
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        assert reg.handle_invoke_result(
            request_id="unknown", node_id="d1", ok=True
        ) is False

    def test_unregister_rejects_pending(self):
        """Pending invokes are rejected when node disconnects."""
        from openclaw.nodes.registry import NodeRegistry
        reg = NodeRegistry()
        reg.register(node_id="d1", conn_id="c1", send_fn=AsyncMock())

        # Create a pending invoke manually
        loop = asyncio.new_event_loop()
        future = loop.create_future()
        from openclaw.nodes.registry import PendingInvoke
        reg._pending_invokes["req-1"] = PendingInvoke(
            request_id="req-1",
            node_id="d1",
            command="test",
            future=future,
        )

        reg.unregister("c1")
        assert len(reg._pending_invokes) == 0
        assert future.done()
        loop.close()


# ============================
# 2. Node Protocol Types
# ============================

class TestNodeProtocol:
    """Test node protocol data types."""

    def test_invoke_request(self):
        from openclaw.nodes.protocol import NodeInvokeRequest
        req = NodeInvokeRequest(
            id="r1",
            node_id="d1",
            command="camera.snap",
            params={"resolution": "high"},
        )
        payload = req.to_event_payload()
        assert payload["command"] == "camera.snap"
        assert payload["nodeId"] == "d1"
        assert "resolution" in payload["paramsJSON"]

    def test_invoke_result(self):
        from openclaw.nodes.protocol import NodeInvokeResult
        result = NodeInvokeResult(
            id="r1",
            node_id="d1",
            ok=True,
            payload={"image": "base64data"},
        )
        d = result.to_dict()
        assert d["ok"] is True
        assert "image" in d["payload"]

    def test_invoke_result_error(self):
        from openclaw.nodes.protocol import NodeInvokeResult
        result = NodeInvokeResult(
            id="r1",
            node_id="d1",
            ok=False,
            error={"code": "DENIED", "message": "Permission denied"},
        )
        d = result.to_dict()
        assert d["ok"] is False
        assert d["error"]["code"] == "DENIED"

    def test_node_event_types(self):
        from openclaw.nodes.protocol import NodeEventParams
        assert NodeEventParams.VOICE_TRANSCRIPT == "voice.transcript"
        assert NodeEventParams.CHAT_SUBSCRIBE == "chat.subscribe"

    def test_node_list_entry(self):
        from openclaw.nodes.protocol import NodeListEntry
        entry = NodeListEntry(
            node_id="d1",
            display_name="My Mac",
            platform="darwin",
            connected=True,
            paired=True,
        )
        d = entry.to_dict()
        assert d["connected"] is True
        assert d["paired"] is True


# ============================
# 3. Command Policy
# ============================

class TestCommandPolicy:
    """Test platform-specific command allowlists."""

    def test_detect_ios(self):
        from openclaw.nodes.command_policy import detect_platform
        assert detect_platform("iOS 17.0") == "ios"
        assert detect_platform("iPadOS 17.0") == "ios"

    def test_detect_android(self):
        from openclaw.nodes.command_policy import detect_platform
        assert detect_platform("Android 14") == "android"

    def test_detect_macos(self):
        from openclaw.nodes.command_policy import detect_platform
        assert detect_platform("darwin") == "darwin"
        assert detect_platform("macOS 14") == "darwin"

    def test_detect_linux(self):
        from openclaw.nodes.command_policy import detect_platform
        assert detect_platform("linux") == "linux"

    def test_detect_windows(self):
        from openclaw.nodes.command_policy import detect_platform
        assert detect_platform("Windows 11") == "windows"

    def test_detect_unknown(self):
        from openclaw.nodes.command_policy import detect_platform
        assert detect_platform("something_else") == "unknown"

    def test_detect_by_device_family(self):
        from openclaw.nodes.command_policy import detect_platform
        assert detect_platform("", device_family="iPhone15,2") == "ios"
        assert detect_platform("", device_family="MacBookPro") == "darwin"

    def test_ios_commands(self):
        from openclaw.nodes.command_policy import get_platform_defaults
        cmds = get_platform_defaults("ios")
        assert "camera.list" in cmds
        assert "location.get" in cmds
        assert "system.notify" in cmds
        assert "system.run" not in cmds  # macOS only

    def test_macos_commands(self):
        from openclaw.nodes.command_policy import get_platform_defaults
        cmds = get_platform_defaults("darwin")
        assert "system.run" in cmds
        assert "browser.proxy" in cmds

    def test_resolve_allowlist(self):
        from openclaw.nodes.command_policy import resolve_command_allowlist
        allowed = resolve_command_allowlist(platform="ios")
        assert "camera.list" in allowed
        assert "system.run" not in allowed

    def test_resolve_with_config(self):
        from openclaw.nodes.command_policy import resolve_command_allowlist
        allowed = resolve_command_allowlist(
            platform="ios",
            config_allow=["custom.command"],
            config_deny=["camera.list"],
        )
        assert "custom.command" in allowed
        assert "camera.list" not in allowed

    def test_is_command_allowed(self):
        from openclaw.nodes.command_policy import is_command_allowed
        allowlist = {"camera.snap", "location.get"}
        node_cmds = ["camera.snap", "location.get", "device.info"]

        assert is_command_allowed(
            command="camera.snap", allowlist=allowlist, node_commands=node_cmds
        ) is True

    def test_command_not_in_allowlist(self):
        from openclaw.nodes.command_policy import is_command_allowed
        assert is_command_allowed(
            command="system.run",
            allowlist={"camera.snap"},
            node_commands=["system.run"],
        ) is False

    def test_command_not_declared_by_node(self):
        from openclaw.nodes.command_policy import is_command_allowed
        assert is_command_allowed(
            command="camera.snap",
            allowlist={"camera.snap"},
            node_commands=[],  # Node declared no commands
        ) is False

    def test_is_mobile_platform(self):
        from openclaw.nodes.command_policy import is_mobile_platform
        assert is_mobile_platform("iOS 17") is True
        assert is_mobile_platform("android") is True
        assert is_mobile_platform("darwin") is False
        assert is_mobile_platform("linux") is False

    def test_dangerous_commands(self):
        from openclaw.nodes.command_policy import DANGEROUS_COMMANDS
        assert "camera.snap" in DANGEROUS_COMMANDS
        assert "sms.send" in DANGEROUS_COMMANDS


# ============================
# 4. Device Identity
# ============================

class TestDeviceIdentity:
    """Test Ed25519 device identity."""

    def test_generate_identity(self):
        from openclaw.nodes.identity import generate_device_identity
        identity = generate_device_identity()
        assert len(identity.device_id) == 64  # SHA-256 hex
        assert "BEGIN PUBLIC KEY" in identity.public_key_pem
        assert "BEGIN PRIVATE KEY" in identity.private_key_pem

    def test_derive_device_id(self):
        from openclaw.nodes.identity import (
            generate_device_identity,
            derive_device_id_from_public_key,
            public_key_raw_b64url,
        )
        identity = generate_device_identity()
        b64url = public_key_raw_b64url(identity.public_key_pem)
        derived = derive_device_id_from_public_key(b64url)
        assert derived == identity.device_id

    def test_sign_and_verify(self):
        from openclaw.nodes.identity import (
            generate_device_identity,
            sign_device_payload,
            verify_device_signature,
        )
        identity = generate_device_identity()
        payload = "test|payload|data"
        signature = sign_device_payload(identity.private_key_pem, payload)
        assert verify_device_signature(identity.public_key_pem, payload, signature)

    def test_verify_with_raw_key(self):
        from openclaw.nodes.identity import (
            generate_device_identity,
            sign_device_payload,
            verify_device_signature,
            public_key_raw_b64url,
        )
        identity = generate_device_identity()
        b64url = public_key_raw_b64url(identity.public_key_pem)
        payload = "test|payload"
        signature = sign_device_payload(identity.private_key_pem, payload)
        assert verify_device_signature(b64url, payload, signature)

    def test_verify_wrong_payload_fails(self):
        from openclaw.nodes.identity import (
            generate_device_identity,
            sign_device_payload,
            verify_device_signature,
        )
        identity = generate_device_identity()
        signature = sign_device_payload(identity.private_key_pem, "original")
        assert verify_device_signature(identity.public_key_pem, "tampered", signature) is False

    def test_build_auth_payload_v1(self):
        from openclaw.nodes.identity import build_device_auth_payload
        payload = build_device_auth_payload(
            device_id="abc",
            client_id="openclaw-ios",
            client_mode="ui",
            role="operator",
            scopes=["admin"],
            signed_at_ms=1000,
            token="tok",
        )
        assert payload.startswith("v1|")
        assert "abc" in payload
        assert "openclaw-ios" in payload

    def test_build_auth_payload_v2(self):
        from openclaw.nodes.identity import build_device_auth_payload
        payload = build_device_auth_payload(
            device_id="abc",
            client_id="openclaw-ios",
            client_mode="ui",
            role="operator",
            scopes=["admin"],
            signed_at_ms=1000,
            token="tok",
            nonce="nonce-123",
        )
        assert payload.startswith("v2|")
        assert "nonce-123" in payload

    def test_validate_device_auth_success(self):
        from openclaw.nodes.identity import (
            generate_device_identity,
            public_key_raw_b64url,
            sign_device_payload,
            build_device_auth_payload,
            validate_device_auth,
        )
        identity = generate_device_identity()
        b64url = public_key_raw_b64url(identity.public_key_pem)
        now_ms = int(time.time() * 1000)
        nonce = "test-nonce"

        payload = build_device_auth_payload(
            device_id=identity.device_id,
            client_id="test",
            client_mode="ui",
            role="operator",
            scopes=[],
            signed_at_ms=now_ms,
            nonce=nonce,
        )
        signature = sign_device_payload(identity.private_key_pem, payload)

        ok, err = validate_device_auth(
            device_id=identity.device_id,
            public_key_b64url=b64url,
            signature=signature,
            signed_at_ms=now_ms,
            nonce=nonce,
            connect_nonce=nonce,
            is_local=False,
            client_id="test",
            client_mode="ui",
            role="operator",
        )
        assert ok is True
        assert err == ""

    def test_validate_device_id_mismatch(self):
        from openclaw.nodes.identity import (
            generate_device_identity,
            public_key_raw_b64url,
            validate_device_auth,
        )
        identity = generate_device_identity()
        b64url = public_key_raw_b64url(identity.public_key_pem)

        ok, err = validate_device_auth(
            device_id="wrong-id",
            public_key_b64url=b64url,
            signature="dummy",
            signed_at_ms=int(time.time() * 1000),
        )
        assert ok is False
        assert "does not match" in err

    def test_validate_expired_signature(self):
        from openclaw.nodes.identity import (
            generate_device_identity,
            public_key_raw_b64url,
            validate_device_auth,
        )
        identity = generate_device_identity()
        b64url = public_key_raw_b64url(identity.public_key_pem)

        ok, err = validate_device_auth(
            device_id=identity.device_id,
            public_key_b64url=b64url,
            signature="dummy",
            signed_at_ms=1000,  # Very old
            is_local=True,
        )
        assert ok is False
        assert "expired" in err or "skew" in err

    def test_load_or_create_identity(self):
        from openclaw.nodes.identity import load_or_create_identity
        with tempfile.TemporaryDirectory() as tmp:
            id1 = load_or_create_identity(tmp)
            id2 = load_or_create_identity(tmp)  # Should load same
            assert id1.device_id == id2.device_id


# ============================
# 5. Device Pairing
# ============================

class TestDevicePairing:
    """Test device pairing flow."""

    def test_request_pairing(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            pairing = DevicePairing(tmp)
            req, created = pairing.request_pairing(
                device_id="d1",
                public_key="pk1",
                display_name="My Phone",
                platform="ios",
            )
            assert created is True
            assert req.request_id

    def test_request_pairing_duplicate(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            pairing = DevicePairing(tmp)
            _, created1 = pairing.request_pairing(device_id="d1", public_key="pk1")
            _, created2 = pairing.request_pairing(device_id="d1", public_key="pk1")
            assert created1 is True
            assert created2 is False  # Already pending

    def test_approve_pairing(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            pairing = DevicePairing(tmp)
            req, _ = pairing.request_pairing(device_id="d1", public_key="pk1")
            device = pairing.approve(req.request_id)
            assert device is not None
            assert device.device_id == "d1"
            assert "operator" in device.tokens  # Token issued

    def test_reject_pairing(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            pairing = DevicePairing(tmp)
            req, _ = pairing.request_pairing(device_id="d1", public_key="pk1")
            assert pairing.reject(req.request_id) is True
            assert len(pairing.list_pending()) == 0

    def test_is_paired(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            pairing = DevicePairing(tmp)
            req, _ = pairing.request_pairing(device_id="d1", public_key="pk1")
            pairing.approve(req.request_id)
            assert pairing.is_paired("d1") is True
            assert pairing.is_paired("d1", "pk1") is True
            assert pairing.is_paired("d1", "wrong_key") is False
            assert pairing.is_paired("unknown") is False

    def test_ensure_token(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            pairing = DevicePairing(tmp)
            req, _ = pairing.request_pairing(device_id="d1", public_key="pk1")
            pairing.approve(req.request_id)
            token = pairing.ensure_token("d1", "operator")
            assert token is not None
            assert len(token.token) == 32

    def test_verify_token(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            pairing = DevicePairing(tmp)
            req, _ = pairing.request_pairing(device_id="d1", public_key="pk1")
            pairing.approve(req.request_id)
            token = pairing.ensure_token("d1", "operator")
            assert pairing.verify_token("d1", token.token, "operator") is True
            assert pairing.verify_token("d1", "wrong", "operator") is False

    def test_rotate_token(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            pairing = DevicePairing(tmp)
            req, _ = pairing.request_pairing(device_id="d1", public_key="pk1")
            pairing.approve(req.request_id)
            old_token = pairing.ensure_token("d1", "operator")
            new_token = pairing.rotate_token("d1", "operator")
            assert new_token.token != old_token.token
            assert new_token.rotated_at > 0

    def test_revoke_token(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            pairing = DevicePairing(tmp)
            req, _ = pairing.request_pairing(device_id="d1", public_key="pk1")
            pairing.approve(req.request_id)
            token = pairing.ensure_token("d1", "operator")
            assert pairing.revoke_token("d1", "operator") is True
            assert pairing.verify_token("d1", token.token, "operator") is False

    def test_list_pending_and_paired(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            pairing = DevicePairing(tmp)
            r1, _ = pairing.request_pairing(device_id="d1", public_key="pk1")
            pairing.request_pairing(device_id="d2", public_key="pk2")
            pairing.approve(r1.request_id)
            assert len(pairing.list_pending()) == 1  # d2 still pending
            assert len(pairing.list_paired()) == 1   # d1 paired

    def test_persistence(self):
        from openclaw.nodes.pairing import DevicePairing
        with tempfile.TemporaryDirectory() as tmp:
            # Create and approve
            p1 = DevicePairing(tmp)
            req, _ = p1.request_pairing(device_id="d1", public_key="pk1")
            p1.approve(req.request_id)
            assert p1.is_paired("d1")

            # Reload from disk
            p2 = DevicePairing(tmp)
            assert p2.is_paired("d1")


# ============================
# 6. Protocol Version
# ============================

class TestProtocolVersion:
    """Test gateway protocol compatibility."""

    def test_protocol_version_is_3(self):
        from openclaw.gateway.protocol import PROTOCOL_VERSION
        assert PROTOCOL_VERSION == 3

    def test_error_codes_exist(self):
        from openclaw.gateway.protocol import ErrorCode
        assert hasattr(ErrorCode, "NOT_PAIRED")
        assert hasattr(ErrorCode, "NOT_LINKED")

    def test_node_methods_in_list(self):
        from openclaw.gateway.protocol import GATEWAY_METHODS
        for method in [
            "node.list", "node.describe", "node.invoke",
            "node.invoke.result", "node.event",
            "device.pair.list", "device.pair.approve", "device.pair.reject",
            "device.token.rotate", "device.token.revoke",
        ]:
            assert method in GATEWAY_METHODS, f"{method} missing"

    def test_node_events_in_list(self):
        from openclaw.gateway.protocol import GATEWAY_EVENTS
        for event in [
            "node.invoke.request", "node.pair.requested",
            "device.pair.requested", "device.pair.resolved",
        ]:
            assert event in GATEWAY_EVENTS, f"{event} missing"
