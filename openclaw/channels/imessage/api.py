"""
iMessage API Clients: imsg CLI + BlueBubbles REST
====================================================

Two distinct clients matching the reference-repo's two approaches:

1. ImsgRpcClient — JSON-RPC 2.0 over stdio to the `imsg` CLI binary
2. BlueBubblesClient — HTTP REST to BlueBubbles macOS companion app

Reference:
    reference-repo/src/imessage/client.ts
    reference-repo/extensions/bluebubbles/src/send.ts
    reference-repo/extensions/bluebubbles/src/chat.ts
    reference-repo/extensions/bluebubbles/src/reactions.ts
    reference-repo/extensions/bluebubbles/src/attachments.ts
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import httpx

from openclaw.infra import get_logger

log = get_logger("channels.imessage.api")


# =============================================================================
# imsg CLI JSON-RPC Client
# =============================================================================

class ImsgRpcClient:
    """JSON-RPC 2.0 client for the `imsg` CLI binary (macOS only).

    Spawns `imsg rpc` as a child process and communicates via
    line-delimited JSON on stdin/stdout.

    Reference: reference-repo/src/imessage/client.ts
    """

    def __init__(
        self,
        cli_path: str = "imsg",
        *,
        db_path: str = "",
        timeout_ms: int = 10_000,
    ) -> None:
        self.cli_path = cli_path
        self.db_path = db_path
        self.timeout_ms = timeout_ms
        self._process: asyncio.subprocess.Process | None = None
        self._next_id = 1
        self._pending: dict[str, asyncio.Future[Any]] = {}
        self._reader_task: asyncio.Task | None = None
        self._on_notification: Any = None  # Callable for push notifications

    async def start(self) -> None:
        """Spawn the imsg rpc process."""
        args = [self.cli_path, "rpc"]
        if self.db_path:
            args.extend(["--db", self.db_path])

        self._process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        # Start reading stdout
        self._reader_task = asyncio.create_task(self._read_loop())
        log.info("imsg_rpc_started", cli_path=self.cli_path)

    async def stop(self) -> None:
        """Stop the imsg process."""
        if self._reader_task:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass

        if self._process:
            try:
                self._process.terminate()
                await asyncio.wait_for(self._process.wait(), timeout=5.0)
            except (asyncio.TimeoutError, ProcessLookupError):
                try:
                    self._process.kill()
                except ProcessLookupError:
                    pass
            self._process = None

        # Cancel pending requests
        for fut in self._pending.values():
            if not fut.done():
                fut.cancel()
        self._pending.clear()

        log.info("imsg_rpc_stopped")

    async def _read_loop(self) -> None:
        """Read JSON-RPC responses and notifications from stdout."""
        if not self._process or not self._process.stdout:
            return

        try:
            while True:
                line = await self._process.stdout.readline()
                if not line:
                    break

                try:
                    data = json.loads(line.decode().strip())
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue

                # Check if it's a response (has "id") or notification (has "method" but no "id")
                msg_id = data.get("id")
                if msg_id is not None and str(msg_id) in self._pending:
                    fut = self._pending.pop(str(msg_id))
                    if "error" in data and data["error"]:
                        err = data["error"]
                        fut.set_exception(
                            ImsgRpcError(
                                err.get("code", -1),
                                err.get("message", "Unknown"),
                                err.get("data"),
                            )
                        )
                    else:
                        fut.set_result(data.get("result"))
                elif data.get("method") and self._on_notification:
                    try:
                        await self._on_notification(data)
                    except Exception as e:
                        log.error("imsg_notification_error", error=str(e))

        except asyncio.CancelledError:
            return
        except Exception as e:
            log.error("imsg_read_loop_error", error=str(e))

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_ms: int | None = None,
    ) -> Any:
        """Send a JSON-RPC 2.0 request and wait for the response."""
        if not self._process or not self._process.stdin:
            raise RuntimeError("imsg RPC client not started")

        req_id = str(self._next_id)
        self._next_id += 1

        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params or {},
        }

        future: asyncio.Future[Any] = asyncio.get_event_loop().create_future()
        self._pending[req_id] = future

        line = json.dumps(payload) + "\n"
        self._process.stdin.write(line.encode())
        await self._process.stdin.drain()

        timeout = (timeout_ms or self.timeout_ms) / 1000.0
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            raise TimeoutError(f"imsg RPC timeout: {method}")

    # ── Convenience methods ─────────────────────────────────────────

    async def send_message(
        self,
        to: str,
        text: str,
        *,
        chat_id: int | None = None,
        chat_guid: str = "",
        chat_identifier: str = "",
        service: str = "auto",
        region: str = "US",
        file_path: str = "",
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Send a message.

        Reference: sendMessageIMessage() in send.ts
        """
        params: dict[str, Any] = {
            "text": text,
            "service": service,
            "region": region,
        }

        if chat_id is not None:
            params["chat_id"] = chat_id
        elif chat_guid:
            params["chat_guid"] = chat_guid
        elif chat_identifier:
            params["chat_identifier"] = chat_identifier
        else:
            params["to"] = to

        if file_path:
            params["file"] = file_path

        result = await self.request("send", params, timeout_ms=timeout_ms)
        return result or {}

    async def watch_subscribe(self, *, include_attachments: bool = True) -> int | None:
        """Subscribe to new message notifications.

        Returns:
            Subscription ID or None.
        """
        result = await self.request("watch.subscribe", {
            "attachments": include_attachments,
        })
        if result and isinstance(result, dict):
            return result.get("subscription")
        return None

    async def watch_unsubscribe(self, subscription_id: int) -> None:
        """Unsubscribe from message notifications."""
        await self.request("watch.unsubscribe", {"subscription": subscription_id})

    async def list_chats(self, limit: int = 20) -> list[dict[str, Any]]:
        """List recent chats (used for probing connectivity)."""
        result = await self.request("chats.list", {"limit": limit})
        if isinstance(result, list):
            return result
        return []

    async def probe(self) -> bool:
        """Test connectivity by listing 1 chat."""
        try:
            await self.list_chats(limit=1)
            return True
        except Exception:
            return False


class ImsgRpcError(Exception):
    """Error from imsg JSON-RPC response."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        self.code = code
        self.rpc_message = message
        self.data = data
        super().__init__(f"imsg RPC error {code}: {message}")


# =============================================================================
# BlueBubbles REST Client
# =============================================================================

class BlueBubblesClient:
    """HTTP REST client for BlueBubbles macOS companion app.

    Reference:
        reference-repo/extensions/bluebubbles/src/send.ts
        reference-repo/extensions/bluebubbles/src/chat.ts
        reference-repo/extensions/bluebubbles/src/reactions.ts
        reference-repo/extensions/bluebubbles/src/attachments.ts
    """

    # Tapback reaction type codes (iMessage → emoji mapping)
    REACTION_TYPE_MAP: dict[int, tuple[str, str]] = {
        2000: ("❤️", "added"),
        2001: ("👍", "added"),
        2002: ("👎", "added"),
        2003: ("😂", "added"),
        2004: ("‼️", "added"),
        2005: ("❓", "added"),
        3000: ("❤️", "removed"),
        3001: ("👍", "removed"),
        3002: ("👎", "removed"),
        3003: ("😂", "removed"),
        3004: ("‼️", "removed"),
        3005: ("❓", "removed"),
    }

    # Emoji → BlueBubbles reaction name mapping
    REACTION_ALIASES: dict[str, str] = {
        "❤️": "love", "♥️": "love", "❤": "love",
        "👍": "like", "👍🏻": "like", "👍🏼": "like",
        "👎": "dislike", "👎🏻": "dislike",
        "😂": "laugh", "🤣": "laugh",
        "‼️": "emphasize", "!!": "emphasize", "❗": "emphasize",
        "❓": "question", "?": "question",
    }

    # Message effects
    EFFECT_MAP: dict[str, str] = {
        "slam": "com.apple.MobileSMS.expressivesend.impact",
        "loud": "com.apple.MobileSMS.expressivesend.loud",
        "gentle": "com.apple.MobileSMS.expressivesend.gentle",
        "invisible": "com.apple.MobileSMS.expressivesend.invisibleink",
        "echo": "com.apple.messages.effect.CKEchoEffect",
        "spotlight": "com.apple.messages.effect.CKSpotlightEffect",
        "balloons": "com.apple.messages.effect.CKHappyBirthdayEffect",
        "confetti": "com.apple.messages.effect.CKConfettiEffect",
        "love": "com.apple.messages.effect.CKHeartEffect",
        "lasers": "com.apple.messages.effect.CKLasersEffect",
        "fireworks": "com.apple.messages.effect.CKFireworksEffect",
        "celebration": "com.apple.messages.effect.CKSparklesEffect",
    }

    def __init__(
        self,
        server_url: str,
        password: str,
        *,
        timeout: float = 30.0,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.password = password
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    def _url(self, path: str) -> str:
        """Build API URL with password auth."""
        base = self.server_url.rstrip("/")
        sep = "&" if "?" in path else "?"
        return f"{base}{path}{sep}password={self.password}"

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    # ── Health / Info ───────────────────────────────────────────────

    async def ping(self) -> bool:
        """Probe server health."""
        try:
            client = await self._get_client()
            resp = await client.get(self._url("/api/v1/ping"))
            return resp.status_code == 200
        except Exception:
            return False

    async def server_info(self) -> dict[str, Any]:
        """Get server info."""
        client = await self._get_client()
        resp = await client.get(self._url("/api/v1/server/info"))
        resp.raise_for_status()
        return resp.json()

    # ── Chat Operations ─────────────────────────────────────────────

    async def query_chats(
        self, *, limit: int = 50, offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Query chats to resolve GUIDs.

        Reference: resolveChatGuidForTarget() in send.ts
        """
        client = await self._get_client()
        resp = await client.post(
            self._url("/api/v1/chat/query"),
            json={"limit": limit, "offset": offset, "with": ["participants"]},
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("data", [])

    async def resolve_chat_guid(self, handle: str) -> str | None:
        """Find chat GUID for a handle (phone/email)."""
        offset = 0
        while True:
            chats = await self.query_chats(limit=100, offset=offset)
            if not chats:
                return None
            for chat in chats:
                participants = chat.get("participants", [])
                for p in participants:
                    addr = p.get("address", "") or p.get("handle", "") or ""
                    if addr.lower() == handle.lower():
                        return chat.get("guid")
            offset += len(chats)
            if len(chats) < 100:
                return None

    async def create_new_chat(
        self, address: str, message: str = "",
    ) -> dict[str, Any]:
        """Create a new DM chat."""
        client = await self._get_client()
        payload = {
            "addresses": [address],
            "message": message,
            "tempGuid": str(uuid.uuid4()),
        }
        resp = await client.post(self._url("/api/v1/chat/new"), json=payload)
        resp.raise_for_status()
        return resp.json()

    async def mark_chat_read(self, chat_guid: str) -> bool:
        """Send read receipt for a chat.

        Reference: markBlueBubblesChatRead() in chat.ts
        """
        client = await self._get_client()
        try:
            encoded = chat_guid.replace(";", "%3B")
            resp = await client.post(self._url(f"/api/v1/chat/{encoded}/read"))
            return resp.status_code == 200
        except Exception:
            return False

    # ── Sending ─────────────────────────────────────────────────────

    async def send_text(
        self,
        chat_guid: str,
        text: str,
        *,
        reply_to_guid: str = "",
        reply_to_part: int = 0,
        effect: str = "",
        use_private_api: bool = False,
    ) -> dict[str, Any]:
        """Send a text message.

        Reference: sendMessageBlueBubbles() in send.ts
        """
        client = await self._get_client()
        payload: dict[str, Any] = {
            "chatGuid": chat_guid,
            "tempGuid": str(uuid.uuid4()),
            "message": text,
        }
        if use_private_api:
            payload["method"] = "private-api"
        if reply_to_guid:
            payload["selectedMessageGuid"] = reply_to_guid
            payload["partIndex"] = reply_to_part
        if effect:
            effect_id = self.EFFECT_MAP.get(effect.lower())
            if effect_id:
                payload["effectId"] = effect_id

        resp = await client.post(self._url("/api/v1/message/text"), json=payload)
        resp.raise_for_status()
        return resp.json()

    async def send_attachment(
        self,
        chat_guid: str,
        data: bytes,
        filename: str,
        *,
        content_type: str = "application/octet-stream",
        caption: str = "",
        is_audio_message: bool = False,
        reply_to_guid: str = "",
    ) -> dict[str, Any]:
        """Send a media attachment.

        Reference: sendBlueBubblesAttachment() in attachments.ts
        """
        client = await self._get_client()

        files = {"attachment": (filename, data, content_type)}
        form_data: dict[str, Any] = {
            "chatGuid": chat_guid,
            "name": filename,
            "tempGuid": str(uuid.uuid4()),
            "method": "private-api",
        }
        if caption:
            form_data["message"] = caption
        if is_audio_message:
            form_data["isAudioMessage"] = "true"
        if reply_to_guid:
            form_data["selectedMessageGuid"] = reply_to_guid

        resp = await client.post(
            self._url("/api/v1/message/attachment"),
            data=form_data,
            files=files,
        )
        resp.raise_for_status()
        return resp.json()

    # ── Reactions ───────────────────────────────────────────────────

    async def send_reaction(
        self,
        chat_guid: str,
        message_guid: str,
        emoji: str,
        *,
        remove: bool = False,
        part_index: int = 0,
    ) -> dict[str, Any]:
        """Send or remove a tapback reaction.

        Reference: sendBlueBubblesReaction() in reactions.ts
        """
        # Map emoji to BB reaction name
        reaction_name = self.REACTION_ALIASES.get(emoji, emoji.lower())
        if remove:
            reaction_name = f"-{reaction_name}"

        client = await self._get_client()
        payload = {
            "chatGuid": chat_guid,
            "selectedMessageGuid": message_guid,
            "reaction": reaction_name,
            "partIndex": part_index,
        }
        resp = await client.post(self._url("/api/v1/message/react"), json=payload)
        resp.raise_for_status()
        return resp.json()

    # ── Typing ──────────────────────────────────────────────────────

    async def send_typing(self, chat_guid: str, *, stop: bool = False) -> bool:
        """Send typing indicator.

        Reference: sendBlueBubblesTyping() in chat.ts
        """
        client = await self._get_client()
        try:
            encoded = chat_guid.replace(";", "%3B")
            url = self._url(f"/api/v1/chat/{encoded}/typing")
            if stop:
                resp = await client.request("DELETE", url)
            else:
                resp = await client.post(url)
            return resp.status_code == 200
        except Exception:
            return False

    # ── Edit / Unsend ───────────────────────────────────────────────

    async def edit_message(
        self,
        message_guid: str,
        new_text: str,
        *,
        part_index: int = 0,
    ) -> dict[str, Any]:
        """Edit a sent message.

        Reference: editBlueBubblesMessage() in send.ts
        """
        client = await self._get_client()
        encoded = message_guid.replace(";", "%3B")
        payload = {
            "editedMessage": new_text,
            "backwardsCompatibilityMessage": new_text,
            "partIndex": part_index,
        }
        resp = await client.post(
            self._url(f"/api/v1/message/{encoded}/edit"),
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()

    async def unsend_message(
        self,
        message_guid: str,
        *,
        part_index: int = 0,
    ) -> dict[str, Any]:
        """Unsend/retract a message."""
        client = await self._get_client()
        encoded = message_guid.replace(";", "%3B")
        resp = await client.post(
            self._url(f"/api/v1/message/{encoded}/unsend"),
            json={"partIndex": part_index},
        )
        resp.raise_for_status()
        return resp.json()

    # ── Group Management ────────────────────────────────────────────

    async def rename_group(self, chat_guid: str, name: str) -> bool:
        client = await self._get_client()
        try:
            encoded = chat_guid.replace(";", "%3B")
            resp = await client.put(
                self._url(f"/api/v1/chat/{encoded}"),
                json={"displayName": name},
            )
            return resp.status_code == 200
        except Exception:
            return False

    async def add_participant(self, chat_guid: str, address: str) -> bool:
        client = await self._get_client()
        try:
            encoded = chat_guid.replace(";", "%3B")
            resp = await client.post(
                self._url(f"/api/v1/chat/{encoded}/participant"),
                json={"address": address},
            )
            return resp.status_code == 200
        except Exception:
            return False

    async def remove_participant(self, chat_guid: str, address: str) -> bool:
        client = await self._get_client()
        try:
            encoded = chat_guid.replace(";", "%3B")
            resp = await client.request(
                "DELETE",
                self._url(f"/api/v1/chat/{encoded}/participant"),
                json={"address": address},
            )
            return resp.status_code == 200
        except Exception:
            return False

    async def leave_group(self, chat_guid: str) -> bool:
        client = await self._get_client()
        try:
            encoded = chat_guid.replace(";", "%3B")
            resp = await client.post(
                self._url(f"/api/v1/chat/{encoded}/leave"),
            )
            return resp.status_code == 200
        except Exception:
            return False

    # ── Attachment Download ─────────────────────────────────────────

    async def download_attachment(self, attachment_guid: str) -> bytes:
        """Download an attachment by GUID.

        Reference: downloadBlueBubblesAttachment() in attachments.ts
        """
        client = await self._get_client()
        encoded = attachment_guid.replace(";", "%3B")
        resp = await client.get(
            self._url(f"/api/v1/attachment/{encoded}/download"),
        )
        resp.raise_for_status()
        return resp.content
