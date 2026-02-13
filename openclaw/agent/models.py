"""
Agent Models: LLM provider abstraction via LiteLLM
====================================================

This module provides a universal interface to call any LLM provider.

HOW IT WORKS (from studying reference-repo):
    reference-repo/src/agents/defaults.ts     → DEFAULT_PROVIDER = "anthropic", DEFAULT_MODEL = "claude-opus-4-6"
    reference-repo/src/agents/model-selection.ts → model parsing, alias resolution, normalization
    reference-repo/src/agents/model-auth.ts    → API key resolution, auth profiles

We use LiteLLM as a universal adapter:
    litellm.acompletion("anthropic/claude-sonnet-4-20250514", messages=[...])
    litellm.acompletion("openai/gpt-4o", messages=[...])
    litellm.acompletion("ollama/llama3.1", messages=[...])

This means ONE interface → EVERY model.

Token Counting:
    reference-repo uses tiktoken for token estimation.
    We do the same — tiktoken for OpenAI models, rough estimation for others.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import tiktoken

from openclaw.infra import get_logger

log = get_logger("agent/models")


# =============================================================================
# CONSTANTS — matching reference-repo/src/agents/defaults.ts
# =============================================================================

DEFAULT_PROVIDER = "anthropic"
DEFAULT_MODEL = "claude-opus-4-6"
DEFAULT_CONTEXT_TOKENS = 200_000

# Known context windows by model family (partial list for fast lookup)
MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    # Anthropic
    "claude-opus-4-6": 200_000,
    "claude-opus-4-5": 200_000,
    "claude-sonnet-4-5": 200_000,
    "claude-sonnet-4-20250514": 200_000,
    "claude-haiku-3-5": 200_000,
    # OpenAI
    "gpt-4o": 128_000,
    "gpt-4o-mini": 128_000,
    "gpt-4-turbo": 128_000,
    "gpt-4": 8_192,
    "o1": 200_000,
    "o1-mini": 128_000,
    "o3": 200_000,
    "o3-mini": 200_000,
    # Google
    "gemini-2.0-flash": 1_048_576,
    "gemini-2.5-pro": 1_048_576,
    "gemini-2.5-flash": 1_048_576,
    # Meta (via Ollama etc.)
    "llama3.1": 128_000,
    "llama3.2": 128_000,
}

# Anthropic model aliases (from reference model-selection.ts)
ANTHROPIC_MODEL_ALIASES: dict[str, str] = {
    "opus-4.6": "claude-opus-4-6",
    "opus-4.5": "claude-opus-4-5",
    "sonnet-4.5": "claude-sonnet-4-5",
    "sonnet-4": "claude-sonnet-4-20250514",
}


# =============================================================================
# DATA CLASSES
# =============================================================================

@dataclass
class ModelRef:
    """A resolved model reference: provider + model ID.

    Reference: ModelRef type in model-selection.ts
    """
    provider: str
    model: str

    @property
    def key(self) -> str:
        """Unique key for this model ref."""
        return f"{self.provider}/{self.model}"


@dataclass
class StreamChunk:
    """A single chunk from a streaming LLM response."""
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict[str, int] | None = None
    thinking: str = ""  # Extended thinking content (if provider supports it)


@dataclass
class LLMResponse:
    """Complete LLM response (non-streaming or accumulated)."""
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str = "stop"
    usage: dict[str, int] = field(default_factory=dict)
    model: str = ""
    provider: str = ""
    duration_ms: int = 0
    thinking: str = ""  # Extended thinking content (if provider supports it)


# =============================================================================
# MODEL PARSING — reference: model-selection.ts
# =============================================================================

def parse_model_ref(raw: str, default_provider: str = DEFAULT_PROVIDER) -> ModelRef | None:
    """Parse a 'provider/model' string into a ModelRef.

    Reference: parseModelRef() in model-selection.ts

    Examples:
        "anthropic/claude-sonnet-4-20250514" → ModelRef("anthropic", "claude-sonnet-4-20250514")
        "gpt-4o" → ModelRef("anthropic", "gpt-4o")  (uses default_provider for bare names)
        "ollama/llama3.1" → ModelRef("ollama", "llama3.1")
    """
    raw = raw.strip()
    if not raw:
        return None

    slash = raw.find("/")
    if slash == -1:
        # Bare model name — use default provider and normalize model
        provider = normalize_provider_id(default_provider)
        model = _normalize_provider_model_id(provider, raw)
        return ModelRef(provider=provider, model=model)

    provider_raw = raw[:slash].strip()
    provider = normalize_provider_id(provider_raw)
    model = raw[slash + 1:].strip()
    if not provider or not model:
        return None
    model = _normalize_provider_model_id(provider, model)
    return ModelRef(provider=provider, model=model)


def normalize_provider_id(provider: str) -> str:
    """Normalize a provider ID to a canonical form.

    Reference: normalizeProviderId() in model-selection.ts
    Only the 4 actual special cases from the reference are handled.
    Everything else is returned as-is (lowercased).
    """
    normalized = provider.strip().lower()
    if normalized in ("z.ai", "z-ai"):
        return "zai"
    if normalized == "opencode-zen":
        return "opencode"
    if normalized == "qwen":
        return "qwen-portal"
    if normalized == "kimi-code":
        return "kimi-coding"
    return normalized


def _normalize_anthropic_model_id(model: str) -> str:
    """Normalize Anthropic model aliases.

    Reference: normalizeAnthropicModelId() in model-selection.ts
    """
    trimmed = model.strip()
    if not trimmed:
        return trimmed
    return ANTHROPIC_MODEL_ALIASES.get(trimmed.lower(), trimmed)


def _normalize_google_model_id(model: str) -> str:
    """Normalize Google model IDs.

    Reference: normalizeGoogleModelId() in models-config.providers.ts
    """
    if model == "gemini-3-pro":
        return "gemini-3-pro-preview"
    if model == "gemini-3-flash":
        return "gemini-3-flash-preview"
    return model


def _normalize_provider_model_id(provider: str, model: str) -> str:
    """Normalize a model ID based on its provider.

    Reference: normalizeProviderModelId() in model-selection.ts
    """
    if provider == "anthropic":
        return _normalize_anthropic_model_id(model)
    if provider == "google":
        return _normalize_google_model_id(model)
    return model


def resolve_context_window(model: str) -> int:
    """Get the context window size for a model.

    Reference: lookupContextTokens() in context.ts
    """
    # Direct match
    if model in MODEL_CONTEXT_WINDOWS:
        return MODEL_CONTEXT_WINDOWS[model]

    # Partial match (model families)
    for known_model, tokens in MODEL_CONTEXT_WINDOWS.items():
        if known_model in model or model in known_model:
            return tokens

    return DEFAULT_CONTEXT_TOKENS


# =============================================================================
# TOKEN COUNTING
# =============================================================================

_ENCODING_CACHE: dict[str, tiktoken.Encoding] = {}


def _get_encoding(model: str = "gpt-4o") -> tiktoken.Encoding:
    """Get a tiktoken encoding, cached for performance."""
    if model not in _ENCODING_CACHE:
        try:
            _ENCODING_CACHE[model] = tiktoken.encoding_for_model(model)
        except KeyError:
            # Fall back to cl100k_base for unknown models
            _ENCODING_CACHE[model] = tiktoken.get_encoding("cl100k_base")
    return _ENCODING_CACHE[model]


def estimate_tokens(text: str, model: str = "gpt-4o") -> int:
    """Estimate token count for a string.

    Reference: estimateTokens() in compaction.ts
    Uses tiktoken for OpenAI models, rough estimation for others.
    """
    if not text:
        return 0
    try:
        enc = _get_encoding(model)
        return len(enc.encode(text))
    except Exception:
        # Rough fallback: ~4 chars per token
        return len(text) // 4


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate total tokens for a list of messages.

    Reference: estimateMessagesTokens() in compaction.ts
    """
    total = 0
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, str):
            total += estimate_tokens(content) + 4  # overhead per message
        elif isinstance(content, list):
            # Multi-part content (text + images)
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    total += estimate_tokens(part.get("text", ""))
            total += 4
        else:
            total += 4
        # Tool calls add tokens too
        tool_calls = msg.get("tool_calls", [])
        for tc in tool_calls:
            total += estimate_tokens(str(tc.get("function", {}).get("arguments", "")))
            total += 10  # overhead per tool call
    return total


# =============================================================================
# LLM PROVIDER — The universal model caller
# =============================================================================

class LLMProvider:
    """Universal LLM provider using LiteLLM.

    This abstracts away the differences between Anthropic, OpenAI, Google,
    and local models behind a single async interface.

    Reference: model-auth.ts (getApiKeyForModel), defaults.ts
    """

    def __init__(
        self,
        default_provider: str = DEFAULT_PROVIDER,
        default_model: str = DEFAULT_MODEL,
    ) -> None:
        self.default_provider = default_provider
        self.default_model = default_model

    def resolve_model(
        self,
        model_string: str | None = None,
    ) -> ModelRef:
        """Resolve a model string to a ModelRef.

        Reference: resolveConfiguredModelRef() in model-selection.ts
        """
        raw = (model_string or "").strip()
        if not raw:
            raw = f"{self.default_provider}/{self.default_model}"

        ref = parse_model_ref(raw, self.default_provider)
        if not ref:
            ref = ModelRef(provider=self.default_provider, model=self.default_model)

        return ref

    def _build_litellm_model(self, ref: ModelRef) -> str:
        """Convert our ModelRef to a litellm model string.

        LiteLLM expects format like: "anthropic/claude-sonnet-4-20250514", "gpt-4o", etc.
        """
        # LiteLLM handles most provider/model formats directly
        if ref.provider == "openai":
            # OpenAI models don't need the "openai/" prefix for litellm
            return ref.model
        return f"{ref.provider}/{ref.model}"

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 16384,
        temperature: float = 0.0,
        stream: bool = False,
        **kwargs: Any,
    ) -> LLMResponse:
        """Call an LLM and return the complete response.

        Reference: runEmbeddedAttempt() → calls AI SDK's streamText/generateText
        """
        import litellm

        ref = self.resolve_model(model)
        litellm_model = self._build_litellm_model(ref)
        started = time.time()

        log.info(
            "llm_call_start",
            provider=ref.provider,
            model=ref.model,
            message_count=len(messages),
            stream=stream,
        )

        try:
            call_params: dict[str, Any] = {
                "model": litellm_model,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
            if tools:
                call_params["tools"] = tools

            call_params.update(kwargs)

            if stream:
                return await self._stream_complete(call_params, ref, started)
            else:
                response = await litellm.acompletion(**call_params)
                duration_ms = int((time.time() - started) * 1000)

                choice = response.choices[0]
                text = choice.message.content or ""
                tool_calls = []
                if choice.message.tool_calls:
                    for tc in choice.message.tool_calls:
                        tool_calls.append({
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            },
                        })

                usage = {}
                if response.usage:
                    usage = {
                        "input": response.usage.prompt_tokens or 0,
                        "output": response.usage.completion_tokens or 0,
                        "total": response.usage.total_tokens or 0,
                    }

                log.info(
                    "llm_call_complete",
                    provider=ref.provider,
                    model=ref.model,
                    duration_ms=duration_ms,
                    usage=usage,
                )

                return LLMResponse(
                    text=text,
                    tool_calls=tool_calls,
                    finish_reason=choice.finish_reason or "stop",
                    usage=usage,
                    model=ref.model,
                    provider=ref.provider,
                    duration_ms=duration_ms,
                )

        except Exception as e:
            duration_ms = int((time.time() - started) * 1000)
            log.error(
                "llm_call_error",
                provider=ref.provider,
                model=ref.model,
                error=str(e),
                duration_ms=duration_ms,
            )
            raise

    async def _stream_complete(
        self,
        call_params: dict[str, Any],
        ref: ModelRef,
        started: float,
    ) -> LLMResponse:
        """Handle streaming completion, accumulating into a full response."""
        import litellm

        accumulated_text = ""
        accumulated_tool_calls: list[dict[str, Any]] = []
        finish_reason = "stop"
        usage: dict[str, int] = {}

        response = await litellm.acompletion(**call_params, stream=True)
        async for chunk in response:
            if chunk.choices:
                delta = chunk.choices[0].delta
                if delta.content:
                    accumulated_text += delta.content
                if delta.tool_calls:
                    for tc in delta.tool_calls:
                        # Accumulate tool call deltas
                        idx = tc.index if hasattr(tc, "index") else 0
                        while len(accumulated_tool_calls) <= idx:
                            accumulated_tool_calls.append({
                                "id": "",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            })
                        if tc.id:
                            accumulated_tool_calls[idx]["id"] = tc.id
                        if tc.function:
                            if tc.function.name:
                                accumulated_tool_calls[idx]["function"]["name"] = tc.function.name
                            if tc.function.arguments:
                                accumulated_tool_calls[idx]["function"]["arguments"] += tc.function.arguments
                if chunk.choices[0].finish_reason:
                    finish_reason = chunk.choices[0].finish_reason

            if hasattr(chunk, "usage") and chunk.usage:
                usage = {
                    "input": chunk.usage.prompt_tokens or 0,
                    "output": chunk.usage.completion_tokens or 0,
                    "total": chunk.usage.total_tokens or 0,
                }

        duration_ms = int((time.time() - started) * 1000)

        log.info(
            "llm_stream_complete",
            provider=ref.provider,
            model=ref.model,
            duration_ms=duration_ms,
            text_length=len(accumulated_text),
        )

        return LLMResponse(
            text=accumulated_text,
            tool_calls=accumulated_tool_calls,
            finish_reason=finish_reason,
            usage=usage,
            model=ref.model,
            provider=ref.provider,
            duration_ms=duration_ms,
        )

    async def stream(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 16384,
        temperature: float = 0.0,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Stream LLM response chunks.

        Yields StreamChunk objects as the model generates text.
        This is what powers real-time streaming to WebSocket clients.

        Reference: subscribeEmbeddedPiSession() in pi-embedded-subscribe.ts
        """
        import litellm

        ref = self.resolve_model(model)
        litellm_model = self._build_litellm_model(ref)

        call_params: dict[str, Any] = {
            "model": litellm_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
        }
        if tools:
            call_params["tools"] = tools
        call_params.update(kwargs)

        response = await litellm.acompletion(**call_params)
        async for chunk in response:
            if not chunk.choices:
                continue

            delta = chunk.choices[0].delta
            stream_chunk = StreamChunk()

            if delta.content:
                stream_chunk.text = delta.content

            if delta.tool_calls:
                for tc in delta.tool_calls:
                    tc_dict: dict[str, Any] = {}
                    if tc.id:
                        tc_dict["id"] = tc.id
                    if tc.function:
                        tc_dict["function"] = {}
                        if tc.function.name:
                            tc_dict["function"]["name"] = tc.function.name
                        if tc.function.arguments:
                            tc_dict["function"]["arguments"] = tc.function.arguments
                    stream_chunk.tool_calls.append(tc_dict)

            if chunk.choices[0].finish_reason:
                stream_chunk.finish_reason = chunk.choices[0].finish_reason

            if hasattr(chunk, "usage") and chunk.usage:
                stream_chunk.usage = {
                    "input": chunk.usage.prompt_tokens or 0,
                    "output": chunk.usage.completion_tokens or 0,
                    "total": chunk.usage.total_tokens or 0,
                }

            yield stream_chunk
