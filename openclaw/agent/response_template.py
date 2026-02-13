"""Response prefix template engine.

Reference:
  - src/auto-reply/reply/response-prefix-template.ts → resolveResponsePrefixTemplate
  - src/auto-reply/reply/response-prefix-template.ts → extractShortModelName

Resolves templates like "{model} | {thinkingLevel}" into actual values
that can be prepended to agent responses for transparency.
"""

from __future__ import annotations

import re
import logging
from typing import Any

log = logging.getLogger(__name__)


# =============================================================================
# SHORT MODEL NAME EXTRACTION
# =============================================================================

# Known model prefixes and their short names
_MODEL_SHORT_NAMES: dict[str, str] = {
    "gpt-4o": "GPT-4o",
    "gpt-4-turbo": "GPT-4T",
    "gpt-4": "GPT-4",
    "gpt-3.5-turbo": "GPT-3.5",
    "gpt-3.5": "GPT-3.5",
    "claude-4": "Claude 4",
    "claude-3.5-sonnet": "Claude 3.5S",
    "claude-3-5-sonnet": "Claude 3.5S",
    "claude-3-opus": "Claude 3O",
    "claude-3-sonnet": "Claude 3S",
    "claude-3-haiku": "Claude 3H",
    "claude-2": "Claude 2",
    "o1-preview": "o1",
    "o1-mini": "o1-mini",
    "o1": "o1",
    "o3-mini": "o3-mini",
    "o3": "o3",
    "o4-mini": "o4-mini",
    "gemini-2.0-flash": "Gemini 2F",
    "gemini-1.5-pro": "Gemini 1.5P",
    "gemini-1.5-flash": "Gemini 1.5F",
    "gemini-pro": "Gemini Pro",
    "deepseek-chat": "DeepSeek",
    "deepseek-reasoner": "DeepSeek-R",
    "deepseek-coder": "DeepSeek-C",
    "llama-3": "Llama 3",
    "llama-2": "Llama 2",
    "mixtral": "Mixtral",
    "mistral": "Mistral",
    "command-r": "Command R",
    "command-r-plus": "Command R+",
}


def extract_short_model_name(model: str) -> str:
    """Extract a short, readable model name from a full model identifier.

    Reference: extractShortModelName() in response-prefix-template.ts

    Examples:
        "gpt-4o-2024-05-13" → "GPT-4o"
        "claude-3-5-sonnet-20241022" → "Claude 3.5S"
        "accounts/fireworks/models/llama-3-70b" → "Llama 3"
    """
    if not model:
        return "Unknown"

    # Strip path prefixes (e.g., accounts/fireworks/models/...)
    if "/" in model:
        model = model.rsplit("/", 1)[-1]

    model_lower = model.lower()

    # Try known short names (longest prefix match)
    best_match = ""
    best_name = ""
    for prefix, short in _MODEL_SHORT_NAMES.items():
        if model_lower.startswith(prefix) and len(prefix) > len(best_match):
            best_match = prefix
            best_name = short

    if best_name:
        return best_name

    # Fallback: capitalize first word, truncate
    parts = model.split("-")
    if len(parts) >= 2:
        return f"{parts[0].capitalize()}-{parts[1]}"
    return model[:20]


# =============================================================================
# PROVIDER SHORT NAME
# =============================================================================

_PROVIDER_SHORT_NAMES: dict[str, str] = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "google": "Google",
    "vertex_ai": "Vertex",
    "azure": "Azure",
    "deepseek": "DeepSeek",
    "fireworks_ai": "Fireworks",
    "together_ai": "Together",
    "groq": "Groq",
    "ollama": "Ollama",
    "cohere": "Cohere",
    "mistral": "Mistral",
    "perplexity": "Perplexity",
    "replicate": "Replicate",
    "bedrock": "Bedrock",
}


def extract_short_provider_name(provider: str) -> str:
    """Extract a short provider name."""
    if not provider:
        return "LLM"
    return _PROVIDER_SHORT_NAMES.get(provider.lower(), provider.capitalize())


# =============================================================================
# TEMPLATE RESOLUTION
# =============================================================================

# Template variable pattern: {variable_name}
_VAR_PATTERN = re.compile(r"\{(\w+)\}")


def resolve_response_prefix_template(
    template: str,
    *,
    model: str = "",
    provider: str = "",
    thinking_level: str = "",
    agent_id: str = "",
    session_key: str = "",
    duration_ms: int = 0,
    token_count: int = 0,
    **extra: Any,
) -> str:
    """Resolve a response prefix template with actual values.

    Reference: resolveResponsePrefixTemplate() in response-prefix-template.ts

    Supported variables:
        {model}          → Short model name (e.g., "GPT-4o")
        {fullModel}      → Full model identifier
        {provider}       → Short provider name
        {thinkingLevel}  → Current thinking level
        {agentId}        → Agent identifier
        {sessionKey}     → Session key
        {durationMs}     → Response generation time in ms
        {durationSec}    → Response generation time in seconds
        {tokens}         → Token count
        {newline}        → Literal newline

    Examples:
        "{model}" → "GPT-4o"
        "🤖 {model} | {thinkingLevel}" → "🤖 GPT-4o | medium"
        "[{provider}/{model}]" → "[OpenAI/GPT-4o]"
    """
    if not template:
        return ""

    short_model = extract_short_model_name(model)
    short_provider = extract_short_provider_name(provider)

    variables: dict[str, str] = {
        "model": short_model,
        "fullmodel": model,
        "provider": short_provider,
        "thinkinglevel": thinking_level or "off",
        "agentid": agent_id or "main",
        "sessionkey": session_key or "",
        "durationms": str(duration_ms),
        "durationsec": f"{duration_ms / 1000:.1f}" if duration_ms else "0",
        "tokens": str(token_count),
        "newline": "\n",
        **{k.lower(): str(v) for k, v in extra.items()},
    }

    def _replace(match: re.Match[str]) -> str:
        var_name = match.group(1).lower()
        return variables.get(var_name, match.group(0))

    return _VAR_PATTERN.sub(_replace, template)
