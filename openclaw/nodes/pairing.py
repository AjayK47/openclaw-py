"""
Device Pairing: Request → Approve/Reject → Token flow
========================================================

Manages the pairing lifecycle for remote devices:
  - Pending requests with 5-minute TTL
  - Paired device records with auth tokens
  - Token generation, rotation, revocation
  - JSON file persistence with atomic writes

Reference:
    reference-repo/src/infra/device-pairing.ts
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openclaw.config.paths import get_state_dir
from openclaw.infra import get_logger

log = get_logger("nodes.pairing")

# Pending pairing requests expire after 5 minutes
PENDING_TTL_MS = 5 * 60 * 1000


@dataclass
class PairingRequest:
    """A pending device pairing request.

    Reference: DevicePairingPendingRequest in device-pairing.ts
    """
    request_id: str
    device_id: str
    public_key: str
    display_name: str = ""
    platform: str = ""
    client_id: str = ""
    client_mode: str = ""
    role: str = "operator"
    scopes: list[str] = field(default_factory=list)
    remote_ip: str = ""
    silent: bool = False        # Auto-approve for local connections
    ts: float = 0               # Unix timestamp (seconds)

    def to_dict(self) -> dict[str, Any]:
        return {
            "requestId": self.request_id,
            "deviceId": self.device_id,
            "publicKey": self.public_key,
            "displayName": self.display_name,
            "platform": self.platform,
            "clientId": self.client_id,
            "role": self.role,
            "scopes": self.scopes,
            "remoteIp": self.remote_ip,
            "silent": self.silent,
            "ts": int(self.ts * 1000),
        }


@dataclass
class DeviceAuthToken:
    """An auth token issued to a paired device.

    Reference: DeviceAuthToken in device-pairing.ts
    """
    token: str                  # Opaque 32-char hex string
    role: str
    scopes: list[str] = field(default_factory=list)
    created_at: float = 0
    rotated_at: float = 0
    revoked_at: float = 0
    last_used_at: float = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "token": self.token,
            "role": self.role,
            "scopes": self.scopes,
            "createdAtMs": int(self.created_at * 1000),
            "rotatedAtMs": int(self.rotated_at * 1000) if self.rotated_at else None,
            "revokedAtMs": int(self.revoked_at * 1000) if self.revoked_at else None,
        }


@dataclass
class PairedDevice:
    """A device that has been approved for pairing.

    Reference: PairedDevice in device-pairing.ts
    """
    device_id: str
    public_key: str
    display_name: str = ""
    platform: str = ""
    client_id: str = ""
    role: str = "operator"
    scopes: list[str] = field(default_factory=list)
    remote_ip: str = ""
    tokens: dict[str, DeviceAuthToken] = field(default_factory=dict)  # role → token
    created_at: float = 0
    approved_at: float = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "deviceId": self.device_id,
            "publicKey": self.public_key,
            "displayName": self.display_name,
            "platform": self.platform,
            "role": self.role,
            "scopes": self.scopes,
            "paired": True,
            "createdAtMs": int(self.created_at * 1000),
            "approvedAtMs": int(self.approved_at * 1000),
            "hasToken": bool(self.tokens),
        }


class DevicePairing:
    """Manages device pairing requests and approved devices.

    Reference: device-pairing.ts functions
    """

    def __init__(self, state_dir: str | Path | None = None) -> None:
        base = Path(state_dir) if state_dir else get_state_dir()
        self._dir = base / "devices"
        self._pending_path = self._dir / "pending.json"
        self._paired_path = self._dir / "paired.json"
        self._pending: dict[str, PairingRequest] = {}
        self._paired: dict[str, PairedDevice] = {}
        self._load()

    # ── Pairing Requests ───────────────────────────────────────

    def request_pairing(
        self,
        *,
        device_id: str,
        public_key: str,
        display_name: str = "",
        platform: str = "",
        client_id: str = "",
        client_mode: str = "",
        role: str = "operator",
        scopes: list[str] | None = None,
        remote_ip: str = "",
        silent: bool = False,
    ) -> tuple[PairingRequest, bool]:
        """Create a pending pairing request.

        Returns (request, created) — created=False if request already exists.

        Reference: requestDevicePairing() in device-pairing.ts
        """
        # Check if already paired
        if device_id in self._paired:
            existing = self._paired[device_id]
            if existing.public_key == public_key:
                # Already paired, no new request needed
                req = PairingRequest(
                    request_id="",
                    device_id=device_id,
                    public_key=public_key,
                )
                return req, False

        # Check for existing pending request
        for req in self._pending.values():
            if req.device_id == device_id:
                return req, False

        # Prune expired
        self._prune_expired()

        request = PairingRequest(
            request_id=str(uuid.uuid4()),
            device_id=device_id,
            public_key=public_key,
            display_name=display_name,
            platform=platform,
            client_id=client_id,
            client_mode=client_mode,
            role=role,
            scopes=scopes or [],
            remote_ip=remote_ip,
            silent=silent,
            ts=time.time(),
        )

        self._pending[request.request_id] = request
        self._save_pending()

        log.info("pairing_requested", device_id=device_id, silent=silent)
        return request, True

    def approve(self, request_id: str) -> PairedDevice | None:
        """Approve a pending pairing request and issue a token.

        Reference: approveDevicePairing() in device-pairing.ts
        """
        request = self._pending.pop(request_id, None)
        if not request:
            return None

        now = time.time()
        token = DeviceAuthToken(
            token=_new_token(),
            role=request.role,
            scopes=list(request.scopes),
            created_at=now,
        )

        device = PairedDevice(
            device_id=request.device_id,
            public_key=request.public_key,
            display_name=request.display_name,
            platform=request.platform,
            client_id=request.client_id,
            role=request.role,
            scopes=list(request.scopes),
            remote_ip=request.remote_ip,
            tokens={request.role: token},
            created_at=now,
            approved_at=now,
        )

        self._paired[request.device_id] = device
        self._save_pending()
        self._save_paired()

        log.info("pairing_approved", device_id=request.device_id)
        return device

    def reject(self, request_id: str) -> bool:
        """Reject a pending pairing request."""
        request = self._pending.pop(request_id, None)
        if request:
            self._save_pending()
            log.info("pairing_rejected", device_id=request.device_id)
            return True
        return False

    def list_pending(self) -> list[PairingRequest]:
        """List all pending pairing requests."""
        self._prune_expired()
        return list(self._pending.values())

    def list_paired(self) -> list[PairedDevice]:
        """List all paired devices."""
        return list(self._paired.values())

    # ── Paired Device Management ───────────────────────────────

    def get_paired(self, device_id: str) -> PairedDevice | None:
        """Get a paired device by ID."""
        return self._paired.get(device_id)

    def is_paired(self, device_id: str, public_key: str = "") -> bool:
        """Check if a device is paired (and optionally verify its key)."""
        device = self._paired.get(device_id)
        if not device:
            return False
        if public_key and device.public_key != public_key:
            return False
        return True

    # ── Tokens ─────────────────────────────────────────────────

    def ensure_token(
        self,
        device_id: str,
        role: str,
        scopes: list[str] | None = None,
    ) -> DeviceAuthToken | None:
        """Get or create a token for a paired device.

        Reference: ensureDeviceToken() in device-pairing.ts
        """
        device = self._paired.get(device_id)
        if not device:
            return None

        existing = device.tokens.get(role)
        if existing and not existing.revoked_at:
            return existing

        # Create new token
        token = DeviceAuthToken(
            token=_new_token(),
            role=role,
            scopes=scopes or list(device.scopes),
            created_at=time.time(),
        )
        device.tokens[role] = token
        self._save_paired()
        return token

    def verify_token(
        self,
        device_id: str,
        token: str,
        role: str,
        scopes: list[str] | None = None,
    ) -> bool:
        """Verify a device token.

        Reference: verifyDeviceToken() in device-pairing.ts
        """
        device = self._paired.get(device_id)
        if not device:
            return False

        stored = device.tokens.get(role)
        if not stored:
            return False
        if stored.revoked_at:
            return False
        if stored.token != token:
            return False

        # Check scopes
        if scopes:
            stored_scopes = set(stored.scopes)
            if not all(s in stored_scopes for s in scopes):
                return False

        # Update last used
        stored.last_used_at = time.time()
        self._save_paired()
        return True

    def rotate_token(self, device_id: str, role: str) -> DeviceAuthToken | None:
        """Rotate (regenerate) a device token.

        Reference: rotateDeviceToken() in device-pairing.ts
        """
        device = self._paired.get(device_id)
        if not device:
            return None

        existing = device.tokens.get(role)
        now = time.time()
        token = DeviceAuthToken(
            token=_new_token(),
            role=role,
            scopes=existing.scopes if existing else list(device.scopes),
            created_at=existing.created_at if existing else now,
            rotated_at=now,
        )
        device.tokens[role] = token
        self._save_paired()
        return token

    def revoke_token(self, device_id: str, role: str) -> bool:
        """Revoke a device token."""
        device = self._paired.get(device_id)
        if not device:
            return False
        token = device.tokens.get(role)
        if not token:
            return False
        token.revoked_at = time.time()
        self._save_paired()
        return True

    # ── Persistence ────────────────────────────────────────────

    def _load(self) -> None:
        """Load state from disk."""
        self._load_pending()
        self._load_paired()

    def _load_pending(self) -> None:
        if not self._pending_path.exists():
            return
        try:
            data = json.loads(self._pending_path.read_text())
            for rid, rd in data.items():
                self._pending[rid] = PairingRequest(
                    request_id=rid,
                    device_id=rd.get("deviceId", ""),
                    public_key=rd.get("publicKey", ""),
                    display_name=rd.get("displayName", ""),
                    platform=rd.get("platform", ""),
                    client_id=rd.get("clientId", ""),
                    role=rd.get("role", "operator"),
                    scopes=rd.get("scopes", []),
                    remote_ip=rd.get("remoteIp", ""),
                    silent=rd.get("silent", False),
                    ts=rd.get("ts", 0) / 1000 if rd.get("ts", 0) > 1e12 else rd.get("ts", 0),
                )
        except (json.JSONDecodeError, OSError):
            pass

    def _load_paired(self) -> None:
        if not self._paired_path.exists():
            return
        try:
            data = json.loads(self._paired_path.read_text())
            for did, dd in data.items():
                tokens = {}
                for role, td in dd.get("tokens", {}).items():
                    tokens[role] = DeviceAuthToken(
                        token=td.get("token", ""),
                        role=role,
                        scopes=td.get("scopes", []),
                        created_at=td.get("createdAtMs", 0) / 1000,
                    )
                self._paired[did] = PairedDevice(
                    device_id=did,
                    public_key=dd.get("publicKey", ""),
                    display_name=dd.get("displayName", ""),
                    platform=dd.get("platform", ""),
                    role=dd.get("role", "operator"),
                    scopes=dd.get("scopes", []),
                    tokens=tokens,
                    created_at=dd.get("createdAtMs", 0) / 1000,
                    approved_at=dd.get("approvedAtMs", 0) / 1000,
                )
        except (json.JSONDecodeError, OSError):
            pass

    def _save_pending(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        data = {rid: r.to_dict() for rid, r in self._pending.items()}
        _atomic_write(self._pending_path, json.dumps(data, indent=2))

    def _save_paired(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        data = {}
        for did, device in self._paired.items():
            dd = device.to_dict()
            dd["tokens"] = {role: t.to_dict() for role, t in device.tokens.items()}
            data[did] = dd
        _atomic_write(self._paired_path, json.dumps(data, indent=2))

    def _prune_expired(self) -> None:
        """Remove expired pending requests."""
        cutoff = time.time() - (PENDING_TTL_MS / 1000)
        expired = [rid for rid, r in self._pending.items() if r.ts < cutoff]
        if expired:
            for rid in expired:
                del self._pending[rid]
            self._save_pending()


def _new_token() -> str:
    """Generate an opaque 32-char hex token.

    Reference: newToken() in device-pairing.ts
    """
    return uuid.uuid4().hex


def _atomic_write(path: Path, content: str) -> None:
    """Write to a temp file then rename for atomicity."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(content)
    os.chmod(tmp, 0o600)
    tmp.rename(path)
