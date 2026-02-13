"""
Usage Accumulator
==================

Accurately tracks LLM token usage across multi-round tool interactions.

Reference: run.ts lines 77-156 (UsageAccumulator type and functions)

KEY PROBLEM (from reference):
  When the agent does N tool rounds, each LLM call reports cacheRead ≈ context_size.
  If we naively SUM cacheRead across all rounds, we get N × context_size, which
  inflates the reported usage far beyond the actual context size.

SOLUTION (from reference):
  Track "last call" cache fields separately. For the final usage report, use the
  LAST call's input/cacheRead/cacheWrite (which reflects the actual context size)
  but keep accumulated output (total generated text this turn).
"""

from __future__ import annotations

from dataclasses import dataclass, field


# =============================================================================
# USAGE ACCUMULATOR — Reference: run.ts lines 77-156
# =============================================================================

@dataclass
class UsageAccumulator:
    """Tracks LLM token usage with last-call cache awareness.

    Reference: UsageAccumulator type in run.ts lines 77-87
    """
    # Accumulated totals (across all tool rounds)
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    total: int = 0

    # Last API call fields (NOT accumulated — replaced each call)
    # Used for accurate context-size reporting.
    last_cache_read: int = 0
    last_cache_write: int = 0
    last_input: int = 0

    def merge(self, usage: dict[str, int] | None) -> None:
        """Merge a single LLM call's usage into the accumulator.

        Reference: mergeUsageIntoAccumulator() in run.ts lines 108-128
        """
        if not usage or not _has_usage_values(usage):
            return

        u_input = usage.get("input", 0) or usage.get("prompt_tokens", 0) or 0
        u_output = usage.get("output", 0) or usage.get("completion_tokens", 0) or 0
        u_cache_read = usage.get("cache_read", 0) or usage.get("cache_read_input_tokens", 0) or 0
        u_cache_write = usage.get("cache_write", 0) or usage.get("cache_creation_input_tokens", 0) or 0
        u_total = usage.get("total", 0) or usage.get("total_tokens", 0) or 0

        # Accumulate
        self.input += u_input
        self.output += u_output
        self.cache_read += u_cache_read
        self.cache_write += u_cache_write
        self.total += u_total or (u_input + u_output + u_cache_read + u_cache_write)

        # Track the most recent API call's cache fields for accurate context-size reporting.
        # Accumulated cache totals inflate context size when there are multiple tool-call
        # round-trips, since each call reports cacheRead ≈ current_context_size.
        self.last_cache_read = u_cache_read
        self.last_cache_write = u_cache_write
        self.last_input = u_input

    def to_normalized_usage(self) -> dict[str, int] | None:
        """Convert to normalized usage dict using last-call cache fields.

        Reference: toNormalizedUsage() in run.ts lines 130-156

        Uses the LAST API call's cache fields for context-size calculation.
        The accumulated cacheRead/cacheWrite inflate context size because each
        tool-call round-trip reports cacheRead ≈ current_context_size, and summing
        N calls gives N × context_size.

        We use lastInput/lastCacheRead/lastCacheWrite (from the most recent API call)
        for cache-related fields, but keep accumulated output (total generated text).
        """
        has_usage = (
            self.input > 0
            or self.output > 0
            or self.cache_read > 0
            or self.cache_write > 0
            or self.total > 0
        )
        if not has_usage:
            return None

        last_prompt_tokens = self.last_input + self.last_cache_read + self.last_cache_write

        result: dict[str, int] = {}
        if self.last_input:
            result["input"] = self.last_input
        if self.output:
            result["output"] = self.output
        if self.last_cache_read:
            result["cache_read"] = self.last_cache_read
        if self.last_cache_write:
            result["cache_write"] = self.last_cache_write

        total = last_prompt_tokens + self.output
        if total:
            result["total"] = total

        return result or None

    def to_accumulated_usage(self) -> dict[str, int]:
        """Convert to simple accumulated usage dict (legacy behavior).

        Use this when you want the raw accumulated totals rather than the
        last-call-aware normalized version.
        """
        result: dict[str, int] = {}
        if self.input:
            result["input"] = self.input
        if self.output:
            result["output"] = self.output
        if self.cache_read:
            result["cache_read"] = self.cache_read
        if self.cache_write:
            result["cache_write"] = self.cache_write
        if self.total:
            result["total"] = self.total
        return result


# =============================================================================
# HELPER — Reference: run.ts lines 100-106
# =============================================================================

def _has_usage_values(usage: dict[str, int] | None) -> bool:
    """Check if usage dict has any positive finite values.

    Reference: hasUsageValues() in run.ts
    """
    if not usage:
        return False
    check_keys = [
        "input", "output", "cache_read", "cache_write", "total",
        "prompt_tokens", "completion_tokens", "total_tokens",
        "cache_read_input_tokens", "cache_creation_input_tokens",
    ]
    return any(
        isinstance(usage.get(k), (int, float))
        and usage[k] > 0
        for k in check_keys
    )
