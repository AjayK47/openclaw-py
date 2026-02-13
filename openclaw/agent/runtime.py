"""
Agent Runtime: The core agent loop — think → act → respond
=============================================================

This is THE HEART of OpenClaw. When a user sends a message, the runtime:

1. Loads (or creates) the conversation session
2. Builds the system prompt from workspace files
3. Prepends conversation history from the session
4. Calls the LLM with the full message array + tools
5. Processes the response:
   - If text → stream it back to the client
   - If tool calls → execute tools → append results → loop back to step 4
   - If stop → save everything to the session
6. Returns the final response

HOW IT WORKS (from studying reference-repo/src/agents/pi-embedded-runner/run.ts):

    runEmbeddedPiAgent() is the main entry point (888 lines!).
    It resolves the model, auth, workspace, and runs the agent loop.

    The inner loop:
        1. Build payloads (system prompt + history + user message)
        2. Call the LLM via runEmbeddedAttempt()
        3. Handle errors: context overflow → compact → retry
        4. Handle tool calls: execute → append → re-call LLM
        5. Handle completion: extract text → build response payloads

Reference:
    reference-repo/src/agents/pi-embedded-runner/run.ts     → runEmbeddedPiAgent()
    reference-repo/src/agents/pi-embedded-runner/types.ts   → EmbeddedPiRunResult
    reference-repo/src/agents/pi-embedded-subscribe.ts      → subscribeEmbeddedPiSession()
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from openclaw.agent.compaction import compact_session
from openclaw.agent.context_window_guard import (
    check_context_window,
    CONTEXT_WINDOW_HARD_MIN_TOKENS,
)
from openclaw.agent.directives import parse_inline_directives, StreamingDirectiveAccumulator
from openclaw.agent.failover import (
    call_with_fallback,
    classify_failover_reason,
    is_context_overflow_error,
    is_retryable_reason,
)
from openclaw.agent.models import (
    DEFAULT_CONTEXT_TOKENS,
    LLMProvider,
    LLMResponse,
    StreamChunk,
    estimate_messages_tokens,
    resolve_context_window,
)
from openclaw.agent.response_template import resolve_response_prefix_template
from openclaw.agent.stream_coalescer import StreamCoalescer, CoalesceConfig
from openclaw.agent.thinking import (
    ThinkLevel,
    normalize_think_level,
    map_thinking_params,
    pick_fallback_think_level,
    supports_thinking,
)
from openclaw.agent.tool_result_truncation import (
    truncate_oversized_tool_results_in_messages,
    session_likely_has_oversized_tool_results,
)
from openclaw.agent.usage_accumulator import UsageAccumulator
from openclaw.agent.prompt import build_system_prompt
from openclaw.agent.workspace import ensure_workspace, resolve_default_workspace_dir
from openclaw.infra import get_logger
from openclaw.session.manager import SessionManager
from openclaw.session.store import TranscriptMessage

log = get_logger("agent/runtime")


# =============================================================================
# CONSTANTS
# =============================================================================

MAX_TOOL_ROUNDS = 50
MAX_OVERFLOW_COMPACTION_ATTEMPTS = 3

# Avoid Anthropic's refusal test token poisoning session transcripts.
# Reference: run.ts lines 63-74
ANTHROPIC_MAGIC_STRING_TRIGGER_REFUSAL = "ANTHROPIC_MAGIC_STRING_TRIGGER_REFUSAL"
ANTHROPIC_MAGIC_STRING_REPLACEMENT = "ANTHROPIC MAGIC STRING TRIGGER REFUSAL (redacted)"


def _scrub_anthropic_refusal_magic(prompt: str) -> str:
    """Scrub Anthropic's refusal magic string from prompts.

    Reference: scrubAnthropicRefusalMagic() in run.ts
    """
    if ANTHROPIC_MAGIC_STRING_TRIGGER_REFUSAL not in prompt:
        return prompt
    return prompt.replace(
        ANTHROPIC_MAGIC_STRING_TRIGGER_REFUSAL,
        ANTHROPIC_MAGIC_STRING_REPLACEMENT,
    )


# =============================================================================
# DATA CLASSES — matching reference types.ts
# =============================================================================

@dataclass
class AgentMeta:
    """Metadata about the agent run.

    Reference: EmbeddedPiAgentMeta in types.ts
    """
    session_id: str = ""
    provider: str = ""
    model: str = ""
    compaction_count: int = 0
    tool_rounds: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    think_level: str = "off"
    thinking_content: str = ""
    directives_applied: list[str] = field(default_factory=list)
    # Accurate usage tracking with last-call cache awareness
    # Reference: UsageAccumulator in run.ts lines 77-156
    usage_accumulator: UsageAccumulator = field(default_factory=UsageAccumulator)


@dataclass
class AgentRunResult:
    """The result of running the agent.

    Reference: EmbeddedPiRunResult in types.ts
    """
    text: str = ""
    payloads: list[dict[str, Any]] = field(default_factory=list)
    meta: AgentMeta = field(default_factory=AgentMeta)
    aborted: bool = False
    error: dict[str, str] | None = None


# =============================================================================
# STREAMING CALLBACK TYPE
# =============================================================================

# Called when streaming text chunks to the client
OnStreamChunk = Callable[[str], Any]  # (text_chunk) -> None
# Extended callback with thinking support
OnStreamChunkEx = Callable[[str, str], Any]  # (text_chunk, thinking_chunk) -> None


# =============================================================================
# AGENT RUNTIME
# =============================================================================

class AgentRuntime:
    """The core agent runtime — handles the prompt → LLM → tools → response loop.

    Reference: runEmbeddedPiAgent() in run.ts
    """

    def __init__(
        self,
        *,
        llm: LLMProvider | None = None,
        session_manager: SessionManager | None = None,
        workspace_dir: str | None = None,
        # Config
        default_model: str = "anthropic/claude-opus-4-6",
        fallback_models: list[str] | None = None,
        max_tokens: int = 16384,
        temperature: float = 0.0,
        max_tool_rounds: int = MAX_TOOL_ROUNDS,
    ) -> None:
        self.llm = llm or LLMProvider()
        self.session_manager = session_manager or SessionManager()
        self.workspace_dir = workspace_dir or resolve_default_workspace_dir()
        self.default_model = default_model
        self.fallback_models = fallback_models
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.max_tool_rounds = max_tool_rounds

        # Available tools (will be registered separately in Phase 3)
        self._tools: list[dict[str, Any]] = []
        self._tool_handlers: dict[str, Callable[..., Any]] = {}

        # Whether memory tools are registered (controls system prompt guidance)
        self.has_memory_tools: bool = False

    # =========================================================================
    # TOOL REGISTRATION
    # =========================================================================

    def register_tool(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any],
        handler: Callable[..., Any],
    ) -> None:
        """Register a tool that the agent can use."""
        self._tools.append({
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": parameters,
            },
        })
        self._tool_handlers[name] = handler
        log.debug("tool_registered", name=name)

    # =========================================================================
    # MAIN RUN — the entry point
    # =========================================================================

    async def run(
        self,
        *,
        message: str,
        session_key: str,
        images: list[str] | None = None,
        on_stream: OnStreamChunk | None = None,
        abort_signal: asyncio.Event | None = None,
        extra_system_prompt: str | None = None,
        think_level: str | None = None,
        response_prefix_template: str | None = None,
        coalesce_config: CoalesceConfig | None = None,
    ) -> AgentRunResult:
        """Run the agent with a user message.

        This is the main entry point — equivalent to runEmbeddedPiAgent() in run.ts.

        Flow:
        1. Parse inline directives from user message
        2. Get/create session
        3. Build system prompt
        4. Load history
        5. Add user message
        6. Call LLM (with thinking + potential compaction + failover)
        7. Handle tool calls in a loop
        8. Save everything to session
        9. Apply response prefix template
        10. Return result
        """
        started = time.time()

        # 0. Parse inline directives from the message
        parsed = parse_inline_directives(message)
        effective_message = parsed.cleaned_message or message

        # Apply directives
        effective_think_level = normalize_think_level(
            parsed.think_level or think_level, default=ThinkLevel.OFF,
        )
        effective_model = parsed.model  # Model override from directive
        directive_temp = parsed.temperature
        directive_max_tokens = parsed.max_tokens

        if parsed.has_directives:
            log.info("directives_parsed", directives=parsed.raw_directives)

        # Handle /clear directive
        if parsed.clear:
            self.session_manager.reset_session(session_key)
            log.info("session_cleared_by_directive", session_key=session_key)

        # 1. Get or create session
        entry = self.session_manager.get_or_create_session(session_key)
        session_id = entry.session_id

        # Resolve model (with optional directive override)
        model_name = effective_model or self.default_model
        model_ref = self.llm.resolve_model(model_name)

        meta = AgentMeta(
            session_id=session_id,
            provider=model_ref.provider,
            model=model_ref.model,
            think_level=effective_think_level.value,
            directives_applied=parsed.raw_directives,
        )

        # Context window guard — block models with insufficient context
        # Reference: context-window-guard.ts
        context_window = resolve_context_window(model_ref.model)
        guard_result = check_context_window(
            provider=model_ref.provider,
            model_id=model_ref.model,
            model_context_window=context_window,
        )
        if guard_result.should_block:
            raise ValueError(
                f"Model '{model_ref.model}' has a context window of {guard_result.tokens} tokens, "
                f"which is below the minimum of {CONTEXT_WINDOW_HARD_MIN_TOKENS} tokens. "
                f"Please use a model with a larger context window."
            )

        log.info(
            "agent_run_start",
            session_key=session_key,
            session_id=session_id,
            model=model_ref.key,
            context_window=guard_result.tokens,
        )

        # 2. Ensure workspace
        ensure_workspace(self.workspace_dir)

        # 3. Build system prompt
        tool_names = [t["function"]["name"] for t in self._tools]
        system_prompt = build_system_prompt(
            workspace_dir=self.workspace_dir,
            model=model_ref.model,
            provider=model_ref.provider,
            tool_names=tool_names or None,
            extra_system_prompt=extra_system_prompt,
            has_memory_tools=self.has_memory_tools,
        )

        # 4. Load conversation history
        history_messages = self.session_manager.load_messages(session_key)

        # 5. Build the messages array for the LLM
        llm_messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
        ]

        # Add compaction summary if present
        if entry.summary:
            llm_messages.append({
                "role": "system",
                "content": f"[Previous conversation summary]\n{entry.summary}",
            })

        # Add conversation history
        for msg in history_messages:
            llm_messages.append(msg.to_llm_message())

        # Add the new user message (with Anthropic refusal scrubbing)
        user_message_text = _scrub_anthropic_refusal_magic(effective_message)
        user_content: Any = user_message_text
        if images:
            # Multi-modal: text + images
            user_content = [{"type": "text", "text": user_message_text}]
            for img_url in images:
                user_content.append({
                    "type": "image_url",
                    "image_url": {"url": img_url},
                })

        llm_messages.append({"role": "user", "content": user_content})

        # Save user message to transcript
        user_msg = TranscriptMessage(
            role="user",
            content=message,
            ts=time.time() * 1000,
        )
        self.session_manager.append_message(session_key, user_msg)

        # Resolve thinking parameters
        thinking_extra_kwargs: dict[str, Any] = {}
        if effective_think_level != ThinkLevel.OFF:
            thinking_extra_kwargs = map_thinking_params(
                effective_think_level, model_ref.provider, model_ref.model,
            )
            if thinking_extra_kwargs:
                log.info("thinking_enabled", level=effective_think_level.value,
                         params=list(thinking_extra_kwargs.keys()))

        # Resolve temperature / max_tokens overrides from directives
        effective_temp = directive_temp if directive_temp is not None else self.temperature
        effective_max_tokens = directive_max_tokens if directive_max_tokens is not None else self.max_tokens

        # 6. Run the agent loop (LLM call + tool execution)
        try:
            result = await self._agent_loop(
                llm_messages=llm_messages,
                session_key=session_key,
                model_ref=model_ref,
                meta=meta,
                on_stream=on_stream,
                abort_signal=abort_signal,
                thinking_kwargs=thinking_extra_kwargs,
                temperature=effective_temp,
                max_tokens=effective_max_tokens,
                coalesce_config=coalesce_config,
            )
        except Exception as e:
            duration_ms = int((time.time() - started) * 1000)
            log.error("agent_run_error", session_key=session_key, error=str(e))
            return AgentRunResult(
                text=f"Error: {e}",
                payloads=[{"text": f"Error: {e}", "isError": True}],
                meta=meta,
                error={"kind": "runtime_error", "message": str(e)},
            )

        duration_ms = int((time.time() - started) * 1000)

        # Apply response prefix template
        if response_prefix_template and result.text:
            prefix = resolve_response_prefix_template(
                response_prefix_template,
                model=model_ref.model,
                provider=model_ref.provider,
                thinking_level=effective_think_level.value,
                agent_id=entry.agent_id if hasattr(entry, "agent_id") else "main",
                session_key=session_key,
                duration_ms=duration_ms,
                token_count=meta.usage.get("total_tokens", 0),
            )
            if prefix:
                result.text = f"{prefix}\n\n{result.text}"

        log.info(
            "agent_run_complete",
            session_key=session_key,
            duration_ms=duration_ms,
            text_length=len(result.text),
            tool_rounds=meta.tool_rounds,
            compaction_count=meta.compaction_count,
            think_level=effective_think_level.value,
        )

        # Update session model info
        self.session_manager.update_session_model(
            session_key, model_ref.provider, model_ref.model,
        )

        return result

    # =========================================================================
    # AGENT LOOP — the inner LLM ↔ tool execution cycle
    # =========================================================================

    async def _agent_loop(
        self,
        *,
        llm_messages: list[dict[str, Any]],
        session_key: str,
        model_ref: Any,
        meta: AgentMeta,
        on_stream: OnStreamChunk | None = None,
        abort_signal: asyncio.Event | None = None,
        thinking_kwargs: dict[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        coalesce_config: CoalesceConfig | None = None,
    ) -> AgentRunResult:
        """The inner agent loop: call LLM → handle tool calls → repeat.

        Reference: the while(true) loop inside runEmbeddedPiAgent()
        """
        accumulated_text = ""
        accumulated_thinking = ""
        tool_round = 0
        compaction_attempts = 0
        attempted_think_levels: set[str] = set()
        if meta.think_level and meta.think_level != "off":
            attempted_think_levels.add(meta.think_level)

        eff_temperature = temperature if temperature is not None else self.temperature
        eff_max_tokens = max_tokens or self.max_tokens
        extra_kwargs = dict(thinking_kwargs or {})

        while tool_round < self.max_tool_rounds:
            # Check abort
            if abort_signal and abort_signal.is_set():
                return AgentRunResult(
                    text=accumulated_text,
                    payloads=[{"text": accumulated_text}] if accumulated_text else [],
                    meta=meta,
                    aborted=True,
                )

            # Pre-emptive tool result truncation — prevent context overflow
            # Reference: truncateOversizedToolResultsInMessages() in tool-result-truncation.ts
            context_window = resolve_context_window(model_ref.model)
            llm_messages, trunc_count = truncate_oversized_tool_results_in_messages(
                llm_messages, context_window,
            )
            if trunc_count > 0:
                log.info(
                    "tool_results_truncated_before_llm_call",
                    truncated_count=trunc_count,
                    context_window=context_window,
                )

            # Check context size and compact if needed
            total_tokens = estimate_messages_tokens(llm_messages)

            if total_tokens > context_window * 0.85 and compaction_attempts < MAX_OVERFLOW_COMPACTION_ATTEMPTS:
                compaction_attempts += 1
                log.info(
                    "auto_compaction_triggered",
                    tokens=total_tokens,
                    context_window=context_window,
                    attempt=compaction_attempts,
                )

                # Load full history for compaction
                history = self.session_manager.load_messages(session_key)
                if history:
                    compaction_result = await compact_session(
                        history,
                        self.llm,
                        model=self.default_model,
                        context_window=context_window,
                    )
                    if compaction_result.compacted and compaction_result.summary:
                        meta.compaction_count += 1
                        self.session_manager.update_session_summary(
                            session_key, compaction_result.summary,
                        )
                        # Rebuild messages with compacted history
                        llm_messages = self._rebuild_messages_after_compaction(
                            llm_messages,
                            compaction_result.summary,
                            session_key,
                        )
                        log.info("auto_compaction_success", tokens_after=compaction_result.tokens_after)

            # Call the LLM
            try:
                if on_stream:
                    response = await self._stream_llm_call(
                        llm_messages, model_ref, on_stream,
                        extra_kwargs=extra_kwargs,
                        temperature=eff_temperature,
                        max_tokens=eff_max_tokens,
                        coalesce_config=coalesce_config,
                    )
                else:
                    response = await self.llm.complete(
                        llm_messages,
                        model=model_ref.key,
                        tools=self._tools or None,
                        max_tokens=eff_max_tokens,
                        temperature=eff_temperature,
                        **extra_kwargs,
                    )
                # Accumulate thinking content
                if response.thinking:
                    accumulated_thinking += response.thinking
                    meta.thinking_content = accumulated_thinking
            except Exception as e:
                error_msg = str(e)
                reason = classify_failover_reason(error_msg)

                # Try thinking level fallback (reference: run.ts)
                if extra_kwargs and meta.think_level != "off":
                    fallback = pick_fallback_think_level(
                        error_msg,
                        {normalize_think_level(lvl) for lvl in attempted_think_levels},
                    )
                    if fallback is not None:
                        log.info("thinking_fallback", from_level=meta.think_level, to_level=fallback.value)
                        meta.think_level = fallback.value
                        attempted_think_levels.add(fallback.value)
                        extra_kwargs = map_thinking_params(fallback, model_ref.provider, model_ref.model)
                        continue  # Retry with fallback thinking level

                # Try context overflow recovery
                if is_context_overflow_error(error_msg) and compaction_attempts < MAX_OVERFLOW_COMPACTION_ATTEMPTS:
                    compaction_attempts += 1
                    log.warn("context_overflow_recovery", attempt=compaction_attempts)

                    # Try tool result truncation first (cheaper than compaction)
                    # Reference: sessionLikelyHasOversizedToolResults() check in run.ts
                    if session_likely_has_oversized_tool_results(
                        llm_messages, resolve_context_window(model_ref.model)
                    ):
                        llm_messages, trunc_ct = truncate_oversized_tool_results_in_messages(
                            llm_messages, resolve_context_window(model_ref.model),
                        )
                        if trunc_ct > 0:
                            log.info(
                                "truncated_oversized_tool_results_on_overflow",
                                truncated_count=trunc_ct,
                            )
                            continue  # Retry with truncated results

                    # Fall back to compaction
                    history = self.session_manager.load_messages(session_key)
                    if history:
                        compact_result = await compact_session(
                            history, self.llm, model=self.default_model,
                            context_window=resolve_context_window(model_ref.model),
                        )
                        if compact_result.compacted and compact_result.summary:
                            meta.compaction_count += 1
                            self.session_manager.update_session_summary(
                                session_key, compact_result.summary,
                            )
                            llm_messages = self._rebuild_messages_after_compaction(
                                llm_messages, compact_result.summary, session_key,
                            )
                            continue  # Retry with compacted context

                # Try model failover
                if self.fallback_models and is_retryable_reason(reason):
                    log.warn("attempting_model_failover", reason=reason)
                    fallback_result = await call_with_fallback(
                        self.llm,
                        llm_messages,
                        primary_model=model_ref.key,
                        fallback_models=self.fallback_models,
                        tools=self._tools or None,
                        max_tokens=self.max_tokens,
                        temperature=self.temperature,
                    )
                    if fallback_result.success:
                        response = fallback_result.result
                        meta.provider = fallback_result.provider
                        meta.model = fallback_result.model
                    else:
                        raise
                else:
                    raise

            # Update usage — use accumulator for accurate last-call tracking
            # Reference: mergeUsageIntoAccumulator() in run.ts lines 108-128
            if response.usage:
                meta.usage_accumulator.merge(response.usage)
                # Also keep the legacy simple dict for backwards compat
                for k, v in response.usage.items():
                    meta.usage[k] = meta.usage.get(k, 0) + v

            # Process response
            if response.text:
                accumulated_text += response.text

            # Handle tool calls
            if response.tool_calls:
                tool_round += 1
                meta.tool_rounds = tool_round

                # Append assistant's message (with tool calls) to LLM messages
                assistant_msg: dict[str, Any] = {"role": "assistant", "content": response.text or ""}
                assistant_msg["tool_calls"] = response.tool_calls
                llm_messages.append(assistant_msg)

                # Save assistant message to transcript
                self.session_manager.append_message(
                    session_key,
                    TranscriptMessage(
                        role="assistant",
                        content=response.text or "",
                        tool_calls=response.tool_calls,
                        ts=time.time() * 1000,
                        usage=response.usage or None,
                    ),
                )

                # Execute each tool call
                for tc in response.tool_calls:
                    func = tc.get("function", {})
                    tool_name = func.get("name", "")
                    tool_args_str = func.get("arguments", "{}")
                    tool_call_id = tc.get("id", "")

                    # Truncate args for logging (avoid huge payloads)
                    args_preview = tool_args_str[:500] + "..." if len(tool_args_str) > 500 else tool_args_str
                    log.info("tool_call", name=tool_name, id=tool_call_id, args=args_preview)

                    # Execute the tool
                    _tool_start = time.time()
                    tool_result = await self._execute_tool(tool_name, tool_args_str, tool_call_id)
                    _tool_duration = int((time.time() - _tool_start) * 1000)

                    # Log tool result (truncated)
                    result_preview = tool_result[:300] + "..." if len(tool_result) > 300 else tool_result
                    is_error = tool_result.startswith("Error")
                    log.info(
                        "tool_result",
                        name=tool_name,
                        id=tool_call_id,
                        duration_ms=_tool_duration,
                        result_length=len(tool_result),
                        is_error=is_error,
                        preview=result_preview,
                    )

                    # Append tool result to LLM messages
                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": tool_call_id,
                        "content": tool_result,
                    }
                    llm_messages.append(tool_msg)

                    # Save tool result to transcript
                    self.session_manager.append_message(
                        session_key,
                        TranscriptMessage(
                            role="tool",
                            content=tool_result,
                            tool_call_id=tool_call_id,
                            name=tool_name,
                            ts=time.time() * 1000,
                        ),
                    )

                # Continue the loop (LLM will see tool results)
                continue

            # No tool calls — we're done
            # Save final assistant message to transcript
            self.session_manager.append_message(
                session_key,
                TranscriptMessage(
                    role="assistant",
                    content=accumulated_text,
                    ts=time.time() * 1000,
                    usage=response.usage or None,
                    finish_reason=response.finish_reason,
                ),
            )
            break

        return AgentRunResult(
            text=accumulated_text,
            payloads=[{"text": accumulated_text}] if accumulated_text else [],
            meta=meta,
        )

    # =========================================================================
    # STREAMING LLM CALL
    # =========================================================================

    async def _stream_llm_call(
        self,
        messages: list[dict[str, Any]],
        model_ref: Any,
        on_stream: OnStreamChunk,
        *,
        extra_kwargs: dict[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        coalesce_config: CoalesceConfig | None = None,
    ) -> LLMResponse:
        """Call the LLM with streaming, forwarding chunks to the callback.

        Supports stream coalescing and streaming directive extraction.
        """
        accumulated_text = ""
        accumulated_thinking = ""
        accumulated_tool_calls: list[dict[str, Any]] = []
        finish_reason = "stop"
        usage: dict[str, int] = {}

        # Set up optional stream coalescer
        coalescer: StreamCoalescer | None = None
        if coalesce_config and coalesce_config.enabled:
            coalescer = StreamCoalescer(
                config=coalesce_config,
                on_flush=lambda text: on_stream(text),
            )

        # Set up streaming directive accumulator
        directive_acc = StreamingDirectiveAccumulator()

        eff_temp = temperature if temperature is not None else self.temperature
        eff_max = max_tokens or self.max_tokens

        stream_kwargs: dict[str, Any] = {}
        if extra_kwargs:
            stream_kwargs.update(extra_kwargs)

        async for chunk in self.llm.stream(
            messages,
            model=model_ref.key,
            tools=self._tools or None,
            max_tokens=eff_max,
            temperature=eff_temp,
            **stream_kwargs,
        ):
            # Handle thinking content
            if chunk.thinking:
                accumulated_thinking += chunk.thinking

            if chunk.text:
                # Extract streaming directives (e.g., [[reply:id]])
                clean_text = directive_acc.process(chunk.text)

                if clean_text:
                    accumulated_text += clean_text
                    if coalescer:
                        await coalescer.enqueue(clean_text)
                    else:
                        on_stream(clean_text)

            if chunk.tool_calls:
                for tc in chunk.tool_calls:
                    if tc.get("id"):
                        accumulated_tool_calls.append({
                            "id": tc.get("id", ""),
                            "type": "function",
                            "function": {
                                "name": tc.get("function", {}).get("name", ""),
                                "arguments": tc.get("function", {}).get("arguments", ""),
                            },
                        })
                    elif accumulated_tool_calls:
                        last = accumulated_tool_calls[-1]
                        fn = tc.get("function", {})
                        if fn.get("arguments"):
                            last["function"]["arguments"] += fn["arguments"]

            if chunk.finish_reason:
                finish_reason = chunk.finish_reason

            if chunk.usage:
                usage = chunk.usage

        # Flush remaining coalesced content
        if coalescer:
            await coalescer.flush()

        # Flush any remaining partial directive content
        remaining = directive_acc.flush()
        if remaining:
            accumulated_text += remaining
            on_stream(remaining)

        return LLMResponse(
            text=accumulated_text,
            tool_calls=accumulated_tool_calls,
            finish_reason=finish_reason,
            usage=usage,
            model=model_ref.model,
            provider=model_ref.provider,
            thinking=accumulated_thinking,
        )

    # =========================================================================
    # TOOL EXECUTION
    # =========================================================================

    async def _execute_tool(
        self, tool_name: str, args_str: str, tool_call_id: str = "",
    ) -> str:
        """Execute a tool call and return the result as a string.

        Dispatches to the registered tool handler, parses JSON arguments,
        and returns the result as a string.

        Tool handlers follow the ToolExecuteFn signature:
            (tool_call_id: str, params: dict) -> ToolResult
        """

        handler = self._tool_handlers.get(tool_name)
        if not handler:
            return f"Error: Unknown tool '{tool_name}'"

        try:
            args = json.loads(args_str) if args_str else {}
        except json.JSONDecodeError:
            return f"Error: Invalid arguments for tool '{tool_name}'"

        try:
            if asyncio.iscoroutinefunction(handler):
                result = await handler(tool_call_id, args)
            else:
                result = handler(tool_call_id, args)

            # Handle ToolResult objects (from ToolDefinition.execute)
            if hasattr(result, "to_text"):
                return result.to_text()
            if isinstance(result, str):
                return result
            return json.dumps(result, ensure_ascii=False, indent=2)

        except Exception as e:
            log.error("tool_execution_error", tool=tool_name, error=str(e))
            return f"Error executing tool '{tool_name}': {e}"

    # =========================================================================
    # HELPERS
    # =========================================================================

    def _rebuild_messages_after_compaction(
        self,
        old_messages: list[dict[str, Any]],
        summary: str,
        session_key: str,
    ) -> list[dict[str, Any]]:
        """Rebuild the LLM messages array after compaction.

        Keeps: system prompt + compaction summary + recent messages + user message
        """
        # System prompt is always first
        system_msg = old_messages[0] if old_messages else {"role": "system", "content": ""}

        # Build new messages
        new_messages = [system_msg]
        new_messages.append({
            "role": "system",
            "content": f"[Previous conversation summary]\n{summary}",
        })

        # Keep only the last few messages (user message + recent context)
        recent = self.session_manager.load_messages(session_key, limit_turns=3)
        for msg in recent:
            new_messages.append(msg.to_llm_message())

        # Ensure the last user message is included
        if old_messages and old_messages[-1].get("role") == "user":
            # Check it's not already in recent
            last_user = old_messages[-1]
            if not any(
                m.get("role") == "user" and m.get("content") == last_user.get("content")
                for m in new_messages
            ):
                new_messages.append(last_user)

        return new_messages
