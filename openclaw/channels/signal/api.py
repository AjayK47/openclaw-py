"""
Signal-CLI JSON-RPC Client + SSE Streaming
=============================================

Native JSON-RPC 2.0 client for signal-cli's daemon API, matching the
reference-repo's protocol exactly.

Transport:
    - Outbound: POST /api/v1/rpc (JSON-RPC 2.0 requests)
    - Inbound:  GET  /api/v1/events (Server-Sent Events stream)
    - Health:   GET  /api/v1/check

Reference:
    reference-repo/src/signal/client.ts
    reference-repo/src/signal/sse-reconnect.ts
    reference-repo/src/signal/send.ts
    reference-repo/src/signal/send-reactions.ts
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, AsyncIterator, Callable, Awaitable

import httpx

from openclaw.infra import get_logger

log = get_logger("channels.signal.api")


# ── JSON-RPC Client ──────────────────────────────────────────────────────

class SignalJsonRpcError(Exception):
    """Error from signal-cli JSON-RPC response."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        self.code = code
        self.rpc_message = message
        self.data = data
        super().__init__(f"Signal RPC error {code}: {message}")


class SignalCliClient:
    """JSON-RPC 2.0 client for signal-cli daemon.

    Uses POST /api/v1/rpc for all commands, matching the reference exactly.

    Args:
        base_url: Base URL of signal-cli daemon (e.g., http://localhost:8080).
        account: Signal phone number (E.164 format).
        timeout_ms: Default request timeout in milliseconds.
    """

    def __init__(
        self,
        base_url: str,
        account: str = "",
        *,
        timeout_ms: int = 10_000,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.account = account
        self.timeout_ms = timeout_ms
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout_ms / 1000.0,
            )
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def rpc_request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_ms: int | None = None,
    ) -> Any:
        """Send a JSON-RPC 2.0 request to signal-cli.

        Args:
            method: RPC method name (e.g., "send", "sendTyping").
            params: RPC parameters dict.
            timeout_ms: Override default timeout for this request.

        Returns:
            The "result" field from the JSON-RPC response.

        Raises:
            SignalJsonRpcError: If the response contains an error.
        """
        client = await self._get_client()
        request_id = str(uuid.uuid4())

        body = {
            "jsonrpc": "2.0",
            "method": method,
            "id": request_id,
        }
        if params:
            body["params"] = params

        timeout = (timeout_ms or self.timeout_ms) / 1000.0

        resp = await client.post(
            f"{self.base_url}/api/v1/rpc",
            json=body,
            timeout=timeout,
        )

        # 201 = success with no body
        if resp.status_code == 201:
            return None

        resp.raise_for_status()
        data = resp.json()

        if "error" in data and data["error"]:
            err = data["error"]
            raise SignalJsonRpcError(
                code=err.get("code", -1),
                message=err.get("message", "Unknown error"),
                data=err.get("data"),
            )

        return data.get("result")

    # ── Convenience methods ─────────────────────────────────────────

    async def send_message(
        self,
        recipient: str,
        message: str,
        *,
        group_id: str = "",
        attachments: list[str] | None = None,
        text_styles: list[str] | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """Send a text message via Signal.

        Args:
            recipient: Phone number (E.164) for DMs.
            message: Text body.
            group_id: Group ID for group sends (use instead of recipient).
            attachments: List of local file paths to attach.
            text_styles: List of style ranges ("start:length:STYLE").
            timeout_ms: Custom timeout.

        Returns:
            RPC result with timestamp.
        """
        params: dict[str, Any] = {"message": message}

        if self.account:
            params["account"] = self.account

        if group_id:
            params["groupId"] = group_id
        else:
            params["recipient"] = [recipient]

        if attachments:
            params["attachments"] = attachments

        if text_styles:
            params["text-style"] = text_styles

        result = await self.rpc_request("send", params, timeout_ms=timeout_ms)
        return result or {}

    async def send_group_message(
        self,
        group_id: str,
        message: str,
        *,
        attachments: list[str] | None = None,
        text_styles: list[str] | None = None,
    ) -> dict[str, Any]:
        """Send a message to a Signal group."""
        return await self.send_message(
            "",
            message,
            group_id=group_id,
            attachments=attachments,
            text_styles=text_styles,
        )

    async def send_typing(
        self,
        recipient: str,
        *,
        group_id: str = "",
        stop: bool = False,
    ) -> bool:
        """Send typing indicator.

        Reference: sendTypingSignal() in send.ts
        """
        params: dict[str, Any] = {}
        if self.account:
            params["account"] = self.account

        if group_id:
            params["groupId"] = group_id
        else:
            params["recipient"] = [recipient]

        if stop:
            params["stop"] = True

        try:
            await self.rpc_request("sendTyping", params)
            return True
        except Exception as e:
            log.debug("signal_send_typing_error", error=str(e))
            return False

    async def send_read_receipt(
        self,
        recipient: str,
        target_timestamp: int,
    ) -> bool:
        """Send a read receipt.

        Reference: sendReadReceiptSignal() in send.ts
        """
        params: dict[str, Any] = {
            "recipient": [recipient],
            "targetTimestamp": target_timestamp,
            "type": "read",
        }
        if self.account:
            params["account"] = self.account

        try:
            await self.rpc_request("sendReceipt", params)
            return True
        except Exception as e:
            log.debug("signal_send_receipt_error", error=str(e))
            return False

    async def send_reaction(
        self,
        recipient: str,
        emoji: str,
        target_timestamp: int,
        *,
        target_author: str = "",
        group_id: str = "",
        remove: bool = False,
    ) -> dict[str, Any]:
        """Send or remove a reaction.

        Reference: sendReactionSignal() in send-reactions.ts
        """
        params: dict[str, Any] = {
            "emoji": emoji,
            "targetTimestamp": target_timestamp,
        }
        if self.account:
            params["account"] = self.account

        if target_author:
            params["targetAuthor"] = target_author

        if group_id:
            params["groupIds"] = [group_id]
        else:
            params["recipients"] = [recipient]

        if remove:
            params["remove"] = True

        result = await self.rpc_request("sendReaction", params)
        return result or {}

    async def remove_reaction(
        self,
        recipient: str,
        emoji: str,
        target_timestamp: int,
        *,
        target_author: str = "",
        group_id: str = "",
    ) -> dict[str, Any]:
        """Remove a reaction."""
        return await self.send_reaction(
            recipient, emoji, target_timestamp,
            target_author=target_author,
            group_id=group_id,
            remove=True,
        )

    async def get_attachment(
        self,
        attachment_id: str,
        *,
        recipient: str = "",
        group_id: str = "",
    ) -> bytes:
        """Download an attachment by ID.

        Returns:
            Raw attachment bytes (decoded from base64).

        Reference: getAttachment RPC in client.ts
        """
        import base64

        params: dict[str, Any] = {"id": attachment_id}
        if self.account:
            params["account"] = self.account
        if recipient:
            params["recipient"] = recipient
        if group_id:
            params["groupId"] = group_id

        result = await self.rpc_request("getAttachment", params)
        if result and isinstance(result, dict) and "data" in result:
            return base64.b64decode(result["data"])
        return b""

    async def get_version(self) -> str:
        """Get signal-cli version."""
        result = await self.rpc_request("version")
        if isinstance(result, str):
            return result
        if isinstance(result, dict):
            return result.get("version", "")
        return ""

    async def check_health(self) -> bool:
        """Check if signal-cli daemon is ready.

        Reference: Uses GET /api/v1/check (not JSON-RPC).
        """
        try:
            client = await self._get_client()
            resp = await client.get(
                f"{self.base_url}/api/v1/check",
                timeout=5.0,
            )
            return resp.status_code == 200
        except Exception:
            return False

    async def list_groups(self) -> list[dict[str, Any]]:
        """List all Signal groups (uses v1 REST fallback)."""
        try:
            client = await self._get_client()
            resp = await client.get(
                f"{self.base_url}/v1/groups/{self.account}",
                timeout=10.0,
            )
            resp.raise_for_status()
            return resp.json()
        except Exception:
            return []

    # Legacy REST endpoint support (for signal-cli-rest-api wrapper)

    async def receive_messages(self) -> list[dict[str, Any]]:
        """Receive pending messages via REST API (polling fallback).

        Only used when SSE is not available.
        """
        try:
            client = await self._get_client()
            resp = await client.get(
                f"{self.base_url}/v1/receive/{self.account}",
                timeout=10.0,
            )
            resp.raise_for_status()
            return resp.json()
        except Exception:
            return []


# ── SSE Event Stream ─────────────────────────────────────────────────────

class SignalSseEvent:
    """A parsed Server-Sent Event from signal-cli."""

    def __init__(
        self,
        event: str = "message",
        data: str = "",
        event_id: str = "",
    ) -> None:
        self.event = event
        self.data = data
        self.event_id = event_id

    def json(self) -> dict[str, Any]:
        """Parse the data field as JSON."""
        if not self.data:
            return {}
        return json.loads(self.data)


async def stream_signal_events(
    base_url: str,
    *,
    account: str = "",
    on_event: Callable[[SignalSseEvent], Awaitable[None]] | None = None,
    abort_event: asyncio.Event | None = None,
) -> AsyncIterator[SignalSseEvent]:
    """Stream Server-Sent Events from signal-cli.

    Endpoint: GET {base_url}/api/v1/events?account={phone}

    Reference: streamSignalEvents() in client.ts

    Yields:
        SignalSseEvent objects with parsed event type and data.
    """
    url = f"{base_url.rstrip('/')}/api/v1/events"
    params: dict[str, str] = {}
    if account:
        params["account"] = account

    async with httpx.AsyncClient(timeout=None) as client:
        async with client.stream(
            "GET",
            url,
            params=params,
            headers={"Accept": "text/event-stream"},
        ) as response:
            response.raise_for_status()

            current_event = ""
            current_data: list[str] = []
            current_id = ""

            async for line in response.aiter_lines():
                if abort_event and abort_event.is_set():
                    return

                # Empty line = flush event
                if not line:
                    if current_data:
                        evt = SignalSseEvent(
                            event=current_event or "message",
                            data="\n".join(current_data),
                            event_id=current_id,
                        )
                        if on_event:
                            await on_event(evt)
                        yield evt
                    current_event = ""
                    current_data = []
                    current_id = ""
                    continue

                # Comment lines
                if line.startswith(":"):
                    continue

                # Parse field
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
                elif field == "id":
                    current_id = value


async def run_signal_sse_loop(
    base_url: str,
    *,
    account: str = "",
    on_event: Callable[[SignalSseEvent], Awaitable[None]],
    abort_event: asyncio.Event | None = None,
    initial_ms: int = 1_000,
    max_ms: int = 10_000,
    factor: float = 2.0,
    jitter: float = 0.2,
) -> None:
    """Run SSE event loop with automatic reconnection.

    Reference: runSignalSseLoop() in sse-reconnect.ts
    """
    import random

    reconnect_attempts = 0
    delay_ms = initial_ms

    while not (abort_event and abort_event.is_set()):
        try:
            async for event in stream_signal_events(
                base_url,
                account=account,
                abort_event=abort_event,
            ):
                reconnect_attempts = 0
                delay_ms = initial_ms
                await on_event(event)

        except asyncio.CancelledError:
            return
        except Exception as e:
            if abort_event and abort_event.is_set():
                return
            reconnect_attempts += 1
            log.warning(
                "signal_sse_reconnecting",
                attempt=reconnect_attempts,
                delay_ms=delay_ms,
                error=str(e),
            )

        # Exponential backoff with jitter
        jitter_amount = delay_ms * jitter * (2 * random.random() - 1)
        sleep_ms = min(delay_ms + jitter_amount, max_ms)
        await asyncio.sleep(sleep_ms / 1000.0)
        delay_ms = min(int(delay_ms * factor), max_ms)


# ── Markdown to Signal Text Styles ──────────────────────────────────────

def markdown_to_signal_text(text: str) -> tuple[str, list[str]]:
    """Convert markdown to plain text with Signal text-style ranges.

    Reference: markdownToSignalText() in format.ts

    Returns:
        (plain_text, style_ranges) where style_ranges are "start:length:STYLE".

    Supported styles: BOLD, ITALIC, STRIKETHROUGH, MONOSPACE, SPOILER
    """
    styles: list[tuple[int, int, str]] = []
    result = text

    # Process code blocks first: ```...``` → plain text + MONOSPACE
    code_blocks: list[tuple[str, str]] = []
    counter = [0]

    def _save_code_block(m: "re.Match[str]") -> str:
        placeholder = f"\x00CODEBLOCK{counter[0]}\x00"
        code_blocks.append((placeholder, m.group(1) or m.group(2)))
        counter[0] += 1
        return placeholder

    import re
    result = re.sub(r"```\w*\n(.*?)```|```(.*?)```", _save_code_block, result, flags=re.DOTALL)

    # Process inline code: `...` → MONOSPACE
    inline_codes: list[tuple[str, str]] = []

    def _save_inline(m: "re.Match[str]") -> str:
        placeholder = f"\x00INLINE{len(inline_codes)}\x00"
        inline_codes.append((placeholder, m.group(1)))
        return placeholder

    result = re.sub(r"`([^`\n]+)`", _save_inline, result)

    # Process bold: **text** → BOLD
    def _track_style(pattern: str, style: str) -> str:
        nonlocal result
        output = []
        last_end = 0
        for m in re.finditer(pattern, result):
            output.append(result[last_end:m.start()])
            inner = m.group(1)
            start = len("".join(output))
            output.append(inner)
            styles.append((start, len(inner), style))
            last_end = m.end()
        output.append(result[last_end:])
        return "".join(output)

    result = _track_style(r"\*\*(.+?)\*\*", "BOLD")
    result = _track_style(r"(?<!\*)\*([^*\n]+)\*(?!\*)", "ITALIC")
    result = _track_style(r"_([^_\n]+)_", "ITALIC")
    result = _track_style(r"~~(.+?)~~", "STRIKETHROUGH")
    result = _track_style(r"\|\|(.+?)\|\|", "SPOILER")

    # Restore inline code
    for placeholder, code in inline_codes:
        pos = result.find(placeholder)
        if pos >= 0:
            result = result.replace(placeholder, code, 1)
            styles.append((pos, len(code), "MONOSPACE"))

    # Restore code blocks
    for placeholder, code in code_blocks:
        pos = result.find(placeholder)
        if pos >= 0:
            clean_code = code.strip()
            result = result.replace(placeholder, clean_code, 1)
            styles.append((pos, len(clean_code), "MONOSPACE"))

    # Convert links: [label](url) → "label (url)"
    def _convert_link(m: "re.Match[str]") -> str:
        label = m.group(1)
        url = m.group(2)
        if label.lower().rstrip("/") == url.lower().rstrip("/"):
            return label
        return f"{label} ({url})"

    result = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _convert_link, result)

    # Format style ranges as strings
    style_strings = [f"{s}:{l}:{t}" for s, l, t in styles if l > 0]

    return result, style_strings
