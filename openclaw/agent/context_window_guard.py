"""
Context Window Guard
=====================

Validates context window size and blocks/warns for models with insufficient context.

Reference: agents/context-window-guard.ts

KEY DESIGN DECISIONS (from reference):
  - Hard minimum: 16K tokens. Models below this are BLOCKED (too small to be useful).
  - Warn below: 32K tokens. Models in 16K–32K range get a log warning.
  - Context window is resolved from multiple sources with precedence:
    1. modelsConfig (user override in configuration)
    2. model metadata (from LiteLLM / model registry)
    3. agentContextTokens (per-agent default)
    4. default (DEFAULT_CONTEXT_TOKENS = 200K)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

log = logging.getLogger("openclaw.agent.context_window_guard")


# =============================================================================
# CONSTANTS — Reference: context-window-guard.ts lines 3-4
# =============================================================================

CONTEXT_WINDOW_HARD_MIN_TOKENS = 16_000
CONTEXT_WINDOW_WARN_BELOW_TOKENS = 32_000

# Type alias for source of context window info
ContextWindowSource = Literal["model", "models_config", "agent_context_tokens", "default"]


# =============================================================================
# DATA CLASSES — Reference: context-window-guard.ts lines 6-11, 52-55
# =============================================================================

@dataclass
class ContextWindowInfo:
    """Information about the resolved context window.

    Reference: ContextWindowInfo type in context-window-guard.ts
    """
    tokens: int
    source: ContextWindowSource


@dataclass
class ContextWindowGuardResult:
    """Result of context window guard evaluation.

    Reference: ContextWindowGuardResult type in context-window-guard.ts
    """
    tokens: int
    source: ContextWindowSource
    should_warn: bool
    should_block: bool


# =============================================================================
# CORE FUNCTIONS — Reference: context-window-guard.ts lines 13-49
# =============================================================================

def _normalize_positive_int(value: Any) -> int | None:
    """Normalize a value to a positive integer, or return None.

    Reference: normalizePositiveInt() in context-window-guard.ts
    """
    if not isinstance(value, (int, float)):
        return None
    if not isinstance(value, float) or value == float("inf") or value != value:  # NaN check
        pass
    try:
        int_val = int(value)
        return int_val if int_val > 0 else None
    except (ValueError, OverflowError):
        return None


def resolve_context_window_info(
    *,
    cfg: dict[str, Any] | None = None,
    provider: str = "",
    model_id: str = "",
    model_context_window: int | None = None,
    default_tokens: int = 200_000,
) -> ContextWindowInfo:
    """Resolve context window info from multiple sources with precedence.

    Precedence:
      1. modelsConfig (user override in configuration file)
      2. model metadata (from model registry / LiteLLM)
      3. agentContextTokens (per-agent cap from config)
      4. default (DEFAULT_CONTEXT_TOKENS)

    Reference: resolveContextWindowInfo() in context-window-guard.ts
    """
    # 1. Check models config for user override
    from_models_config: int | None = None
    if cfg:
        providers = cfg.get("models", {}).get("providers", {})
        provider_entry = providers.get(provider, {})
        models = provider_entry.get("models", [])
        if isinstance(models, list):
            for m in models:
                if isinstance(m, dict) and m.get("id") == model_id:
                    from_models_config = _normalize_positive_int(m.get("contextWindow"))
                    break

    # 2. Check model metadata
    from_model = _normalize_positive_int(model_context_window)

    # Determine base info by precedence
    if from_models_config is not None:
        base_info = ContextWindowInfo(tokens=from_models_config, source="models_config")
    elif from_model is not None:
        base_info = ContextWindowInfo(tokens=from_model, source="model")
    else:
        base_info = ContextWindowInfo(tokens=int(default_tokens), source="default")

    # 3. Apply agentContextTokens cap
    if cfg:
        agent_cap = _normalize_positive_int(
            cfg.get("agents", {}).get("defaults", {}).get("contextTokens")
        )
        if agent_cap is not None and agent_cap < base_info.tokens:
            return ContextWindowInfo(tokens=agent_cap, source="agent_context_tokens")

    return base_info


# =============================================================================
# GUARD EVALUATION — Reference: context-window-guard.ts lines 57-74
# =============================================================================

def evaluate_context_window_guard(
    info: ContextWindowInfo,
    *,
    warn_below_tokens: int | None = None,
    hard_min_tokens: int | None = None,
) -> ContextWindowGuardResult:
    """Evaluate whether a model's context window is sufficient.

    Reference: evaluateContextWindowGuard() in context-window-guard.ts

    Args:
        info: The resolved context window info.
        warn_below_tokens: Threshold below which to warn (default: 32K).
        hard_min_tokens: Hard minimum below which to block (default: 16K).

    Returns:
        ContextWindowGuardResult with should_warn and should_block flags.
    """
    warn_below = max(1, int(warn_below_tokens or CONTEXT_WINDOW_WARN_BELOW_TOKENS))
    hard_min = max(1, int(hard_min_tokens or CONTEXT_WINDOW_HARD_MIN_TOKENS))
    tokens = max(0, int(info.tokens))

    return ContextWindowGuardResult(
        tokens=tokens,
        source=info.source,
        should_warn=tokens > 0 and tokens < warn_below,
        should_block=tokens > 0 and tokens < hard_min,
    )


def check_context_window(
    *,
    provider: str = "",
    model_id: str = "",
    model_context_window: int | None = None,
    cfg: dict[str, Any] | None = None,
    default_tokens: int = 200_000,
) -> ContextWindowGuardResult:
    """Convenience: resolve context window and evaluate guard in one call.

    Logs warnings/errors as appropriate.
    """
    info = resolve_context_window_info(
        cfg=cfg,
        provider=provider,
        model_id=model_id,
        model_context_window=model_context_window,
        default_tokens=default_tokens,
    )
    result = evaluate_context_window_guard(info)

    if result.should_block:
        log.error(
            "context_window_too_small",
            extra={
                "tokens": result.tokens,
                "source": result.source,
                "hard_min": CONTEXT_WINDOW_HARD_MIN_TOKENS,
                "model": model_id,
                "provider": provider,
            },
        )
    elif result.should_warn:
        log.warning(
            "context_window_small",
            extra={
                "tokens": result.tokens,
                "source": result.source,
                "warn_below": CONTEXT_WINDOW_WARN_BELOW_TOKENS,
                "model": model_id,
                "provider": provider,
            },
        )

    return result
