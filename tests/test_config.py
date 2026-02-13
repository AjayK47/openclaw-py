"""
Tests for the configuration system.

These tests verify that:
1. Default config values are correct
2. Config validation works (rejects bad values)
3. Config serialization/deserialization works
4. Environment variable overrides work

WHY TEST CONFIG FIRST?
Config is the foundation — every other module depends on it.
If config is broken, EVERYTHING is broken.
Testing it first gives us confidence to build on top of it.
"""

import json
import pytest
from openclaw.config.schema import (
    OpenClawConfig,
    GatewayConfig,
    AgentConfig,
    ChannelsConfig,
)


class TestDefaultConfig:
    """Test that default configuration values are sensible."""

    def test_default_gateway_port(self, default_config: OpenClawConfig):
        """Gateway should default to port 18789 (matching OpenClaw)."""
        assert default_config.gateway.port == 18789

    def test_default_gateway_host(self, default_config: OpenClawConfig):
        """Gateway should default to localhost (safe default)."""
        assert default_config.gateway.host == "127.0.0.1"

    def test_default_agent_model(self, default_config: OpenClawConfig):
        """Agent should default to Claude Sonnet."""
        assert "anthropic" in default_config.agent.model
        assert "claude" in default_config.agent.model

    def test_default_temperature(self, default_config: OpenClawConfig):
        """Temperature should default to 0 (deterministic)."""
        assert default_config.agent.temperature == 0.0

    def test_channels_disabled_by_default(self, default_config: OpenClawConfig):
        """All channels should be disabled by default (opt-in)."""
        assert default_config.channels.telegram.enabled is False
        assert default_config.channels.discord.enabled is False
        assert default_config.channels.slack.enabled is False
        assert default_config.channels.whatsapp.enabled is False
        assert default_config.channels.signal.enabled is False


class TestConfigValidation:
    """Test that config validation catches bad values."""

    def test_port_must_be_positive(self):
        """Port 0 or negative should be rejected."""
        with pytest.raises(Exception):
            GatewayConfig(port=0)

    def test_port_max_65535(self):
        """Port above 65535 should be rejected."""
        with pytest.raises(Exception):
            GatewayConfig(port=99999)

    def test_valid_port(self):
        """A valid port should work fine."""
        config = GatewayConfig(port=8080)
        assert config.port == 8080

    def test_temperature_range(self):
        """Temperature must be between 0 and 2."""
        with pytest.raises(Exception):
            AgentConfig(temperature=-1.0)
        with pytest.raises(Exception):
            AgentConfig(temperature=3.0)

    def test_valid_temperature(self):
        """Temperature 0.7 is a common valid value."""
        config = AgentConfig(temperature=0.7)
        assert config.temperature == 0.7


class TestConfigSerialization:
    """Test that config can be converted to/from JSON."""

    def test_roundtrip_json(self, default_config: OpenClawConfig):
        """Config should survive a JSON round-trip."""
        # Serialize to JSON
        json_str = default_config.model_dump_json()
        # Parse back
        data = json.loads(json_str)
        restored = OpenClawConfig.model_validate(data)
        # Should match
        assert restored.gateway.port == default_config.gateway.port
        assert restored.agent.model == default_config.agent.model

    def test_partial_config(self):
        """Config should accept partial data and fill in defaults."""
        # Only specify what we want to change
        config = OpenClawConfig.model_validate({"gateway": {"port": 9999}})
        assert config.gateway.port == 9999
        # Everything else should be defaults
        assert config.gateway.host == "127.0.0.1"
        assert config.agent.model == "anthropic/claude-opus-4-6"

    def test_extra_fields_preserved(self):
        """Unknown fields should not cause errors (forward compatibility)."""
        config = OpenClawConfig.model_validate({
            "gateway": {"port": 18789},
            "future_feature": {"enabled": True},
        })
        assert config.gateway.port == 18789


class TestConfigPaths:
    """Test path resolution."""

    def test_config_dir_default(self):
        """Default config dir should be under home directory."""
        from openclaw.config.paths import get_config_dir
        config_dir = get_config_dir()
        assert ".openclaw-py" in str(config_dir)

    def test_sessions_dir(self):
        """Sessions dir should be under config dir."""
        from openclaw.config.paths import get_sessions_dir, get_config_dir
        sessions = get_sessions_dir()
        assert str(sessions).startswith(str(get_config_dir()))
        assert "sessions" in str(sessions)
