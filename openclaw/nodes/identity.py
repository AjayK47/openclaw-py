"""
Device Identity: Ed25519 keypair management and signature verification
========================================================================

Devices identify themselves with Ed25519 key pairs:
  - deviceId = SHA-256 hex hash of the raw 32-byte public key
  - Signatures are over a canonical pipe-delimited payload string

Reference:
    reference-repo/src/infra/device-identity.ts
    reference-repo/src/gateway/device-auth.ts
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives import serialization
from cryptography.exceptions import InvalidSignature

from openclaw.config.paths import get_state_dir
from openclaw.infra import get_logger

log = get_logger("nodes.identity")

# Signature payload timestamp skew tolerance (10 minutes)
DEVICE_SIGNATURE_SKEW_MS = 10 * 60 * 1000


@dataclass
class DeviceIdentity:
    """This device's Ed25519 identity.

    Reference: DeviceIdentity in device-identity.ts
    """
    device_id: str          # SHA-256 hex of raw public key bytes
    public_key_pem: str     # PEM-encoded SPKI public key
    private_key_pem: str    # PEM-encoded PKCS8 private key


def generate_device_identity() -> DeviceIdentity:
    """Generate a new Ed25519 keypair and derive the device ID.

    Reference: generateIdentity() in device-identity.ts
    """
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()

    pub_pem = public_key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()

    priv_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()

    raw_bytes = public_key.public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    device_id = hashlib.sha256(raw_bytes).hexdigest()

    return DeviceIdentity(
        device_id=device_id,
        public_key_pem=pub_pem,
        private_key_pem=priv_pem,
    )


def load_or_create_identity(state_dir: str | Path | None = None) -> DeviceIdentity:
    """Load existing identity or create a new one.

    Reference: loadOrCreateDeviceIdentity() in device-identity.ts
    """
    base = Path(state_dir) if state_dir else get_state_dir()
    path = base / "identity" / "device.json"

    if path.exists():
        try:
            data = json.loads(path.read_text())
            return DeviceIdentity(
                device_id=data["deviceId"],
                public_key_pem=data["publicKeyPem"],
                private_key_pem=data["privateKeyPem"],
            )
        except (json.JSONDecodeError, KeyError) as exc:
            log.warning("identity_load_failed", error=str(exc))

    identity = generate_device_identity()

    # Save with restricted permissions
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": 1,
        "deviceId": identity.device_id,
        "publicKeyPem": identity.public_key_pem,
        "privateKeyPem": identity.private_key_pem,
    }, indent=2))
    os.chmod(path, 0o600)

    log.info("identity_created", device_id=identity.device_id)
    return identity


def derive_device_id_from_public_key(public_key_b64url: str) -> str:
    """Derive a device ID from a base64url-encoded raw public key.

    Reference: deriveDeviceIdFromPublicKey() in device-identity.ts
    """
    raw_bytes = _base64url_decode(public_key_b64url)
    return hashlib.sha256(raw_bytes).hexdigest()


def public_key_raw_b64url(public_key_pem: str) -> str:
    """Get the base64url-encoded raw public key bytes from a PEM.

    Reference: publicKeyRawBase64UrlFromPem() in device-identity.ts
    """
    pub = serialization.load_pem_public_key(public_key_pem.encode())
    raw = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return _base64url_encode(raw)


def build_device_auth_payload(
    *,
    device_id: str,
    client_id: str,
    client_mode: str,
    role: str,
    scopes: list[str],
    signed_at_ms: int,
    token: str = "",
    nonce: str = "",
) -> str:
    """Build the canonical pipe-delimited signature payload.

    Reference: buildDeviceAuthPayload() in device-auth.ts

    Format: v2|deviceId|clientId|clientMode|role|scopes|signedAtMs|token|nonce
    """
    version = "v2" if nonce else "v1"
    scopes_str = ",".join(scopes)
    parts = [
        version,
        device_id,
        client_id,
        client_mode,
        role,
        scopes_str,
        str(signed_at_ms),
        token,
    ]
    if version == "v2":
        parts.append(nonce)
    return "|".join(parts)


def sign_device_payload(private_key_pem: str, payload: str) -> str:
    """Sign a payload with an Ed25519 private key.

    Reference: signDevicePayload() in device-identity.ts
    """
    private_key = serialization.load_pem_private_key(
        private_key_pem.encode(), password=None
    )
    signature = private_key.sign(payload.encode("utf-8"))
    return _base64url_encode(signature)


def verify_device_signature(
    public_key: str,
    payload: str,
    signature_b64url: str,
) -> bool:
    """Verify an Ed25519 signature over a payload.

    Reference: verifyDeviceSignature() in device-identity.ts

    Args:
        public_key: Either a PEM string or base64url-encoded raw bytes
        payload: The signed payload string
        signature_b64url: Base64url-encoded signature
    """
    try:
        if "BEGIN" in public_key:
            pub = serialization.load_pem_public_key(public_key.encode())
        else:
            raw_bytes = _base64url_decode(public_key)
            pub = Ed25519PublicKey.from_public_bytes(raw_bytes)

        sig_bytes = _base64url_decode(signature_b64url)
        pub.verify(sig_bytes, payload.encode("utf-8"))
        return True
    except (InvalidSignature, Exception):
        return False


def validate_device_auth(
    *,
    device_id: str,
    public_key_b64url: str,
    signature: str,
    signed_at_ms: int,
    nonce: str = "",
    connect_nonce: str = "",
    is_local: bool = False,
    client_id: str = "",
    client_mode: str = "",
    role: str = "operator",
    scopes: list[str] | None = None,
    token: str = "",
) -> tuple[bool, str]:
    """Validate a full device authentication attempt.

    Returns (success, error_message).

    Reference: Device auth validation in message-handler.ts
    """
    # 1. Verify device ID matches public key
    derived_id = derive_device_id_from_public_key(public_key_b64url)
    if derived_id != device_id:
        return False, "device ID does not match public key"

    # 2. Verify timestamp freshness
    now_ms = int(time.time() * 1000)
    if abs(now_ms - signed_at_ms) > DEVICE_SIGNATURE_SKEW_MS:
        return False, "device signature expired or clock skew too large"

    # 3. Verify nonce (required for remote connections)
    if not is_local:
        if not nonce:
            return False, "device nonce required for remote connections"
        if nonce != connect_nonce:
            return False, "device nonce mismatch"

    # 4. Verify signature
    payload = build_device_auth_payload(
        device_id=device_id,
        client_id=client_id,
        client_mode=client_mode,
        role=role,
        scopes=scopes or [],
        signed_at_ms=signed_at_ms,
        token=token,
        nonce=nonce,
    )

    if not verify_device_signature(public_key_b64url, payload, signature):
        return False, "invalid device signature"

    return True, ""


# ── Helpers ────────────────────────────────────────────────────

def _base64url_encode(data: bytes) -> str:
    """Encode bytes as base64url (no padding)."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _base64url_decode(s: str) -> bytes:
    """Decode a base64url string (with or without padding)."""
    padding = 4 - len(s) % 4
    if padding != 4:
        s += "=" * padding
    return base64.urlsafe_b64decode(s)
