"""WhatsApp Bridge Manager — Lifecycle management for the Baileys sidecar.

Handles:
  - Auto-installing npm dependencies (npm install)
  - Starting the Node.js bridge as a background subprocess
  - Stopping the bridge gracefully
  - Health-checking via GET /api/status
  - Fetching QR codes for WhatsApp linking

The bridge lives at sidecar/whatsapp-bridge/ relative to the project root.
"""

from __future__ import annotations

import asyncio
import base64
import io
import os
import shutil
from pathlib import Path
from typing import Any

import httpx
import structlog

log = structlog.get_logger(__name__)

# Default bridge port (matches sidecar/whatsapp-bridge/index.js default)
DEFAULT_BRIDGE_PORT = 3001
DEFAULT_BRIDGE_URL = f"http://localhost:{DEFAULT_BRIDGE_PORT}"

# How long to wait for the bridge to become healthy after starting
READY_TIMEOUT_S = 30
READY_POLL_INTERVAL_S = 1.0

# How long to wait for npm install
NPM_INSTALL_TIMEOUT_S = 120


def _resolve_bridge_dir() -> Path | None:
    """Find the sidecar/whatsapp-bridge directory.

    Searches (in order):
      1. <project_root>/sidecar/whatsapp-bridge/
      2. ~/.openclaw-py/sidecar/whatsapp-bridge/
    """
    # Try relative to this file's location (project root)
    this_file = Path(__file__).resolve()
    project_root = this_file.parents[3]  # openclaw/channels/whatsapp/ -> project root
    candidate = project_root / "sidecar" / "whatsapp-bridge"
    if (candidate / "package.json").exists():
        return candidate

    # Fallback: ~/.openclaw-py/sidecar/whatsapp-bridge/
    home_candidate = Path.home() / ".openclaw-py" / "sidecar" / "whatsapp-bridge"
    if (home_candidate / "package.json").exists():
        return home_candidate

    return None


class BridgeManager:
    """Manages the WhatsApp Baileys bridge sidecar lifecycle."""

    def __init__(
        self,
        bridge_url: str = DEFAULT_BRIDGE_URL,
        bridge_dir: Path | None = None,
    ) -> None:
        self._bridge_url = bridge_url.rstrip("/")
        self._bridge_dir = bridge_dir or _resolve_bridge_dir()
        self._process: asyncio.subprocess.Process | None = None
        self._started = False

    @property
    def bridge_url(self) -> str:
        return self._bridge_url

    @property
    def bridge_dir(self) -> Path | None:
        return self._bridge_dir

    # ── npm install ──────────────────────────────────────────────────

    def _needs_install(self) -> bool:
        """Check if node_modules is missing."""
        if self._bridge_dir is None:
            return False
        return not (self._bridge_dir / "node_modules").exists()

    async def ensure_deps(self) -> str:
        """Install npm dependencies if missing. Returns status message."""
        if self._bridge_dir is None:
            return "Bridge directory not found"

        npm = shutil.which("npm")
        if npm is None:
            return "npm not found on PATH — install Node.js first"

        if not self._needs_install():
            return "Dependencies already installed"

        log.info("whatsapp_bridge_npm_install", dir=str(self._bridge_dir))

        try:
            proc = await asyncio.create_subprocess_exec(
                npm, "install",
                cwd=str(self._bridge_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=NPM_INSTALL_TIMEOUT_S
            )
            if proc.returncode != 0:
                err = stderr.decode(errors="replace").strip()
                log.error("whatsapp_bridge_npm_install_failed", error=err)
                return f"npm install failed (exit {proc.returncode}): {err[:200]}"

            log.info("whatsapp_bridge_npm_install_ok")
            return "Dependencies installed successfully"

        except asyncio.TimeoutError:
            return f"npm install timed out after {NPM_INSTALL_TIMEOUT_S}s"
        except Exception as exc:
            return f"npm install error: {exc}"

    # ── Start / Stop ─────────────────────────────────────────────────

    async def start(self) -> str:
        """Start the bridge sidecar as a background process. Returns status message."""
        if self.is_running():
            return "Bridge already running"

        if self._bridge_dir is None:
            return "Bridge directory not found — cannot start"

        node = shutil.which("node")
        if node is None:
            return "node not found on PATH — install Node.js first"

        index_js = self._bridge_dir / "index.js"
        if not index_js.exists():
            return f"index.js not found at {index_js}"

        # Ensure deps first
        if self._needs_install():
            result = await self.ensure_deps()
            if "failed" in result.lower() or "error" in result.lower():
                return result

        # Extract port from bridge_url
        port = DEFAULT_BRIDGE_PORT
        try:
            from urllib.parse import urlparse
            parsed = urlparse(self._bridge_url)
            if parsed.port:
                port = parsed.port
        except Exception:
            pass

        env = {**os.environ, "PORT": str(port)}

        log.info("whatsapp_bridge_starting", dir=str(self._bridge_dir), port=port)

        try:
            self._process = await asyncio.create_subprocess_exec(
                node, str(index_js),
                cwd=str(self._bridge_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            self._started = True
            log.info("whatsapp_bridge_started", pid=self._process.pid, port=port)
            return f"Bridge started (PID {self._process.pid}, port {port})"

        except Exception as exc:
            log.error("whatsapp_bridge_start_failed", error=str(exc))
            return f"Failed to start bridge: {exc}"

    async def stop(self) -> str:
        """Stop the bridge sidecar gracefully."""
        if self._process is None:
            self._started = False
            return "Bridge not running"

        pid = self._process.pid
        try:
            self._process.terminate()
            try:
                await asyncio.wait_for(self._process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                self._process.kill()
                await self._process.wait()
        except ProcessLookupError:
            pass
        except Exception as exc:
            log.warning("whatsapp_bridge_stop_error", error=str(exc))

        self._process = None
        self._started = False
        log.info("whatsapp_bridge_stopped", pid=pid)
        return f"Bridge stopped (was PID {pid})"

    def is_running(self) -> bool:
        """Check if the bridge subprocess is alive."""
        if self._process is None:
            return False
        return self._process.returncode is None

    # ── Health / Readiness ───────────────────────────────────────────

    async def wait_for_ready(self, timeout_s: float = READY_TIMEOUT_S) -> bool:
        """Poll the bridge status endpoint until it responds. Returns True if ready."""
        elapsed = 0.0
        while elapsed < timeout_s:
            try:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    resp = await client.get(f"{self._bridge_url}/api/status")
                    if resp.status_code == 200:
                        log.info("whatsapp_bridge_ready")
                        return True
            except Exception:
                pass
            await asyncio.sleep(READY_POLL_INTERVAL_S)
            elapsed += READY_POLL_INTERVAL_S

        log.warning("whatsapp_bridge_not_ready", timeout_s=timeout_s)
        return False

    async def get_status(self) -> dict[str, Any]:
        """Get bridge status via /api/status. Returns dict or error dict."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{self._bridge_url}/api/status")
                resp.raise_for_status()
                return resp.json()
        except Exception as exc:
            return {"status": "unreachable", "error": str(exc)}

    # ── QR Code ──────────────────────────────────────────────────────

    async def get_qr_string(self) -> str | None:
        """Get the raw QR code string from the bridge."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{self._bridge_url}/api/qr")
                resp.raise_for_status()
                data = resp.json()
                return data.get("qr")
        except Exception:
            return None

    async def get_qr_data_url(self) -> str | None:
        """Get a QR code as a base64 PNG data URL for embedding in chat.

        Returns 'data:image/png;base64,...' or None if no QR is available.
        """
        qr_string = await self.get_qr_string()
        if not qr_string:
            return None

        try:
            return _render_qr_to_data_url(qr_string)
        except Exception as exc:
            log.warning("qr_render_failed", error=str(exc))
            return None


# ── QR Rendering Helper ──────────────────────────────────────────────

def _render_qr_to_data_url(data: str) -> str:
    """Render a string as a QR code PNG and return a data URL.

    Uses the 'qrcode' library with Pillow (PIL) for PNG output.
    Falls back to a text-based representation if the library is missing.
    """
    try:
        import qrcode
        from qrcode.image.pil import PilImage

        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=8,
            border=4,
        )
        qr.add_data(data)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white", image_factory=PilImage)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}"

    except ImportError:
        # Fallback: no qrcode library, return the raw string
        log.warning("qrcode_library_not_installed")
        return ""


# ── Singleton ────────────────────────────────────────────────────────

_manager: BridgeManager | None = None


def get_bridge_manager(bridge_url: str = DEFAULT_BRIDGE_URL) -> BridgeManager:
    """Get or create the global BridgeManager singleton."""
    global _manager
    if _manager is None:
        _manager = BridgeManager(bridge_url=bridge_url)
    return _manager


def set_bridge_manager(manager: BridgeManager) -> None:
    """Set the global BridgeManager (used by tests or server init)."""
    global _manager
    _manager = manager
