"""
Shared test fixtures for all tests.

WHAT ARE FIXTURES?
In pytest, a "fixture" is a reusable piece of setup code.
Instead of writing the same setup in every test, you define it once
here and pytest injects it automatically.

Example:
    # Without fixtures — repeated setup:
    def test_config():
        config = OpenClawConfig()  # repeated in every test
        assert config.gateway.port == 18789

    # With fixtures — setup happens once:
    def test_config(default_config):
        assert default_config.gateway.port == 18789

The `default_config` fixture is defined below, and pytest
automatically passes it to any test that asks for it.
"""

import pytest
from openclaw.config.schema import OpenClawConfig


@pytest.fixture
def default_config() -> OpenClawConfig:
    """Create a default OpenClaw config for testing."""
    return OpenClawConfig()


@pytest.fixture
def custom_config() -> OpenClawConfig:
    """Create a custom config with non-default values for testing."""
    return OpenClawConfig(
        gateway={"port": 9999, "host": "0.0.0.0"},
        agent={"model": "openai/gpt-4o", "temperature": 0.7},
    )
