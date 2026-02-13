"""
Auto-Reply Engine: Inbound message → Agent → Outbound reply
==============================================================

This is the pipeline that processes inbound messages from any channel
and produces replies via the AI agent.

The full pipeline:
1. Receive inbound message (InboundMessage)
2. Check mention gating (skip if not mentioned in group)
3. Check DM access policy / allowlist
4. Enqueue in message debouncer (or process immediately)
5. Send ack reaction (optional)
6. Start typing indicator
7. Call the agent runtime
8. Deliver the reply via outbound pipeline
9. Remove ack reaction, stop typing

Reference:
    reference-repo/src/auto-reply/reply/get-reply.ts → getReplyFromConfig()
    reference-repo/src/auto-reply/reply/get-reply-run.ts → runPreparedReply()
    reference-repo/src/auto-reply/reply/route-reply.ts → routeReply()
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Awaitable, Callable

from openclaw.agent.runtime import AgentRuntime, AgentRunResult
from openclaw.channels.base import (
    InboundMessage,
    OutboundMessage,
    DeliveryResult,
    INTERNAL_CHANNEL,
    WEBCHAT_CHANNEL,
)
from openclaw.channels.mention_gating import should_gate_message
from openclaw.channels.typing import TypingController
from openclaw.channels.ack_reactions import (
    send_ack_reaction,
    remove_ack_reaction,
    should_ack_reaction,
)
from openclaw.channels.adapters import AckReactionScope
from openclaw.commands.parser import is_command, parse_command
from openclaw.commands.dispatch import dispatch_command, CommandContext
from openclaw.infra import get_logger
from openclaw.infra.agent_events import get_event_bus

log = get_logger("auto-reply")


# Callback for delivering a reply to the originating channel
DeliverReplyFn = Callable[[str, str, OutboundMessage], Awaitable[DeliveryResult]]


class AutoReplyEngine:
    """Processes inbound messages and produces agent replies.

    Reference: getReplyFromConfig() → runPreparedReply() → runReplyAgent()

    Full pipeline:
      inbound → gating → ack → typing → agent → outbound → cleanup
    """

    def __init__(
        self,
        *,
        agent: AgentRuntime,
        deliver_reply: DeliverReplyFn | None = None,
        channel_registry: Any = None,
        ack_reaction_scope: AckReactionScope = AckReactionScope.GROUP_MENTIONS,
    ) -> None:
        self.agent = agent
        self._deliver_reply = deliver_reply
        self._channel_registry = channel_registry
        self._event_bus = get_event_bus()
        self._ack_scope = ack_reaction_scope

    def set_delivery_handler(self, handler: DeliverReplyFn) -> None:
        """Set the callback for delivering replies to channels."""
        self._deliver_reply = handler

    def set_channel_registry(self, registry: Any) -> None:
        """Set the channel registry for plugin lookups."""
        self._channel_registry = registry

    async def handle_message(self, msg: InboundMessage) -> AgentRunResult | None:
        """Process an inbound message and produce a reply.

        This is the main entry point — called by channel plugins when
        a message arrives, and by the gateway for WebChat messages.

        Reference: getReplyFromConfig() in get-reply.ts
        """
        run_id = str(uuid.uuid4())

        log.info(
            "auto_reply_start",
            run_id=run_id,
            channel=msg.channel,
            session_key=msg.session_key,
            sender=msg.sender_name or msg.sender_id,
        )

        # --- Slash command interception ---
        if is_command(msg.body):
            return await self._handle_command(msg)

        # --- Mention gating (for group chats) ---
        channel_plugin = self._get_channel_plugin(msg.channel)
        if channel_plugin is not None:
            require_mention = True
            groups_adapter = getattr(channel_plugin, "groups", None)
            if groups_adapter is not None and msg.group_subject:
                require_mention = groups_adapter.resolve_require_mention(
                    msg.originating_to,
                    topic_id=msg.thread_id,
                )

            can_detect = getattr(channel_plugin, "mentions", None) is not None
            if should_gate_message(msg, require_mention=require_mention, can_detect_mention=can_detect):
                log.debug("auto_reply_gated", session_key=msg.session_key, reason="mention")
                return None

        # Register run context
        abort_event = asyncio.Event()
        self._event_bus.register_run_context(run_id, {
            "session_key": msg.session_key,
            "channel": msg.channel,
            "to": msg.originating_to,
        })
        self._event_bus.register_active_run(run_id, msg.session_key, abort_event)

        # Emit lifecycle start
        self._event_bus.emit_lifecycle_start(
            run_id,
            session_key=msg.session_key,
            channel=msg.channel,
        )

        # --- Ack reaction ---
        ack_sent = False
        if channel_plugin and should_ack_reaction(
            scope=self._ack_scope,
            chat_type=msg.chat_type,
            was_mentioned=msg.was_mentioned,
        ):
            ack_sent = await send_ack_reaction(
                channel_plugin,
                msg.originating_to,
                msg.message_id,
            )

        # --- Typing indicator ---
        typing_controller = TypingController(
            channel_plugin, msg.originating_to,
        ) if channel_plugin else None

        try:
            # Start typing
            if typing_controller:
                await typing_controller.start()

            # --- Run the agent ---
            result = await self.agent.run(
                message=msg.body,
                session_key=msg.session_key,
                images=msg.media_urls or None,
                on_stream=lambda text: self._event_bus.emit_assistant_text(
                    run_id, text, session_key=msg.session_key,
                ),
                abort_signal=abort_event,
            )

            # Stop typing before delivering
            if typing_controller:
                await typing_controller.stop()

            # Emit lifecycle end
            self._event_bus.emit_lifecycle_end(
                run_id,
                session_key=msg.session_key,
                text_length=len(result.text),
            )

            # --- Deliver the reply to the originating channel ---
            if result.text and self._deliver_reply:
                for payload in result.payloads:
                    outbound = OutboundMessage(
                        text=payload.get("text", ""),
                        is_error=payload.get("isError", False),
                        media_url=payload.get("mediaUrl", ""),
                        media_urls=payload.get("mediaUrls", []),
                    )
                    try:
                        await self._deliver_reply(
                            msg.channel,
                            msg.originating_to or msg.sender_id,
                            outbound,
                        )
                    except Exception as e:
                        log.error("reply_delivery_failed",
                                  channel=msg.channel, error=str(e))

            # --- Remove ack reaction after reply ---
            if ack_sent and channel_plugin:
                await remove_ack_reaction(
                    channel_plugin,
                    msg.originating_to,
                    msg.message_id,
                )

            log.info(
                "auto_reply_complete",
                run_id=run_id,
                session_key=msg.session_key,
                text_length=len(result.text),
                aborted=result.aborted,
            )

            return result

        except Exception as e:
            log.error("auto_reply_error", run_id=run_id, error=str(e))
            self._event_bus.emit_lifecycle_error(run_id, str(e), msg.session_key)

            # Stop typing on error
            if typing_controller:
                await typing_controller.stop()

            # Remove ack on error
            if ack_sent and channel_plugin:
                await remove_ack_reaction(
                    channel_plugin, msg.originating_to, msg.message_id,
                )

            return None

        finally:
            self._event_bus.deregister_active_run(run_id)
            self._event_bus.clear_run_context(run_id)

    async def _handle_command(self, msg: InboundMessage) -> AgentRunResult | None:
        """Intercept and handle slash commands before agent processing.

        Reference: handleCommands() in commands-core.ts
        """
        parsed = parse_command(msg.body)
        if parsed is None:
            return None

        log.info(
            "command_detected",
            command=parsed.command.key,
            channel=msg.channel,
            session_key=msg.session_key,
        )

        ctx = CommandContext(
            session_key=msg.session_key,
            channel=msg.channel,
            sender_id=msg.sender_id,
            sender_name=msg.sender_name,
            is_owner=msg.is_command_authorized,
            agent=self.agent,
            event_bus=self._event_bus,
        )

        result = await dispatch_command(parsed, ctx)

        # Handle session reset if requested
        if result.reset_session and self.agent and hasattr(self.agent, 'session_manager'):
            try:
                self.agent.session_manager.reset_session(msg.session_key)
            except Exception as e:
                log.error("session_reset_failed", error=str(e))

        # Handle session compaction if requested
        if result.compact_session and self.agent:
            try:
                await self.agent.run(
                    message="[SYSTEM] Compact the current session context.",
                    session_key=msg.session_key,
                )
            except Exception as e:
                log.error("session_compact_failed", error=str(e))

        # Deliver the command reply
        if result.reply and self._deliver_reply:
            outbound = OutboundMessage(
                text=result.reply,
                is_error=result.is_error,
            )
            try:
                await self._deliver_reply(
                    msg.channel,
                    msg.originating_to or msg.sender_id,
                    outbound,
                )
            except Exception as e:
                log.error("command_reply_delivery_failed", error=str(e))

        # Return a synthetic result
        if result.reply:
            return AgentRunResult(
                text=result.reply,
                payloads=[{"text": result.reply}],
            )
        return None

    def _get_channel_plugin(self, channel_id: str) -> Any:
        """Look up a channel plugin from the registry."""
        if self._channel_registry is None:
            return None
        return self._channel_registry.get(channel_id)
