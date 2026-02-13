"""
Auth Profile System
====================

Supports multiple API keys per provider with rotation and cooldowns.

Reference: agents/model-auth.ts and agents/auth-profiles.ts

KEY DESIGN DECISIONS (from reference):
  - Multiple auth profiles per provider (e.g., two Anthropic keys)
  - Profiles can be of type: api_key, oauth, token, aws-sdk
  - Profile order resolution: explicit profile → preferred → config order → env fallback
  - Failed profiles enter cooldown to avoid repeated failures
  - Profiles are stored in auth-profiles.json alongside the agent directory
  - Environment variable fallback is always checked last
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

log = logging.getLogger("openclaw.agent.auth_profiles")


# =============================================================================
# TYPES — Reference: model-auth.ts lines 128-133
# =============================================================================

AuthMode = Literal["api-key", "oauth", "token", "aws-sdk"]


@dataclass
class AuthProfile:
    """A single auth profile for a provider.

    Reference: auth-profiles.ts profile type
    """
    id: str
    provider: str
    type: Literal["api_key", "oauth", "token"] = "api_key"
    api_key: str = ""
    # Cooldown tracking (not persisted)
    last_failure_ts: float = 0.0
    cooldown_seconds: float = 60.0


@dataclass
class ResolvedProviderAuth:
    """Result of resolving API key for a provider.

    Reference: ResolvedProviderAuth type in model-auth.ts
    """
    api_key: str | None = None
    profile_id: str | None = None
    source: str = ""
    mode: AuthMode = "api-key"


# =============================================================================
# ENVIRONMENT VARIABLE MAPPING — Reference: model-auth.ts lines 238-318
# =============================================================================

# Provider → environment variable name
ENV_API_KEY_MAP: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "google": "GEMINI_API_KEY",
    "groq": "GROQ_API_KEY",
    "xai": "XAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "cerebras": "CEREBRAS_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "together": "TOGETHER_API_KEY",
    "deepgram": "DEEPGRAM_API_KEY",
    "voyage": "VOYAGE_API_KEY",
    "litellm": "LITELLM_API_KEY",
    "ollama": "OLLAMA_API_KEY",
    "venice": "VENICE_API_KEY",
    "moonshot": "MOONSHOT_API_KEY",
    "minimax": "MINIMAX_API_KEY",
}

# Providers with OAuth fallback (check OAUTH_TOKEN first)
OAUTH_PROVIDERS: dict[str, str] = {
    "anthropic": "ANTHROPIC_OAUTH_TOKEN",
    "chutes": "CHUTES_OAUTH_TOKEN",
    "qwen-portal": "QWEN_OAUTH_TOKEN",
    "minimax-portal": "MINIMAX_OAUTH_TOKEN",
}


# =============================================================================
# AUTH PROFILE STORE — Reference: auth-profiles.ts
# =============================================================================

class AuthProfileStore:
    """Manages stored auth profiles for multiple providers.

    Reference: AuthProfileStore in auth-profiles.ts
    """

    def __init__(self, store_path: str | None = None) -> None:
        self._profiles: dict[str, AuthProfile] = {}
        self._store_path = store_path
        if store_path and os.path.isfile(store_path):
            self._load()

    def _load(self) -> None:
        """Load profiles from disk."""
        if not self._store_path:
            return
        try:
            with open(self._store_path) as f:
                data = json.load(f)
            profiles = data.get("profiles", {})
            for pid, pdata in profiles.items():
                if isinstance(pdata, dict):
                    self._profiles[pid] = AuthProfile(
                        id=pid,
                        provider=pdata.get("provider", ""),
                        type=pdata.get("type", "api_key"),
                        api_key=pdata.get("apiKey", ""),
                    )
        except (json.JSONDecodeError, OSError) as e:
            log.warning("auth_profile_load_error", extra={"error": str(e)})

    def save(self) -> None:
        """Save profiles to disk."""
        if not self._store_path:
            return
        data = {
            "profiles": {
                pid: {
                    "provider": p.provider,
                    "type": p.type,
                    "apiKey": p.api_key,
                }
                for pid, p in self._profiles.items()
            }
        }
        os.makedirs(os.path.dirname(self._store_path), exist_ok=True)
        with open(self._store_path, "w") as f:
            json.dump(data, f, indent=2)

    def add_profile(self, profile: AuthProfile) -> None:
        """Add or update a profile."""
        self._profiles[profile.id] = profile

    def remove_profile(self, profile_id: str) -> None:
        """Remove a profile."""
        self._profiles.pop(profile_id, None)

    def get_profile(self, profile_id: str) -> AuthProfile | None:
        """Get a profile by ID."""
        return self._profiles.get(profile_id)

    def list_profiles_for_provider(self, provider: str) -> list[str]:
        """List profile IDs for a given provider.

        Reference: listProfilesForProvider() in auth-profiles.ts
        """
        normalized = _normalize_provider_id(provider)
        return [
            pid for pid, p in self._profiles.items()
            if _normalize_provider_id(p.provider) == normalized
        ]

    def is_in_cooldown(self, profile_id: str) -> bool:
        """Check if a profile is in cooldown after a failure."""
        profile = self._profiles.get(profile_id)
        if not profile or profile.last_failure_ts == 0:
            return False
        elapsed = time.time() - profile.last_failure_ts
        return elapsed < profile.cooldown_seconds

    def mark_failed(self, profile_id: str) -> None:
        """Mark a profile as having failed (enters cooldown)."""
        profile = self._profiles.get(profile_id)
        if profile:
            profile.last_failure_ts = time.time()

    def clear_cooldown(self, profile_id: str) -> None:
        """Clear the cooldown for a profile."""
        profile = self._profiles.get(profile_id)
        if profile:
            profile.last_failure_ts = 0.0

    @property
    def profiles(self) -> dict[str, AuthProfile]:
        return self._profiles


# =============================================================================
# PROVIDER NORMALIZATION — Reference: model-selection.ts
# =============================================================================

def _normalize_provider_id(provider: str) -> str:
    """Normalize a provider ID (lowercase, stripped).

    Reference: normalizeProviderId() in model-selection.ts
    """
    return provider.strip().lower().replace("_", "-")


# =============================================================================
# API KEY RESOLUTION — Reference: model-auth.ts lines 135-233
# =============================================================================

def resolve_env_api_key(provider: str) -> ResolvedProviderAuth | None:
    """Resolve API key from environment variables.

    Reference: resolveEnvApiKey() in model-auth.ts lines 238-318
    """
    normalized = _normalize_provider_id(provider)

    # Check OAuth token first for providers that support it
    oauth_env = OAUTH_PROVIDERS.get(normalized)
    if oauth_env:
        value = os.environ.get(oauth_env, "").strip()
        if value:
            return ResolvedProviderAuth(
                api_key=value,
                source=f"env: {oauth_env}",
                mode="oauth",
            )

    # Standard API key env var
    env_var = ENV_API_KEY_MAP.get(normalized)
    if env_var:
        value = os.environ.get(env_var, "").strip()
        if value:
            return ResolvedProviderAuth(
                api_key=value,
                source=f"env: {env_var}",
                mode="api-key",
            )

    return None


def resolve_auth_profile_order(
    *,
    store: AuthProfileStore,
    provider: str,
    preferred_profile: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> list[str]:
    """Resolve the order to try auth profiles for a provider.

    Reference: resolveAuthProfileOrder() in auth-profiles.ts

    Order:
      1. Preferred profile (if specified and not in cooldown)
      2. All other profiles for this provider (not in cooldown)
    """
    all_profiles = store.list_profiles_for_provider(provider)
    order: list[str] = []

    # Preferred profile first
    if preferred_profile and preferred_profile in all_profiles:
        if not store.is_in_cooldown(preferred_profile):
            order.append(preferred_profile)

    # Remaining profiles
    for pid in all_profiles:
        if pid not in order and not store.is_in_cooldown(pid):
            order.append(pid)

    return order


def resolve_api_key_for_provider(
    *,
    provider: str,
    cfg: dict[str, Any] | None = None,
    profile_id: str | None = None,
    preferred_profile: str | None = None,
    store: AuthProfileStore | None = None,
) -> ResolvedProviderAuth:
    """Resolve the API key for a provider through the full resolution chain.

    Reference: resolveApiKeyForProvider() in model-auth.ts lines 135-233

    Resolution order:
      1. Explicit profile_id
      2. Profile order (preferred → config → all)
      3. Environment variables
      4. Custom key in config
      5. Error

    Raises ValueError if no key can be resolved.
    """
    # 1. Explicit profile
    if profile_id and store:
        profile = store.get_profile(profile_id)
        if profile and profile.api_key:
            mode: AuthMode = "api-key"
            if profile.type == "oauth":
                mode = "oauth"
            elif profile.type == "token":
                mode = "token"
            return ResolvedProviderAuth(
                api_key=profile.api_key,
                profile_id=profile_id,
                source=f"profile:{profile_id}",
                mode=mode,
            )
        raise ValueError(f'No credentials found for profile "{profile_id}".')

    # 2. Profile order
    if store:
        order = resolve_auth_profile_order(
            store=store,
            provider=provider,
            preferred_profile=preferred_profile,
            cfg=cfg,
        )
        for candidate in order:
            profile = store.get_profile(candidate)
            if profile and profile.api_key:
                mode_resolved: AuthMode = "api-key"
                if profile.type == "oauth":
                    mode_resolved = "oauth"
                elif profile.type == "token":
                    mode_resolved = "token"
                return ResolvedProviderAuth(
                    api_key=profile.api_key,
                    profile_id=candidate,
                    source=f"profile:{candidate}",
                    mode=mode_resolved,
                )

    # 3. Environment variables
    env_result = resolve_env_api_key(provider)
    if env_result and env_result.api_key:
        return env_result

    # 4. Custom key in config
    if cfg:
        providers = cfg.get("models", {}).get("providers", {})
        provider_entry = providers.get(provider, {})
        custom_key = provider_entry.get("apiKey", "").strip()
        if custom_key:
            return ResolvedProviderAuth(
                api_key=custom_key,
                source="models.json",
                mode="api-key",
            )

    # 5. No key found
    raise ValueError(f'No API key found for provider "{provider}".')


# =============================================================================
# CONVENIENCE
# =============================================================================

def ensure_auth_profile_store(agent_dir: str | None = None) -> AuthProfileStore:
    """Get or create the auth profile store.

    Reference: ensureAuthProfileStore() in auth-profiles.ts
    """
    if agent_dir:
        store_path = os.path.join(agent_dir, "auth-profiles.json")
    else:
        # Use user home config directory
        config_dir = os.path.join(Path.home(), ".openclaw")
        store_path = os.path.join(config_dir, "auth-profiles.json")

    return AuthProfileStore(store_path)


def resolve_model_auth_mode(
    provider: str | None = None,
    cfg: dict[str, Any] | None = None,
    store: AuthProfileStore | None = None,
) -> str | None:
    """Determine the auth mode for a provider.

    Reference: resolveModelAuthMode() in model-auth.ts lines 320-374
    """
    if not provider:
        return None

    resolved = provider.strip()
    auth_store = store or AuthProfileStore()

    profiles = auth_store.list_profiles_for_provider(resolved)
    if profiles:
        types = {
            auth_store.get_profile(pid).type  # type: ignore[union-attr]
            for pid in profiles
            if auth_store.get_profile(pid)
        }
        if len(types) >= 2:
            return "mixed"
        if "oauth" in types:
            return "oauth"
        if "token" in types:
            return "token"
        if "api_key" in types:
            return "api-key"

    # Check env
    env_key = resolve_env_api_key(resolved)
    if env_key and env_key.api_key:
        return "oauth" if "OAUTH_TOKEN" in env_key.source else "api-key"

    return "unknown"
