"""
Model Failover: Retry with fallback models on failure
======================================================

When an LLM call fails (rate limit, auth error, timeout), the failover
system automatically tries alternative models.

HOW IT WORKS (from studying reference-repo/src/agents/model-fallback.ts):

1. Try primary model (e.g., anthropic/claude-opus-4-6)
2. If fails with retryable error → classify the error:
   - auth_error → mark profile as failed, try next
   - rate_limit → put in cooldown, try next
   - timeout → treat as potential rate limit
   - billing → user message, no retry
   - format → non-retryable format error
   - context_overflow → compact and retry (handled elsewhere)
3. Try fallback models in configured order
4. Return result from first successful model

Fallback chain example:
    anthropic/claude-opus-4-6 → anthropic/claude-sonnet-4-5 → openai/gpt-4o

Reference:
    reference-repo/src/agents/model-fallback.ts   → runWithModelFallback()
    reference-repo/src/agents/pi-embedded-helpers/errors.ts → classifyFailoverReason()
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, TypeVar

from openclaw.agent.models import LLMProvider, ModelRef, parse_model_ref
from openclaw.infra import get_logger

log = get_logger("agent/failover")

T = TypeVar("T")


# =============================================================================
# TYPE DEFINITIONS — from reference pi-embedded-helpers/types.ts
# =============================================================================

FailoverReason = Literal[
    "auth", "format", "rate_limit", "billing", "timeout", "unknown"
]


# =============================================================================
# ERROR PATTERN DEFINITIONS — from reference pi-embedded-helpers/errors.ts
# =============================================================================

# Rate limit patterns — reference ERROR_PATTERNS.rateLimit
_RATE_LIMIT_PATTERNS: list[re.Pattern[str] | str] = [
    re.compile(r"rate[_ ]limit|too many requests|429", re.IGNORECASE),
    "exceeded your current quota",
    "resource has been exhausted",
    "quota exceeded",
    "resource_exhausted",
    "usage limit",
]

# Overloaded patterns — reference ERROR_PATTERNS.overloaded
_OVERLOADED_PATTERNS: list[re.Pattern[str] | str] = [
    re.compile(r'overloaded_error|"type"\s*:\s*"overloaded_error"', re.IGNORECASE),
    "overloaded",
]

# Timeout patterns — reference ERROR_PATTERNS.timeout
_TIMEOUT_PATTERNS: list[re.Pattern[str] | str] = [
    "timeout",
    "timed out",
    "deadline exceeded",
    "context deadline exceeded",
]

# Billing patterns — reference ERROR_PATTERNS.billing
_BILLING_PATTERNS: list[re.Pattern[str] | str] = [
    re.compile(
        r"""["']?(?:status|code)["']?\s*[:=]\s*402\b|\bhttp\s*402\b|\berror(?:\s+code)?\s*[:=]?\s*402\b|\b(?:got|returned|received)\s+(?:a\s+)?402\b|^\s*402\s+payment""",
        re.IGNORECASE,
    ),
    "payment required",
    "insufficient credits",
    "credit balance",
    "plans & billing",
    "insufficient balance",
]

# Auth patterns — reference ERROR_PATTERNS.auth
_AUTH_PATTERNS: list[re.Pattern[str] | str] = [
    re.compile(r"invalid[_ ]?api[_ ]?key", re.IGNORECASE),
    "incorrect api key",
    "invalid token",
    "authentication",
    "re-authenticate",
    "oauth token refresh failed",
    "unauthorized",
    "forbidden",
    "access denied",
    "expired",
    "token has expired",
    re.compile(r"\b401\b"),
    re.compile(r"\b403\b"),
    "no credentials found",
    "no api key found",
]

# Format patterns — reference ERROR_PATTERNS.format
_FORMAT_PATTERNS: list[re.Pattern[str] | str] = [
    "string should match pattern",
    "tool_use.id",
    "tool_use_id",
    "messages.1.content.1.tool_use.id",
    "invalid request format",
]

# Transient HTTP error codes — reference TRANSIENT_HTTP_ERROR_CODES
_TRANSIENT_HTTP_ERROR_CODES = {500, 502, 503, 521, 522, 523, 524, 529}

# Image error patterns — excluded from failover (reference)
_IMAGE_DIMENSION_ERROR_RE = re.compile(
    r"image dimensions exceed max allowed size for many-image requests:\s*(\d+)\s*pixels",
    re.IGNORECASE,
)
_IMAGE_SIZE_ERROR_RE = re.compile(
    r"image exceeds\s*(\d+(?:\.\d+)?)\s*mb",
    re.IGNORECASE,
)

# Leading HTTP status code extraction — reference HTTP_STATUS_CODE_PREFIX_RE
_HTTP_STATUS_CODE_PREFIX_RE = re.compile(r"^(?:http\s*)?(\d{3})(?:\s+([\s\S]+))?$", re.IGNORECASE)


# =============================================================================
# CONTEXT OVERFLOW DETECTION — from reference pi-embedded-helpers/errors.ts
# =============================================================================

def is_context_overflow_error(error_message: str | None) -> bool:
    """Check if an error is a context window overflow.

    Reference: isContextOverflowError() in pi-embedded-helpers/errors.ts
    Uses 8 specific patterns from the reference.
    """
    if not error_message:
        return False
    lower = error_message.lower()

    has_request_size_exceeds = "request size exceeds" in lower
    has_context_window = (
        "context window" in lower
        or "context length" in lower
        or "maximum context length" in lower
    )

    return (
        "request_too_large" in lower
        or "request exceeds the maximum size" in lower
        or "context length exceeded" in lower
        or "maximum context length" in lower
        or "prompt is too long" in lower
        or "exceeds model context window" in lower
        or (has_request_size_exceeds and has_context_window)
        or "context overflow:" in lower
        or ("413" in lower and "too large" in lower)
    )


_CONTEXT_OVERFLOW_HINT_RE = re.compile(
    r"context.*overflow|context window.*(too (?:large|long)|exceed|over|limit|max(?:imum)?|requested|sent|tokens)"
    r"|(?:prompt|request).*(too (?:large|long)|exceed|over|limit|max(?:imum)?)",
    re.IGNORECASE,
)
_CONTEXT_WINDOW_TOO_SMALL_RE = re.compile(
    r"context window.*(too small|minimum is)",
    re.IGNORECASE,
)


def is_likely_context_overflow_error(error_message: str | None) -> bool:
    """Check if an error is likely a context overflow (broader than is_context_overflow_error).

    Reference: isLikelyContextOverflowError() in pi-embedded-helpers/errors.ts
    """
    if not error_message:
        return False
    if _CONTEXT_WINDOW_TOO_SMALL_RE.search(error_message):
        return False
    # Rate limit errors can match the broad pattern; exclude them
    if is_rate_limit_error_message(error_message):
        return False
    if is_context_overflow_error(error_message):
        return True
    return bool(_CONTEXT_OVERFLOW_HINT_RE.search(error_message))


# =============================================================================
# ERROR CLASSIFICATION HELPERS
# =============================================================================

def _matches_patterns(raw: str, patterns: list[re.Pattern[str] | str]) -> bool:
    """Check if a string matches any of the given patterns.

    Reference: matchesErrorPatterns() in pi-embedded-helpers/errors.ts
    """
    if not raw:
        return False
    value = raw.lower()
    for pattern in patterns:
        if isinstance(pattern, re.Pattern):
            if pattern.search(value):
                return True
        else:
            if pattern in value:
                return True
    return False


def is_rate_limit_error_message(raw: str) -> bool:
    """Reference: isRateLimitErrorMessage()"""
    return _matches_patterns(raw, _RATE_LIMIT_PATTERNS)


def is_overloaded_error_message(raw: str) -> bool:
    """Reference: isOverloadedErrorMessage()"""
    return _matches_patterns(raw, _OVERLOADED_PATTERNS)


def is_timeout_error_message(raw: str) -> bool:
    """Reference: isTimeoutErrorMessage()"""
    return _matches_patterns(raw, _TIMEOUT_PATTERNS)


def is_billing_error_message(raw: str) -> bool:
    """Reference: isBillingErrorMessage()"""
    return _matches_patterns(raw, _BILLING_PATTERNS)


def is_auth_error_message(raw: str) -> bool:
    """Reference: isAuthErrorMessage()"""
    return _matches_patterns(raw, _AUTH_PATTERNS)


def _is_image_dimension_error(raw: str) -> bool:
    """Reference: isImageDimensionErrorMessage()"""
    if not raw:
        return False
    lower = raw.lower()
    if "image dimensions exceed max allowed size" not in lower:
        return False
    return bool(_IMAGE_DIMENSION_ERROR_RE.search(raw))


def _is_image_size_error(raw: str) -> bool:
    """Reference: isImageSizeError()"""
    if not raw:
        return False
    lower = raw.lower()
    if "image exceeds" not in lower or "mb" not in lower:
        return False
    return bool(_IMAGE_SIZE_ERROR_RE.search(raw))


def _is_cloud_code_assist_format_error(raw: str) -> bool:
    """Reference: isCloudCodeAssistFormatError()"""
    return not _is_image_dimension_error(raw) and _matches_patterns(raw, _FORMAT_PATTERNS)


def _extract_leading_http_status(raw: str) -> tuple[int, str] | None:
    """Extract a leading HTTP status code from a string.

    Reference: extractLeadingHttpStatus() in pi-embedded-helpers/errors.ts
    """
    match = _HTTP_STATUS_CODE_PREFIX_RE.match(raw)
    if not match:
        return None
    try:
        code = int(match.group(1))
    except (ValueError, TypeError):
        return None
    rest = (match.group(2) or "").strip()
    return code, rest


def _is_transient_http_error(raw: str) -> bool:
    """Reference: isTransientHttpError()"""
    trimmed = raw.strip()
    if not trimmed:
        return False
    result = _extract_leading_http_status(trimmed)
    if result is None:
        return False
    code, _ = result
    return code in _TRANSIENT_HTTP_ERROR_CODES


# =============================================================================
# MAIN CLASSIFICATION — from reference classifyFailoverReason()
# =============================================================================

def classify_failover_reason(error_message: str) -> FailoverReason | None:
    """Classify an error message into a failover reason.

    Reference: classifyFailoverReason() in pi-embedded-helpers/errors.ts

    Returns None if the error should NOT trigger failover (e.g., image errors).
    """
    # Image errors are explicitly excluded from failover
    if _is_image_dimension_error(error_message):
        return None
    if _is_image_size_error(error_message):
        return None
    # Transient HTTP errors (5xx) are retryable as timeout
    if _is_transient_http_error(error_message):
        return "timeout"
    if is_rate_limit_error_message(error_message):
        return "rate_limit"
    if is_overloaded_error_message(error_message):
        return "rate_limit"
    if _is_cloud_code_assist_format_error(error_message):
        return "format"
    if is_billing_error_message(error_message):
        return "billing"
    if is_timeout_error_message(error_message):
        return "timeout"
    if is_auth_error_message(error_message):
        return "auth"
    return None


def is_failover_error_message(raw: str) -> bool:
    """Check if an error message should trigger failover.

    Reference: isFailoverErrorMessage() in pi-embedded-helpers/errors.ts
    """
    return classify_failover_reason(raw) is not None


def is_retryable_reason(reason: FailoverReason | None) -> bool:
    """Check if a failover reason is retryable with a fallback model.

    Reference: In model-fallback.ts, billing/format are NOT retried.
    """
    return reason in ("rate_limit", "auth", "timeout", "unknown")


# =============================================================================
# DATA CLASSES
# =============================================================================

@dataclass
class FallbackAttempt:
    """Record of one attempt in the fallback chain.

    Reference: FallbackAttempt type in model-fallback.ts
    """
    provider: str
    model: str
    error: str
    reason: FailoverReason | None = "unknown"
    status: int | None = None
    duration_ms: int = 0


@dataclass
class FallbackResult:
    """Result of running with model fallback.

    Reference: return type of runWithModelFallback()
    """
    result: Any = None
    provider: str = ""
    model: str = ""
    attempts: list[FallbackAttempt] = field(default_factory=list)
    success: bool = False


class AllModelsFailedError(RuntimeError):
    """Raised when all model candidates fail during fallback.

    Reference: The reference throws `Error("All models failed ...")`.
    """

    def __init__(self, attempts: list[FallbackAttempt]) -> None:
        self.attempts = attempts
        reasons = ", ".join(
            f"{a.provider}/{a.model}({a.reason})" for a in attempts
        )
        super().__init__(f"All models failed ({len(attempts)} attempt(s)): {reasons}")


# =============================================================================
# FALLBACK RESOLUTION
# =============================================================================

def resolve_fallback_candidates(
    primary: ModelRef,
    fallback_models: list[str] | None = None,
) -> list[ModelRef]:
    """Build the ordered list of fallback model candidates.

    Reference: resolveFallbackCandidates() in model-fallback.ts

    Returns: [primary, fallback1, fallback2, ...]
    """
    candidates = [primary]

    fallbacks = fallback_models or []
    for raw in fallbacks:
        ref = parse_model_ref(raw)
        if ref and ref.key != primary.key:
            # Deduplicate
            if not any(c.key == ref.key for c in candidates):
                candidates.append(ref)

    return candidates


# =============================================================================
# RUN WITH FALLBACK — the main API
# =============================================================================

async def run_with_model_fallback(
    *,
    llm: LLMProvider,
    primary_model: str,
    fallback_models: list[str] | None = None,
    run_fn: Callable[[str, str], Any],
    on_error: Callable[[FallbackAttempt], None] | None = None,
    max_retries_per_model: int = 1,
) -> FallbackResult:
    """Run a function with automatic model fallback on failure.

    Reference: runWithModelFallback() in model-fallback.ts

    Args:
        llm: The LLM provider (used for resolving models)
        primary_model: Primary model string (e.g., "anthropic/claude-opus-4-6")
        fallback_models: List of fallback model strings
        run_fn: Async function(provider, model) → result. Gets called with each candidate.
        on_error: Optional callback when an attempt fails
        max_retries_per_model: Max retries per individual model (for transient errors)

    Returns:
        FallbackResult with the successful result

    Raises:
        AllModelsFailedError: When all model candidates fail (matches reference behavior)
    """
    primary_ref = parse_model_ref(primary_model) or ModelRef("anthropic", "claude-opus-4-6")
    candidates = resolve_fallback_candidates(primary_ref, fallback_models)

    all_attempts: list[FallbackAttempt] = []

    for candidate in candidates:
        for retry in range(max_retries_per_model):
            started = time.time()
            try:
                run_result = await run_fn(candidate.provider, candidate.model)
                return FallbackResult(
                    result=run_result,
                    provider=candidate.provider,
                    model=candidate.model,
                    attempts=all_attempts,
                    success=True,
                )

            except Exception as e:
                duration_ms = int((time.time() - started) * 1000)
                error_msg = str(e)
                reason = classify_failover_reason(error_msg)

                attempt = FallbackAttempt(
                    provider=candidate.provider,
                    model=candidate.model,
                    error=error_msg,
                    reason=reason,
                    duration_ms=duration_ms,
                )
                all_attempts.append(attempt)

                if on_error:
                    on_error(attempt)

                log.warn(
                    "model_attempt_failed",
                    provider=candidate.provider,
                    model=candidate.model,
                    reason=reason,
                    error=error_msg[:200],
                    attempt=retry + 1,
                    max_retries=max_retries_per_model,
                )

                if not is_retryable_reason(reason):
                    # Non-retryable error (billing, format) — skip to next model
                    break

                if retry < max_retries_per_model - 1:
                    # Wait before retrying same model
                    await asyncio.sleep(1.0 * (retry + 1))

    # All candidates exhausted — raise an error (matches reference behavior)
    log.error(
        "all_models_failed",
        attempts=len(all_attempts),
        candidates=[c.key for c in candidates],
    )
    raise AllModelsFailedError(all_attempts)


# =============================================================================
# CONVENIENCE WRAPPER
# =============================================================================

async def call_with_fallback(
    llm: LLMProvider,
    messages: list[dict[str, Any]],
    *,
    primary_model: str,
    fallback_models: list[str] | None = None,
    tools: list[dict[str, Any]] | None = None,
    max_tokens: int = 16384,
    temperature: float = 0.0,
    stream: bool = False,
) -> FallbackResult:
    """Call LLM with automatic model fallback.

    Convenience wrapper around run_with_model_fallback for simple LLM calls.
    """

    async def _run(provider: str, model: str) -> Any:
        model_str = f"{provider}/{model}"
        return await llm.complete(
            messages,
            model=model_str,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
            stream=stream,
        )

    return await run_with_model_fallback(
        llm=llm,
        primary_model=primary_model,
        fallback_models=fallback_models,
        run_fn=_run,
    )
