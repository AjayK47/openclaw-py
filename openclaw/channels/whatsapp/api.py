"""
WhatsApp Baileys Bridge Client
================================

HTTP client for the OpenClaw WhatsApp Bridge sidecar (Baileys-based).

The bridge runs as a Node.js process and exposes:
    POST /api/send       — Send text/media/poll/reaction
    POST /api/typing     — Send composing presence
    POST /api/read       — Send read receipt
    GET  /api/events     — SSE stream of inbound messages
    GET  /api/status     — Connection status
    GET  /api/qr         — Get QR code for linking
    POST /api/logout     — Logout
    POST /api/reconnect  — Force reconnect

Reference:
    sidecar/whatsapp-bridge/index.js
    reference-repo/src/web/ (Baileys integration)
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Callable, Awaitable

import httpx

from openclaw.infra import get_logger

log = get_logger("channels.whatsapp.api")


class WhatsAppBridgeClient:
    """HTTP client for the WhatsApp Baileys Bridge sidecar.

    Args:
        base_url: Bridge server URL (default: http://localhost:3001).
        timeout: Default request timeout in seconds.
    """

    def __init__(
        self,
        base_url: str = "http://localhost:3001",
        *,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
            )
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    # ── Status ──────────────────────────────────────────────────────

    async def get_status(self) -> dict[str, Any]:
        """Get bridge connection status."""
        client = await self._get_client()
        resp = await client.get("/api/status")
        resp.raise_for_status()
        return resp.json()

    async def is_connected(self) -> bool:
        """Check if WhatsApp is connected."""
        try:
            status = await self.get_status()
            return status.get("status") == "connected"
        except Exception:
            return False

    async def get_qr(self) -> str | None:
        """Get the current QR code string for linking."""
        client = await self._get_client()
        resp = await client.get("/api/qr")
        resp.raise_for_status()
        data = resp.json()
        return data.get("qr")

    # ── Send ────────────────────────────────────────────────────────

    async def send_text(
        self,
        to: str,
        text: str,
    ) -> dict[str, Any]:
        """Send a plain text message."""
        client = await self._get_client()
        resp = await client.post("/api/send", json={"to": to, "text": text})
        resp.raise_for_status()
        return resp.json()

    async def send_media(
        self,
        to: str,
        media_data: bytes,
        media_type: str,
        *,
        caption: str = "",
        file_name: str = "",
        ptt: bool = False,
        gif_playback: bool = False,
    ) -> dict[str, Any]:
        """Send a media message (image, video, audio, document)."""
        import base64
        client = await self._get_client()
        payload: dict[str, Any] = {
            "to": to,
            "text": caption or None,
            "media": {
                "data": base64.b64encode(media_data).decode(),
                "type": media_type,
                "fileName": file_name,
                "ptt": ptt,
                "gifPlayback": gif_playback,
            },
        }
        resp = await client.post("/api/send", json=payload)
        resp.raise_for_status()
        return resp.json()

    async def send_media_from_url(
        self,
        to: str,
        url: str,
        *,
        caption: str = "",
    ) -> dict[str, Any]:
        """Download media from URL and send it."""
        async with httpx.AsyncClient(timeout=60.0) as dl:
            resp = await dl.get(url)
            resp.raise_for_status()
            content_type = resp.headers.get("content-type", "application/octet-stream")
            return await self.send_media(
                to, resp.content, content_type, caption=caption,
            )

    async def send_poll(
        self,
        to: str,
        question: str,
        options: list[str],
        *,
        max_selections: int = 1,
    ) -> dict[str, Any]:
        """Send a poll message."""
        client = await self._get_client()
        payload = {
            "to": to,
            "poll": {
                "question": question,
                "options": options,
                "maxSelections": max_selections,
            },
        }
        resp = await client.post("/api/send", json=payload)
        resp.raise_for_status()
        return resp.json()

    async def send_reaction(
        self,
        to: str,
        message_id: str,
        emoji: str,
        *,
        from_me: bool = False,
        participant: str = "",
    ) -> dict[str, Any]:
        """Send a reaction to a message."""
        client = await self._get_client()
        payload = {
            "to": to,
            "reaction": {
                "emoji": emoji,
                "messageId": message_id,
                "fromMe": from_me,
                "participant": participant or None,
            },
        }
        resp = await client.post("/api/send", json=payload)
        resp.raise_for_status()
        return resp.json()

    async def remove_reaction(
        self,
        to: str,
        message_id: str,
    ) -> dict[str, Any]:
        """Remove a reaction (send empty emoji)."""
        return await self.send_reaction(to, message_id, emoji="")

    # ── Presence ────────────────────────────────────────────────────

    async def send_typing(self, to: str, *, stop: bool = False) -> bool:
        """Send composing presence."""
        client = await self._get_client()
        try:
            resp = await client.post("/api/typing", json={"to": to, "stop": stop})
            resp.raise_for_status()
            return True
        except Exception:
            return False

    async def send_read_receipt(
        self, jid: str, message_id: str, *, participant: str = "",
    ) -> bool:
        """Send a read receipt."""
        client = await self._get_client()
        try:
            resp = await client.post("/api/read", json={
                "jid": jid,
                "id": message_id,
                "participant": participant or None,
            })
            resp.raise_for_status()
            return True
        except Exception:
            return False

    # ── Lifecycle ───────────────────────────────────────────────────

    async def logout(self) -> bool:
        client = await self._get_client()
        try:
            resp = await client.post("/api/logout")
            return resp.status_code == 200
        except Exception:
            return False

    async def reconnect(self) -> bool:
        client = await self._get_client()
        try:
            resp = await client.post("/api/reconnect")
            return resp.status_code == 200
        except Exception:
            return False

    async def get_group_metadata(self, jid: str) -> dict[str, Any]:
        """Fetch group metadata."""
        client = await self._get_client()
        resp = await client.get(f"/api/groups/{jid}")
        resp.raise_for_status()
        return resp.json()


# ── SSE Event Streaming ──────────────────────────────────────────────────

class BridgeSseEvent:
    """A parsed SSE event from the bridge."""

    def __init__(self, event: str = "message", data: str = "") -> None:
        self.event = event
        self.data = data

    def json(self) -> dict[str, Any]:
        if not self.data:
            return {}
        return json.loads(self.data)


async def stream_bridge_events(
    base_url: str,
    *,
    on_event: Callable[[BridgeSseEvent], Awaitable[None]] | None = None,
    abort_event: asyncio.Event | None = None,
) -> AsyncIterator[BridgeSseEvent]:
    """Stream SSE events from the WhatsApp bridge."""
    url = f"{base_url.rstrip('/')}/api/events"

    async with httpx.AsyncClient(timeout=None) as client:
        async with client.stream("GET", url, headers={"Accept": "text/event-stream"}) as response:
            response.raise_for_status()

            current_event = ""
            current_data: list[str] = []

            async for line in response.aiter_lines():
                if abort_event and abort_event.is_set():
                    return

                if not line:
                    if current_data:
                        evt = BridgeSseEvent(
                            event=current_event or "message",
                            data="\n".join(current_data),
                        )
                        if on_event:
                            await on_event(evt)
                        yield evt
                    current_event = ""
                    current_data = []
                    continue

                if line.startswith(":"):
                    continue

                if ":" in line:
                    field, _, value = line.partition(":")
                    value = value.lstrip(" ")
                else:
                    field = line
                    value = ""

                if field == "event":
                    current_event = value
                elif field == "data":
                    current_data.append(value)


async def run_bridge_sse_loop(
    base_url: str,
    *,
    on_event: Callable[[BridgeSseEvent], Awaitable[None]],
    abort_event: asyncio.Event | None = None,
) -> None:
    """Run SSE loop with reconnection."""
    import random

    delay_ms = 1000
    while not (abort_event and abort_event.is_set()):
        try:
            async for event in stream_bridge_events(
                base_url, abort_event=abort_event,
            ):
                delay_ms = 1000
                await on_event(event)
        except asyncio.CancelledError:
            return
        except Exception as e:
            if abort_event and abort_event.is_set():
                return
            log.warning("bridge_sse_reconnecting", delay_ms=delay_ms, error=str(e))

        jitter = delay_ms * 0.2 * (2 * random.random() - 1)
        await asyncio.sleep((delay_ms + jitter) / 1000.0)
        delay_ms = min(int(delay_ms * 2), 10_000)


# ── Legacy Cloud API Client (kept for backward compatibility) ────────────

class WhatsAppCloudClient:
    """HTTP client for Meta's WhatsApp Cloud API (legacy/business use).

    For personal WhatsApp accounts, use WhatsAppBridgeClient instead.
    """

    GRAPH_API_BASE = "https://graph.facebook.com/v18.0"

    def __init__(self, api_token: str, phone_number_id: str, *, api_base: str = "") -> None:
        self.api_token = api_token
        self.phone_number_id = phone_number_id
        self.api_base = (api_base or self.GRAPH_API_BASE).rstrip("/")
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=f"{self.api_base}/{self.phone_number_id}",
                headers={
                    "Authorization": f"Bearer {self.api_token}",
                    "Content-Type": "application/json",
                },
                timeout=30.0,
            )
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def send_text(self, to: str, text: str, **kw: Any) -> dict[str, Any]:
        client = await self._get_client()
        payload = {
            "messaging_product": "whatsapp", "to": to,
            "type": "text", "text": {"body": text},
        }
        resp = await client.post("/messages", json=payload)
        resp.raise_for_status()
        return resp.json()

    async def send_image(self, to: str, image_url: str, **kw: Any) -> dict[str, Any]:
        client = await self._get_client()
        payload = {
            "messaging_product": "whatsapp", "to": to,
            "type": "image", "image": {"link": image_url, "caption": kw.get("caption", "")},
        }
        resp = await client.post("/messages", json=payload)
        resp.raise_for_status()
        return resp.json()

    async def send_reaction(self, to: str, message_id: str, emoji: str) -> dict[str, Any]:
        client = await self._get_client()
        payload = {
            "messaging_product": "whatsapp", "to": to,
            "type": "reaction", "reaction": {"message_id": message_id, "emoji": emoji},
        }
        resp = await client.post("/messages", json=payload)
        resp.raise_for_status()
        return resp.json()

    async def remove_reaction(self, to: str, message_id: str) -> dict[str, Any]:
        return await self.send_reaction(to, message_id, emoji="")

    @staticmethod
    def verify_webhook(mode: str, token: str, challenge: str, verify_token: str) -> str | None:
        if mode == "subscribe" and token == verify_token:
            return challenge
        return None
