"""Telegram webhook mode — Alternative to long-polling.

Reference: reference-repo/extensions/telegram Webhook Mode

Instead of long-polling with dp.start_polling(), this module uses
aiogram's built-in webhook support to receive updates via HTTP POST.

Advantages:
  - No persistent outbound connection needed
  - Lower latency (updates pushed immediately)
  - Better for production deployments behind reverse proxies

Requirements:
  - A publicly accessible URL (or ngrok/tunnel for dev)
  - SSL/TLS certificate (handled by reverse proxy in production)

Configuration:
  channels.telegram.webhook_url: "https://yourdomain.com/webhook/telegram"
  channels.telegram.webhook_port: 8443  (default)
  channels.telegram.webhook_secret: "optional-secret-token"
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Awaitable

log = logging.getLogger(__name__)

DEFAULT_WEBHOOK_PORT = 8443
WEBHOOK_PATH = "/webhook/telegram"


class TelegramWebhookServer:
    """Manages the Telegram webhook lifecycle.

    Creates an aiohttp web server that receives Telegram updates
    and processes them through the aiogram dispatcher.
    """

    def __init__(
        self,
        bot: Any,
        dp: Any,
        *,
        webhook_url: str = "",
        webhook_port: int = DEFAULT_WEBHOOK_PORT,
        webhook_path: str = WEBHOOK_PATH,
        webhook_secret: str = "",
    ) -> None:
        self._bot = bot
        self._dp = dp
        self._webhook_url = webhook_url
        self._webhook_port = webhook_port
        self._webhook_path = webhook_path
        self._webhook_secret = webhook_secret
        self._runner = None
        self._site = None

    async def start(self) -> None:
        """Set up the webhook and start the HTTP server.

        1. Set the webhook URL with Telegram API
        2. Start an aiohttp server to receive updates
        """
        from aiohttp import web

        if not self._webhook_url:
            raise ValueError("webhook_url is required for webhook mode")

        # Set webhook with Telegram
        full_url = self._webhook_url.rstrip("/") + self._webhook_path
        try:
            kwargs: dict[str, Any] = {"url": full_url}
            if self._webhook_secret:
                kwargs["secret_token"] = self._webhook_secret

            await self._bot.set_webhook(**kwargs)
            log.info("telegram_webhook_set", extra={"url": full_url})
        except Exception as exc:
            log.error("telegram_webhook_set_error", extra={"error": str(exc)})
            raise

        # Create aiohttp app for receiving updates
        app = web.Application()
        app.router.add_post(self._webhook_path, self._handle_update)

        runner = web.AppRunner(app)
        await runner.setup()
        self._runner = runner

        site = web.TCPSite(runner, "0.0.0.0", self._webhook_port)
        await site.start()
        self._site = site

        log.info("telegram_webhook_server_started", extra={
            "port": self._webhook_port,
            "path": self._webhook_path,
        })

    async def stop(self) -> None:
        """Remove the webhook and stop the HTTP server."""
        try:
            await self._bot.delete_webhook()
            log.info("telegram_webhook_removed")
        except Exception as exc:
            log.debug("telegram_webhook_delete_error", extra={"error": str(exc)})

        if self._runner:
            await self._runner.cleanup()
            self._runner = None
        self._site = None

    async def _handle_update(self, request: Any) -> Any:
        """Handle an incoming webhook update from Telegram."""
        from aiohttp import web

        # Validate secret token if configured
        if self._webhook_secret:
            token = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if token != self._webhook_secret:
                return web.Response(status=403, text="Forbidden")

        try:
            from aiogram.types import Update

            data = await request.json()
            update = Update.model_validate(data) if hasattr(Update, "model_validate") else Update(**data)

            # Feed the update to the dispatcher
            await self._dp.feed_update(self._bot, update)

            return web.Response(status=200)
        except Exception as exc:
            log.error("telegram_webhook_update_error", extra={"error": str(exc)})
            return web.Response(status=500, text="Error")


async def setup_telegram_webhook(
    bot: Any,
    dp: Any,
    config: Any,
) -> TelegramWebhookServer | None:
    """Set up Telegram webhook mode if configured.

    Checks config for webhook_url; if present, starts webhook mode
    instead of long-polling.

    Returns the server instance, or None if webhook is not configured.
    """
    tg_config = config
    webhook_url = getattr(tg_config, "webhook_url", "") or ""

    if not webhook_url:
        return None

    server = TelegramWebhookServer(
        bot=bot,
        dp=dp,
        webhook_url=webhook_url,
        webhook_port=getattr(tg_config, "webhook_port", DEFAULT_WEBHOOK_PORT),
        webhook_path=getattr(tg_config, "webhook_path", WEBHOOK_PATH),
        webhook_secret=getattr(tg_config, "webhook_secret", ""),
    )

    await server.start()
    return server
