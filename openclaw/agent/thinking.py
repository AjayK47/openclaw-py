"""Extended thinking / reasoning modes.

Reference:
  - src/auto-reply/thinking.ts          → ThinkLevel enum, normalizeThinkLevel
  - src/agents/pi-embedded-runner/utils.ts → mapThinkingLevel
  - src/agents/pi-embedded-helpers/thinking.ts → pickFallbackThinkingLevel

Provides thinking-level management for LLM calls that support
extended reasoning (e.g., Anthropic Claude with thinking, OpenAI o1/o3).
"""

from __future__ import annotations

import enum
import logging
import re
from typing import Any

log = logging.getLogger(__name__)


# =============================================================================
# THINK LEVEL ENUM
# =============================================================================

class ThinkLevel(str, enum.Enum):
    """Thinking/reasoning intensity levels.

    Reference: ThinkLevel from thinking.ts
    Maps to provider-specific budget_tokens or reasoning_effort.
    """
    OFF = "off"
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


# Human-readable labels
THINK_LEVEL_LABELS: dict[ThinkLevel, str] = {
    ThinkLevel.OFF: "Off",
    ThinkLevel.MINIMAL: "Minimal",
    ThinkLevel.LOW: "Low",
    ThinkLevel.MEDIUM: "Medium",
    ThinkLevel.HIGH: "High",
    ThinkLevel.XHIGH: "Maximum",
}

# Ordered from lowest to highest
THINK_LEVELS_ORDERED: list[ThinkLevel] = [
    ThinkLevel.OFF,
    ThinkLevel.MINIMAL,
    ThinkLevel.LOW,
    ThinkLevel.MEDIUM,
    ThinkLevel.HIGH,
    ThinkLevel.XHIGH,
]


# =============================================================================
# NORMALIZATION
# =============================================================================

_ALIASES: dict[str, ThinkLevel] = {
    "off": ThinkLevel.OFF,
    "none": ThinkLevel.OFF,
    "no": ThinkLevel.OFF,
    "false": ThinkLevel.OFF,
    "0": ThinkLevel.OFF,
    "minimal": ThinkLevel.MINIMAL,
    "min": ThinkLevel.MINIMAL,
    "1": ThinkLevel.MINIMAL,
    "low": ThinkLevel.LOW,
    "lite": ThinkLevel.LOW,
    "2": ThinkLevel.LOW,
    "medium": ThinkLevel.MEDIUM,
    "med": ThinkLevel.MEDIUM,
    "default": ThinkLevel.MEDIUM,
    "3": ThinkLevel.MEDIUM,
    "high": ThinkLevel.HIGH,
    "hi": ThinkLevel.HIGH,
    "4": ThinkLevel.HIGH,
    "xhigh": ThinkLevel.XHIGH,
    "max": ThinkLevel.XHIGH,
    "maximum": ThinkLevel.XHIGH,
    "5": ThinkLevel.XHIGH,
    "true": ThinkLevel.MEDIUM,
    "yes": ThinkLevel.MEDIUM,
    "on": ThinkLevel.MEDIUM,
}


def normalize_think_level(value: str | ThinkLevel | None, default: ThinkLevel = ThinkLevel.OFF) -> ThinkLevel:
    """Normalize a string/enum to a ThinkLevel.

    Reference: normalizeThinkLevel() in thinking.ts
    """
    if value is None:
        return default
    if isinstance(value, ThinkLevel):
        return value
    key = str(value).strip().lower()
    return _ALIASES.get(key, default)


# =============================================================================
# BUDGET TOKEN MAPPING
# =============================================================================

# Provider-specific mapping of ThinkLevel → budget_tokens
# These are approximate values; providers may handle them differently.

_ANTHROPIC_BUDGET: dict[ThinkLevel, int] = {
    ThinkLevel.OFF: 0,
    ThinkLevel.MINIMAL: 1024,
    ThinkLevel.LOW: 4096,
    ThinkLevel.MEDIUM: 10240,
    ThinkLevel.HIGH: 25600,
    ThinkLevel.XHIGH: 65536,
}

_OPENAI_REASONING_EFFORT: dict[ThinkLevel, str] = {
    ThinkLevel.OFF: "none",
    ThinkLevel.MINIMAL: "low",
    ThinkLevel.LOW: "low",
    ThinkLevel.MEDIUM: "medium",
    ThinkLevel.HIGH: "high",
    ThinkLevel.XHIGH: "high",
}


def map_thinking_params(
    level: ThinkLevel,
    provider: str,
    model: str,
) -> dict[str, Any]:
    """Map a ThinkLevel to provider-specific LLM parameters.

    Reference: mapThinkingLevel() in utils.ts

    Returns a dict of extra kwargs to pass to the LLM call.
    """
    if level == ThinkLevel.OFF:
        return {}

    provider_lower = provider.lower() if provider else ""
    model_lower = model.lower() if model else ""

    # Anthropic Claude with extended thinking
    if "anthropic" in provider_lower or "claude" in model_lower:
        budget = _ANTHROPIC_BUDGET.get(level, 10240)
        if budget > 0:
            return {
                "thinking": {"type": "enabled", "budget_tokens": budget},
            }
        return {}

    # OpenAI o1/o3 reasoning models
    if any(m in model_lower for m in ("o1", "o3", "o4")):
        effort = _OPENAI_REASONING_EFFORT.get(level, "medium")
        return {"reasoning_effort": effort}

    # DeepSeek reasoning
    if "deepseek" in model_lower and "reasoner" in model_lower:
        return {"enable_thinking": True}

    # Other providers — no special handling
    log.debug("thinking_not_supported", extra={"provider": provider, "model": model, "level": level.value})
    return {}


# =============================================================================
# FALLBACK LOGIC
# =============================================================================

def pick_fallback_think_level(
    error_message: str,
    attempted: set[ThinkLevel],
) -> ThinkLevel | None:
    """Pick a fallback thinking level when the current one is unsupported.

    Reference: pickFallbackThinkingLevel() in thinking.ts

    Returns None if no fallback is available (all levels tried or error
    is not about thinking level).
    """
    # Check if the error is about thinking level
    msg_lower = error_message.lower()
    is_thinking_error = any(term in msg_lower for term in [
        "thinking",
        "budget_tokens",
        "reasoning_effort",
        "extended thinking",
        "reasoning",
        "enable_thinking",
    ])

    if not is_thinking_error:
        return None

    # Try levels in descending order, skipping attempted ones
    for level in reversed(THINK_LEVELS_ORDERED):
        if level not in attempted and level != ThinkLevel.OFF:
            return level

    # Last resort: try OFF
    if ThinkLevel.OFF not in attempted:
        return ThinkLevel.OFF

    return None


# =============================================================================
# CAPABILITY DETECTION
# =============================================================================

def supports_thinking(provider: str, model: str) -> bool:
    """Check if a provider/model combination supports extended thinking.

    Reference: Used in run.ts to decide whether to pass thinking params.
    """
    provider_lower = provider.lower() if provider else ""
    model_lower = model.lower() if model else ""

    # Anthropic Claude 3.5+ supports thinking
    if "anthropic" in provider_lower or "claude" in model_lower:
        # Claude 3.5 Sonnet, Claude 3 Opus, Claude 4, etc.
        if any(v in model_lower for v in ("3.5", "3-5", "opus", "4", "sonnet-2")):
            return True

    # OpenAI o-series
    if any(m in model_lower for m in ("o1", "o3", "o4")):
        return True

    # DeepSeek Reasoner
    if "deepseek" in model_lower and "reasoner" in model_lower:
        return True

    return False
