"""Provider usage / billing tracking.

Reference: Tracks LLM provider usage (tokens, cost, calls) per session and globally.

Provides:
  - Per-session token/cost accumulation
  - Per-provider aggregate stats
  - Cost estimation from token counts
  - Export as JSON for dashboards / alerting
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

# Rough cost-per-million-tokens for popular models (input/output).
# Used as fallback when the LLM response doesn't include cost info.
MODEL_COST_TABLE: dict[str, tuple[float, float]] = {
    # (input_per_million, output_per_million)
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4-turbo": (10.00, 30.00),
    "gpt-3.5-turbo": (0.50, 1.50),
    "claude-3-opus": (15.00, 75.00),
    "claude-3-sonnet": (3.00, 15.00),
    "claude-3-haiku": (0.25, 1.25),
    "claude-3.5-sonnet": (3.00, 15.00),
    "gemini-1.5-pro": (3.50, 10.50),
    "gemini-1.5-flash": (0.075, 0.30),
}


@dataclass
class UsageRecord:
    """A single LLM usage event."""
    timestamp: float = field(default_factory=time.time)
    session_key: str = ""
    provider: str = ""
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    tool_calls: int = 0


@dataclass
class AggregateStats:
    """Aggregate statistics for a provider or session."""
    total_calls: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    total_latency_ms: float = 0.0
    total_tool_calls: int = 0
    first_call: float = 0.0
    last_call: float = 0.0


class BillingTracker:
    """Tracks LLM provider usage and costs.

    Thread-safe singleton that accumulates usage records per session
    and per provider, with cost estimation.
    """

    def __init__(self) -> None:
        self._records: list[UsageRecord] = []
        self._by_session: dict[str, AggregateStats] = defaultdict(AggregateStats)
        self._by_provider: dict[str, AggregateStats] = defaultdict(AggregateStats)
        self._by_model: dict[str, AggregateStats] = defaultdict(AggregateStats)
        self._total = AggregateStats()

    def record(
        self,
        *,
        session_key: str = "",
        provider: str = "",
        model: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
        total_tokens: int = 0,
        cost_usd: float = 0.0,
        latency_ms: float = 0.0,
        tool_calls: int = 0,
    ) -> UsageRecord:
        """Record a new usage event."""
        if total_tokens == 0:
            total_tokens = input_tokens + output_tokens

        # Estimate cost if not provided
        if cost_usd == 0.0 and model:
            cost_usd = estimate_cost(model, input_tokens, output_tokens)

        rec = UsageRecord(
            session_key=session_key,
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            tool_calls=tool_calls,
        )
        self._records.append(rec)

        # Update aggregates
        for key, store in [
            (session_key, self._by_session),
            (provider, self._by_provider),
            (model, self._by_model),
        ]:
            if key:
                stats = store[key]
                _accumulate(stats, rec)

        _accumulate(self._total, rec)
        return rec

    def get_session_stats(self, session_key: str) -> AggregateStats:
        """Get aggregate stats for a session."""
        return self._by_session.get(session_key, AggregateStats())

    def get_provider_stats(self, provider: str) -> AggregateStats:
        """Get aggregate stats for a provider."""
        return self._by_provider.get(provider, AggregateStats())

    def get_model_stats(self, model: str) -> AggregateStats:
        """Get aggregate stats for a model."""
        return self._by_model.get(model, AggregateStats())

    @property
    def total(self) -> AggregateStats:
        return self._total

    @property
    def record_count(self) -> int:
        return len(self._records)

    def get_recent(self, count: int = 50) -> list[UsageRecord]:
        """Get the most recent N usage records."""
        return list(reversed(self._records[-count:]))

    def summary(self) -> dict[str, Any]:
        """Export summary for dashboards."""
        return {
            "total_calls": self._total.total_calls,
            "total_tokens": self._total.total_tokens,
            "total_cost_usd": round(self._total.total_cost_usd, 6),
            "by_provider": {
                k: _stats_dict(v) for k, v in self._by_provider.items()
            },
            "by_model": {
                k: _stats_dict(v) for k, v in self._by_model.items()
            },
            "sessions_tracked": len(self._by_session),
        }

    def reset(self) -> None:
        """Clear all records."""
        self._records.clear()
        self._by_session.clear()
        self._by_provider.clear()
        self._by_model.clear()
        self._total = AggregateStats()


def _accumulate(stats: AggregateStats, rec: UsageRecord) -> None:
    stats.total_calls += 1
    stats.total_input_tokens += rec.input_tokens
    stats.total_output_tokens += rec.output_tokens
    stats.total_tokens += rec.total_tokens
    stats.total_cost_usd += rec.cost_usd
    stats.total_latency_ms += rec.latency_ms
    stats.total_tool_calls += rec.tool_calls
    if stats.first_call == 0.0:
        stats.first_call = rec.timestamp
    stats.last_call = rec.timestamp


def _stats_dict(stats: AggregateStats) -> dict[str, Any]:
    return {
        "calls": stats.total_calls,
        "tokens": stats.total_tokens,
        "cost_usd": round(stats.total_cost_usd, 6),
        "input_tokens": stats.total_input_tokens,
        "output_tokens": stats.total_output_tokens,
    }


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """Estimate cost in USD from token counts."""
    model_lower = model.lower()
    for key, (inp_cost, out_cost) in MODEL_COST_TABLE.items():
        if key in model_lower:
            return (
                (input_tokens / 1_000_000) * inp_cost
                + (output_tokens / 1_000_000) * out_cost
            )
    # Unknown model — rough estimate
    return (input_tokens + output_tokens) / 1_000_000 * 5.0


# ── Singleton ──────────────────────────────────────────────
_billing_tracker: BillingTracker | None = None


def get_billing_tracker() -> BillingTracker:
    global _billing_tracker
    if _billing_tracker is None:
        _billing_tracker = BillingTracker()
    return _billing_tracker


def reset_billing_tracker() -> None:
    global _billing_tracker
    _billing_tracker = None
