"""TLS certificate management — Auto-generate and load certificates.

Reference: src/infra/tls/gateway.ts

Provides:
  - Self-signed certificate generation via OpenSSL subprocess
  - Cert/key loading from disk
  - SHA-256 fingerprint computation for cert pinning
  - TLS config resolution
"""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_CERT_DIR = "~/.openclaw-py/tls"
CERT_FILENAME = "gateway.crt"
KEY_FILENAME = "gateway.key"
CA_FILENAME = "ca.crt"
CERT_DAYS = 3650  # ~10 years for self-signed


@dataclass
class TlsRuntime:
    """Resolved TLS state for the gateway.

    Reference: GatewayTlsRuntime in tls/gateway.ts
    """
    enabled: bool = False
    required: bool = False
    cert_path: str = ""
    key_path: str = ""
    ca_path: str = ""
    fingerprint_sha256: str = ""
    auto_generated: bool = False


@dataclass
class TlsConfig:
    """TLS configuration."""
    enabled: bool = False
    auto_generate: bool = True
    cert_path: str = ""
    key_path: str = ""
    ca_path: str = ""


def load_tls_runtime(config: TlsConfig | None = None) -> TlsRuntime:
    """Load or generate TLS certificates.

    Reference: loadGatewayTlsRuntime() in tls/gateway.ts

    1. If config provides cert_path/key_path, load those
    2. If auto_generate is True, generate self-signed cert
    3. Compute SHA-256 fingerprint
    """
    if config is None:
        config = TlsConfig()

    if not config.enabled:
        return TlsRuntime(enabled=False)

    cert_dir = os.path.expanduser(DEFAULT_CERT_DIR)
    os.makedirs(cert_dir, exist_ok=True)

    cert_path = config.cert_path or os.path.join(cert_dir, CERT_FILENAME)
    key_path = config.key_path or os.path.join(cert_dir, KEY_FILENAME)
    ca_path = config.ca_path

    # Check if certs exist
    if os.path.isfile(cert_path) and os.path.isfile(key_path):
        fingerprint = _compute_cert_fingerprint(cert_path)
        return TlsRuntime(
            enabled=True,
            required=True,
            cert_path=cert_path,
            key_path=key_path,
            ca_path=ca_path if ca_path and os.path.isfile(ca_path) else "",
            fingerprint_sha256=fingerprint,
            auto_generated=False,
        )

    # Auto-generate self-signed certificate
    if config.auto_generate:
        generated = generate_self_signed_cert(cert_path, key_path)
        if generated:
            fingerprint = _compute_cert_fingerprint(cert_path)
            log.info("tls_self_signed_generated", extra={
                "cert_path": cert_path,
                "fingerprint": fingerprint[:16] + "...",
            })
            return TlsRuntime(
                enabled=True,
                required=True,
                cert_path=cert_path,
                key_path=key_path,
                fingerprint_sha256=fingerprint,
                auto_generated=True,
            )
        else:
            log.error("tls_auto_generate_failed")
            return TlsRuntime(enabled=False)

    log.warning("tls_certs_not_found", extra={
        "cert_path": cert_path,
        "key_path": key_path,
    })
    return TlsRuntime(enabled=False)


def generate_self_signed_cert(cert_path: str, key_path: str) -> bool:
    """Generate a self-signed certificate using OpenSSL.

    Reference: Auto-generation in tls/gateway.ts
    """
    try:
        result = subprocess.run(
            [
                "openssl", "req", "-x509",
                "-newkey", "rsa:2048",
                "-sha256",
                "-days", str(CERT_DAYS),
                "-nodes",
                "-keyout", key_path,
                "-out", cert_path,
                "-subj", "/CN=openclaw-gateway",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0:
            # Set restrictive permissions on key
            os.chmod(key_path, 0o600)
            return True
        else:
            log.error("openssl_error", extra={"stderr": result.stderr[:500]})
            return False
    except FileNotFoundError:
        log.error("openssl_not_found")
        return False
    except subprocess.TimeoutExpired:
        log.error("openssl_timeout")
        return False


def _compute_cert_fingerprint(cert_path: str) -> str:
    """Compute SHA-256 fingerprint of a certificate."""
    try:
        result = subprocess.run(
            ["openssl", "x509", "-in", cert_path, "-fingerprint", "-sha256", "-noout"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            # Output: "sha256 Fingerprint=AA:BB:CC:..."
            line = result.stdout.strip()
            if "=" in line:
                return line.split("=", 1)[1].replace(":", "").lower()
        # Fallback: hash the raw cert bytes
        with open(cert_path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except Exception:
        try:
            with open(cert_path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        except Exception:
            return ""
