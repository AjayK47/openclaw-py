"""Comprehensive tests for the 5 Missing Reference Patterns.

Tests cover:
  1. Tool Result Truncation (tool_result_truncation.py)
  2. Context Window Guard (context_window_guard.py)
  3. Usage Accumulator (usage_accumulator.py)
  4. Auth Profile System (auth_profiles.py)
  5. Command Queue / Lane Serialization (process/command_queue.py)
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time

import pytest


# =============================================================================
# SECTION 1: TOOL RESULT TRUNCATION
# =============================================================================

from openclaw.agent.tool_result_truncation import (
    truncate_tool_result_text,
    calculate_max_tool_result_chars,
    truncate_oversized_tool_results_in_messages,
    is_oversized_tool_result,
    session_likely_has_oversized_tool_results,
    HARD_MAX_TOOL_RESULT_CHARS,
    MIN_KEEP_CHARS,
    TRUNCATION_SUFFIX,
    MAX_TOOL_RESULT_CONTEXT_SHARE,
)


class TestTruncateToolResultText:
    """Test the truncateToolResultText() equivalent."""

    def test_short_text_unchanged(self):
        text = "Hello world"
        assert truncate_tool_result_text(text, 100) == text

    def test_truncates_long_text(self):
        text = "x" * 10_000
        result = truncate_tool_result_text(text, 5_000)
        assert len(result) <= 5_000 + len(TRUNCATION_SUFFIX)
        assert TRUNCATION_SUFFIX in result

    def test_preserves_minimum_chars(self):
        text = "x" * 50_000
        result = truncate_tool_result_text(text, 100)
        # Should keep at least MIN_KEEP_CHARS
        assert len(result) >= MIN_KEEP_CHARS

    def test_breaks_at_newline_boundary(self):
        # Create text with newlines, truncation should prefer newline boundary
        lines = ["line " + str(i) for i in range(100)]
        text = "\n".join(lines)
        result = truncate_tool_result_text(text, 200)
        assert TRUNCATION_SUFFIX in result
        # Should end at a newline, not mid-word
        truncated_part = result.replace(TRUNCATION_SUFFIX, "")
        assert truncated_part.endswith("\n") or truncated_part[-1].isdigit()

    def test_equal_length_unchanged(self):
        text = "x" * 100
        assert truncate_tool_result_text(text, 100) == text

    def test_empty_string(self):
        assert truncate_tool_result_text("", 100) == ""


class TestCalculateMaxToolResultChars:
    """Test the calculateMaxToolResultChars() equivalent."""

    def test_200k_context(self):
        result = calculate_max_tool_result_chars(200_000)
        expected = int(200_000 * MAX_TOOL_RESULT_CONTEXT_SHARE * 4)
        assert result == min(expected, HARD_MAX_TOOL_RESULT_CHARS)

    def test_small_context(self):
        result = calculate_max_tool_result_chars(16_000)
        expected = int(16_000 * MAX_TOOL_RESULT_CONTEXT_SHARE * 4)
        assert result == expected

    def test_very_large_context_capped(self):
        # 2M tokens → should be capped at HARD_MAX
        result = calculate_max_tool_result_chars(2_000_000)
        assert result == HARD_MAX_TOOL_RESULT_CHARS

    def test_zero_context(self):
        assert calculate_max_tool_result_chars(0) == 0


class TestTruncateOversizedToolResultsInMessages:
    """Test in-memory message truncation."""

    def test_no_tool_messages_unchanged(self):
        messages = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "world"},
        ]
        result, count = truncate_oversized_tool_results_in_messages(messages, 200_000)
        assert count == 0
        assert result == messages

    def test_small_tool_result_unchanged(self):
        messages = [
            {"role": "tool", "tool_call_id": "1", "content": "small result"},
        ]
        result, count = truncate_oversized_tool_results_in_messages(messages, 200_000)
        assert count == 0

    def test_oversized_tool_result_truncated(self):
        # With 16K context: max_chars = 16_000 * 0.3 * 4 = 19_200
        big_content = "x" * 50_000
        messages = [
            {"role": "tool", "tool_call_id": "1", "content": big_content},
        ]
        result, count = truncate_oversized_tool_results_in_messages(messages, 16_000)
        assert count == 1
        assert len(result[0]["content"]) < len(big_content)
        assert TRUNCATION_SUFFIX in result[0]["content"]

    def test_mixed_messages(self):
        big = "x" * 50_000
        messages = [
            {"role": "user", "content": "hello"},
            {"role": "tool", "tool_call_id": "1", "content": big},
            {"role": "assistant", "content": "ok"},
            {"role": "tool", "tool_call_id": "2", "content": "small"},
        ]
        result, count = truncate_oversized_tool_results_in_messages(messages, 16_000)
        assert count == 1
        assert result[0]["content"] == "hello"  # unchanged
        assert result[2]["content"] == "ok"  # unchanged
        assert result[3]["content"] == "small"  # unchanged

    def test_does_not_mutate_original(self):
        big = "x" * 50_000
        messages = [{"role": "tool", "tool_call_id": "1", "content": big}]
        original_content = messages[0]["content"]
        result, _ = truncate_oversized_tool_results_in_messages(messages, 16_000)
        assert messages[0]["content"] == original_content  # not mutated


class TestIsOversizedToolResult:
    """Test is_oversized_tool_result()."""

    def test_small_tool_result(self):
        msg = {"role": "tool", "content": "small"}
        assert is_oversized_tool_result(msg, 200_000) is False

    def test_oversized_tool_result(self):
        msg = {"role": "tool", "content": "x" * 50_000}
        assert is_oversized_tool_result(msg, 16_000) is True

    def test_non_tool_message(self):
        msg = {"role": "user", "content": "x" * 999_999}
        assert is_oversized_tool_result(msg, 16_000) is False


class TestSessionLikelyHasOversized:
    """Test sessionLikelyHasOversizedToolResults()."""

    def test_no_oversized(self):
        messages = [
            {"role": "tool", "content": "small"},
            {"role": "user", "content": "big" * 999_999},  # user not checked
        ]
        assert session_likely_has_oversized_tool_results(messages, 200_000) is False

    def test_has_oversized(self):
        messages = [
            {"role": "tool", "content": "x" * 50_000},
        ]
        assert session_likely_has_oversized_tool_results(messages, 16_000) is True


# =============================================================================
# SECTION 2: CONTEXT WINDOW GUARD
# =============================================================================

from openclaw.agent.context_window_guard import (
    resolve_context_window_info,
    evaluate_context_window_guard,
    check_context_window,
    ContextWindowInfo,
    ContextWindowGuardResult,
    CONTEXT_WINDOW_HARD_MIN_TOKENS,
    CONTEXT_WINDOW_WARN_BELOW_TOKENS,
)


class TestResolveContextWindowInfo:
    """Test resolveContextWindowInfo() equivalent."""

    def test_default_fallback(self):
        info = resolve_context_window_info(default_tokens=200_000)
        assert info.tokens == 200_000
        assert info.source == "default"

    def test_model_context_window(self):
        info = resolve_context_window_info(model_context_window=128_000)
        assert info.tokens == 128_000
        assert info.source == "model"

    def test_models_config_override(self):
        cfg = {
            "models": {
                "providers": {
                    "anthropic": {
                        "models": [
                            {"id": "claude-sonnet-4", "contextWindow": 100_000}
                        ]
                    }
                }
            }
        }
        info = resolve_context_window_info(
            cfg=cfg, provider="anthropic", model_id="claude-sonnet-4",
            model_context_window=200_000,
        )
        assert info.tokens == 100_000
        assert info.source == "models_config"

    def test_agent_context_tokens_cap(self):
        cfg = {
            "agents": {
                "defaults": {
                    "contextTokens": 50_000,
                }
            }
        }
        info = resolve_context_window_info(
            cfg=cfg, model_context_window=200_000,
        )
        assert info.tokens == 50_000
        assert info.source == "agent_context_tokens"

    def test_agent_cap_not_applied_when_larger(self):
        cfg = {
            "agents": {
                "defaults": {
                    "contextTokens": 500_000,
                }
            }
        }
        info = resolve_context_window_info(
            cfg=cfg, model_context_window=200_000,
        )
        assert info.tokens == 200_000
        assert info.source == "model"


class TestEvaluateContextWindowGuard:
    """Test evaluateContextWindowGuard() equivalent."""

    def test_normal_context_window(self):
        info = ContextWindowInfo(tokens=200_000, source="model")
        result = evaluate_context_window_guard(info)
        assert result.should_warn is False
        assert result.should_block is False

    def test_small_context_warns(self):
        info = ContextWindowInfo(tokens=20_000, source="model")
        result = evaluate_context_window_guard(info)
        assert result.should_warn is True
        assert result.should_block is False

    def test_tiny_context_blocks(self):
        info = ContextWindowInfo(tokens=8_000, source="model")
        result = evaluate_context_window_guard(info)
        assert result.should_warn is True
        assert result.should_block is True

    def test_exactly_at_hard_min(self):
        info = ContextWindowInfo(tokens=CONTEXT_WINDOW_HARD_MIN_TOKENS, source="model")
        result = evaluate_context_window_guard(info)
        assert result.should_block is False

    def test_just_below_hard_min(self):
        info = ContextWindowInfo(tokens=CONTEXT_WINDOW_HARD_MIN_TOKENS - 1, source="model")
        result = evaluate_context_window_guard(info)
        assert result.should_block is True

    def test_custom_thresholds(self):
        info = ContextWindowInfo(tokens=10_000, source="model")
        result = evaluate_context_window_guard(
            info, warn_below_tokens=15_000, hard_min_tokens=5_000,
        )
        assert result.should_warn is True
        assert result.should_block is False

    def test_zero_tokens(self):
        info = ContextWindowInfo(tokens=0, source="default")
        result = evaluate_context_window_guard(info)
        assert result.should_warn is False
        assert result.should_block is False


class TestCheckContextWindow:
    """Test the convenience check_context_window()."""

    def test_normal_model(self):
        result = check_context_window(
            model_id="gpt-4o", model_context_window=128_000,
        )
        assert result.should_block is False
        assert result.should_warn is False

    def test_tiny_model_blocked(self):
        result = check_context_window(
            model_id="tiny-model", model_context_window=4_000,
        )
        assert result.should_block is True


# =============================================================================
# SECTION 3: USAGE ACCUMULATOR
# =============================================================================

from openclaw.agent.usage_accumulator import UsageAccumulator


class TestUsageAccumulator:
    """Test UsageAccumulator with last-call cache tracking."""

    def test_empty_accumulator(self):
        acc = UsageAccumulator()
        assert acc.to_normalized_usage() is None

    def test_single_call_merge(self):
        acc = UsageAccumulator()
        acc.merge({"input": 100, "output": 50, "cache_read": 80, "cache_write": 10})
        assert acc.input == 100
        assert acc.output == 50
        assert acc.cache_read == 80
        assert acc.cache_write == 10
        assert acc.last_input == 100
        assert acc.last_cache_read == 80
        assert acc.last_cache_write == 10

    def test_multi_call_accumulation(self):
        """The key test: verify last-call fields track only the LAST call."""
        acc = UsageAccumulator()

        # First LLM call
        acc.merge({"input": 100, "output": 50, "cache_read": 80, "cache_write": 10})
        # Second LLM call (after tool execution)
        acc.merge({"input": 120, "output": 30, "cache_read": 160, "cache_write": 0})
        # Third LLM call
        acc.merge({"input": 140, "output": 25, "cache_read": 300, "cache_write": 0})

        # Accumulated totals
        assert acc.input == 360  # 100 + 120 + 140
        assert acc.output == 105  # 50 + 30 + 25
        assert acc.cache_read == 540  # 80 + 160 + 300

        # LAST call fields (only from third call)
        assert acc.last_input == 140
        assert acc.last_cache_read == 300
        assert acc.last_cache_write == 0

    def test_normalized_usage_uses_last_call(self):
        """Verify toNormalizedUsage uses last-call fields, not accumulated."""
        acc = UsageAccumulator()
        acc.merge({"input": 100, "output": 50, "cache_read": 80, "cache_write": 10})
        acc.merge({"input": 120, "output": 30, "cache_read": 160, "cache_write": 0})

        normalized = acc.to_normalized_usage()
        assert normalized is not None
        # Input should be LAST call's input (120), not accumulated (220)
        assert normalized["input"] == 120
        # Output should be ACCUMULATED (80 total generated text)
        assert normalized["output"] == 80
        # Cache read should be LAST call (160), not accumulated (240)
        assert normalized["cache_read"] == 160
        # Total: lastInput + lastCacheRead + lastCacheWrite + accumulatedOutput
        assert normalized["total"] == 120 + 160 + 0 + 80

    def test_merge_none(self):
        acc = UsageAccumulator()
        acc.merge(None)
        assert acc.to_normalized_usage() is None

    def test_merge_empty(self):
        acc = UsageAccumulator()
        acc.merge({})
        assert acc.to_normalized_usage() is None

    def test_merge_with_openai_key_names(self):
        acc = UsageAccumulator()
        acc.merge({"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150})
        assert acc.input == 100
        assert acc.output == 50
        assert acc.total == 150

    def test_accumulated_usage(self):
        acc = UsageAccumulator()
        acc.merge({"input": 100, "output": 50})
        acc.merge({"input": 120, "output": 30})
        result = acc.to_accumulated_usage()
        assert result["input"] == 220
        assert result["output"] == 80


# =============================================================================
# SECTION 4: AUTH PROFILE SYSTEM
# =============================================================================

from openclaw.agent.auth_profiles import (
    AuthProfile,
    AuthProfileStore,
    ResolvedProviderAuth,
    resolve_env_api_key,
    resolve_api_key_for_provider,
    resolve_auth_profile_order,
    resolve_model_auth_mode,
    ensure_auth_profile_store,
)


class TestAuthProfileStore:
    """Test the AuthProfileStore."""

    @pytest.fixture
    def store(self):
        return AuthProfileStore()

    def test_add_and_get_profile(self, store):
        profile = AuthProfile(id="test-1", provider="anthropic", api_key="sk-test")
        store.add_profile(profile)
        assert store.get_profile("test-1") is profile
        assert store.get_profile("test-1").api_key == "sk-test"

    def test_remove_profile(self, store):
        profile = AuthProfile(id="test-2", provider="openai", api_key="sk-test2")
        store.add_profile(profile)
        store.remove_profile("test-2")
        assert store.get_profile("test-2") is None

    def test_list_profiles_for_provider(self, store):
        store.add_profile(AuthProfile(id="ant-1", provider="anthropic", api_key="k1"))
        store.add_profile(AuthProfile(id="ant-2", provider="anthropic", api_key="k2"))
        store.add_profile(AuthProfile(id="oai-1", provider="openai", api_key="k3"))

        ant_profiles = store.list_profiles_for_provider("anthropic")
        assert len(ant_profiles) == 2
        assert "ant-1" in ant_profiles
        assert "ant-2" in ant_profiles
        assert "oai-1" not in ant_profiles

    def test_cooldown(self, store):
        profile = AuthProfile(id="cd-1", provider="anthropic", api_key="k", cooldown_seconds=1.0)
        store.add_profile(profile)
        assert store.is_in_cooldown("cd-1") is False

        store.mark_failed("cd-1")
        assert store.is_in_cooldown("cd-1") is True

        store.clear_cooldown("cd-1")
        assert store.is_in_cooldown("cd-1") is False

    def test_persistence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = os.path.join(tmpdir, "auth-profiles.json")

            # Save
            store = AuthProfileStore(store_path)
            store.add_profile(AuthProfile(id="p1", provider="anthropic", api_key="key1"))
            store.save()

            # Load
            store2 = AuthProfileStore(store_path)
            profile = store2.get_profile("p1")
            assert profile is not None
            assert profile.api_key == "key1"
            assert profile.provider == "anthropic"

    def test_nonexistent_profile(self, store):
        assert store.get_profile("nope") is None
        assert store.is_in_cooldown("nope") is False


class TestResolveEnvApiKey:
    """Test environment-variable based API key resolution."""

    def test_resolve_with_env_set(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-123")
        result = resolve_env_api_key("openai")
        assert result is not None
        assert result.api_key == "sk-test-123"
        assert "OPENAI_API_KEY" in result.source

    def test_resolve_no_env(self, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        result = resolve_env_api_key("openai")
        assert result is None

    def test_resolve_anthropic_oauth_priority(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_OAUTH_TOKEN", "oauth-token")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "api-key")
        result = resolve_env_api_key("anthropic")
        assert result is not None
        assert result.api_key == "oauth-token"
        assert result.mode == "oauth"

    def test_resolve_anthropic_api_key_fallback(self, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_OAUTH_TOKEN", raising=False)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "api-key")
        result = resolve_env_api_key("anthropic")
        assert result is not None
        assert result.api_key == "api-key"
        assert result.mode == "api-key"


class TestResolveAuthProfileOrder:
    """Test auth profile ordering."""

    def test_preferred_first(self):
        store = AuthProfileStore()
        store.add_profile(AuthProfile(id="a", provider="anthropic", api_key="k1"))
        store.add_profile(AuthProfile(id="b", provider="anthropic", api_key="k2"))
        store.add_profile(AuthProfile(id="c", provider="anthropic", api_key="k3"))

        order = resolve_auth_profile_order(
            store=store, provider="anthropic", preferred_profile="c",
        )
        assert order[0] == "c"
        assert len(order) == 3

    def test_skips_cooldown_profiles(self):
        store = AuthProfileStore()
        store.add_profile(AuthProfile(id="a", provider="anthropic", api_key="k1"))
        store.add_profile(AuthProfile(id="b", provider="anthropic", api_key="k2"))
        store.mark_failed("a")

        order = resolve_auth_profile_order(store=store, provider="anthropic")
        assert "a" not in order
        assert "b" in order


class TestResolveApiKeyForProvider:
    """Test the full resolution chain."""

    def test_resolve_from_profile(self):
        store = AuthProfileStore()
        store.add_profile(AuthProfile(id="my-key", provider="openai", api_key="sk-prof"))

        result = resolve_api_key_for_provider(
            provider="openai", profile_id="my-key", store=store,
        )
        assert result.api_key == "sk-prof"
        assert result.source == "profile:my-key"

    def test_resolve_from_env(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-env-key")
        result = resolve_api_key_for_provider(provider="openai")
        assert result.api_key == "sk-env-key"

    def test_no_key_raises(self, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        with pytest.raises(ValueError, match="No API key found"):
            resolve_api_key_for_provider(provider="openai")

    def test_invalid_profile_raises(self):
        store = AuthProfileStore()
        with pytest.raises(ValueError, match="No credentials found"):
            resolve_api_key_for_provider(
                provider="openai", profile_id="nonexistent", store=store,
            )


# =============================================================================
# SECTION 5: COMMAND QUEUE / LANE SERIALIZATION
# =============================================================================

from openclaw.process.command_queue import (
    CommandQueue,
    CommandLane,
    get_command_queue,
)


class TestCommandLane:
    """Test lane name helpers."""

    def test_session_lane(self):
        assert CommandLane.session("abc") == "session:abc"

    def test_auth_probe_lane(self):
        assert CommandLane.auth_probe("anthropic") == "auth-probe:anthropic"

    def test_constants(self):
        assert CommandLane.MAIN == "main"
        assert CommandLane.CRON == "cron"


class TestCommandQueue:
    """Test the CommandQueue."""

    @pytest.fixture
    def queue(self):
        q = CommandQueue()
        yield q
        q.reset_for_tests()

    @pytest.mark.asyncio
    async def test_basic_enqueue(self, queue):
        async def simple_task():
            return 42
        result = await queue.enqueue(simple_task)
        assert result == 42

    @pytest.mark.asyncio
    async def test_enqueue_in_lane(self, queue):
        async def task():
            return "hello"
        result = await queue.enqueue_in_lane("custom-lane", task)
        assert result == "hello"

    @pytest.mark.asyncio
    async def test_serialization_within_lane(self, queue):
        """Tasks in the same lane should execute one at a time."""
        execution_order = []

        async def task(name: str, delay: float = 0.05):
            execution_order.append(f"start:{name}")
            await asyncio.sleep(delay)
            execution_order.append(f"end:{name}")
            return name

        # Enqueue two tasks in the SAME lane
        results = await asyncio.gather(
            queue.enqueue_in_lane("test-lane", lambda: task("A")),
            queue.enqueue_in_lane("test-lane", lambda: task("B")),
        )

        # Both should complete
        assert set(results) == {"A", "B"}
        # Tasks should NOT overlap (serialized)
        assert execution_order.index("end:A") < execution_order.index("start:B") or \
               execution_order.index("end:B") < execution_order.index("start:A")

    @pytest.mark.asyncio
    async def test_different_lanes_parallel(self, queue):
        """Tasks in different lanes CAN run concurrently."""
        start_times: dict[str, float] = {}

        async def task(name: str):
            start_times[name] = time.time()
            await asyncio.sleep(0.1)
            return name

        results = await asyncio.gather(
            queue.enqueue_in_lane("lane-1", lambda: task("A")),
            queue.enqueue_in_lane("lane-2", lambda: task("B")),
        )

        assert set(results) == {"A", "B"}
        # Start times should be close (parallel)
        time_diff = abs(start_times["A"] - start_times["B"])
        assert time_diff < 0.05  # within 50ms

    @pytest.mark.asyncio
    async def test_error_propagation(self, queue):
        async def failing_task():
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            await queue.enqueue(failing_task)

    @pytest.mark.asyncio
    async def test_error_doesnt_block_lane(self, queue):
        """An error in one task should not block subsequent tasks."""
        async def failing():
            raise RuntimeError("fail")

        async def succeeding():
            return "ok"

        try:
            await queue.enqueue_in_lane("test", failing)
        except RuntimeError:
            pass

        result = await queue.enqueue_in_lane("test", succeeding)
        assert result == "ok"

    def test_queue_size(self, queue):
        assert queue.get_queue_size("test") == 0
        assert queue.get_total_queue_size() == 0

    def test_active_task_count(self, queue):
        assert queue.get_active_task_count() == 0

    @pytest.mark.asyncio
    async def test_clear_lane(self, queue):
        removed = queue.clear_lane("empty-lane")
        assert removed == 0

    def test_set_lane_concurrency(self, queue):
        queue.set_lane_concurrency("custom", 5)
        state = queue._get_lane_state("custom")
        assert state.max_concurrent == 5

    def test_set_lane_concurrency_min_1(self, queue):
        queue.set_lane_concurrency("custom", 0)
        state = queue._get_lane_state("custom")
        assert state.max_concurrent == 1

    @pytest.mark.asyncio
    async def test_wait_for_active_tasks_empty(self, queue):
        result = await queue.wait_for_active_tasks(timeout_ms=100)
        assert result is True

    def test_reset_for_tests(self, queue):
        queue._get_lane_state("test")
        assert len(queue._lanes) > 0
        queue.reset_for_tests()
        assert len(queue._lanes) == 0


class TestGlobalCommandQueue:
    """Test the module-level singleton."""

    def test_get_returns_same_instance(self):
        q1 = get_command_queue()
        q2 = get_command_queue()
        assert q1 is q2


# =============================================================================
# SECTION 6: INTEGRATION — AgentMeta with UsageAccumulator
# =============================================================================

class TestAgentMetaUsageAccumulator:
    """Verify AgentMeta includes a UsageAccumulator."""

    def test_meta_has_usage_accumulator(self):
        from openclaw.agent.runtime import AgentMeta
        meta = AgentMeta()
        assert hasattr(meta, "usage_accumulator")
        assert isinstance(meta.usage_accumulator, UsageAccumulator)

    def test_meta_usage_accumulator_works(self):
        from openclaw.agent.runtime import AgentMeta
        meta = AgentMeta()
        meta.usage_accumulator.merge({"input": 100, "output": 50})
        normalized = meta.usage_accumulator.to_normalized_usage()
        assert normalized is not None
        assert normalized["input"] == 100
        assert normalized["output"] == 50
