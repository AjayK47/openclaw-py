"""
Wizard: Onboarding Flow
=========================

The main onboarding wizard that guides first-time users through setup.

Steps:
1. Welcome & risk acknowledgement
2. Config snapshot — check for existing config
3. Flow selection — QuickStart vs Advanced
4. Model provider selection (Anthropic / OpenAI / Gemini / Ollama)
5. API key setup
6. Default model selection
7. Gateway configuration (port, bind mode)
8. Channel setup (Telegram, Discord, Slack, etc.)
9. Workspace setup
10. Finalization — save config, health check, next steps

Reference:
    reference-repo/src/wizard/onboarding.ts
    reference-repo/src/wizard/onboarding.gateway-config.ts
    reference-repo/src/wizard/onboarding.finalize.ts
    reference-repo/src/commands/onboard.ts
"""

from __future__ import annotations

from typing import Any

from openclaw.wizard.session import WizardSession
from openclaw.wizard.types import WizardCancelledError, WizardStepOption


# =============================================================================
# MODEL CATALOG
# =============================================================================

MODEL_CATALOG: dict[str, list[dict[str, str]]] = {
    "anthropic": [
        {"value": "anthropic/claude-opus-4-6", "label": "Claude Opus 4.6 (best quality)"},
        {"value": "anthropic/claude-sonnet-4-20250514", "label": "Claude Sonnet 4 (balanced)"},
        {"value": "anthropic/claude-3.5-haiku-20241022", "label": "Claude 3.5 Haiku (fast)"},
    ],
    "openai": [
        {"value": "openai/gpt-4o", "label": "GPT-4o (best quality)"},
        {"value": "openai/gpt-4o-mini", "label": "GPT-4o Mini (balanced)"},
        {"value": "openai/o1-mini", "label": "o1-mini (reasoning)"},
    ],
    "google": [
        {"value": "google/gemini-2.0-flash", "label": "Gemini 2.0 Flash (fast)"},
        {"value": "google/gemini-1.5-pro", "label": "Gemini 1.5 Pro (balanced)"},
    ],
    "ollama": [
        {"value": "ollama/llama3.1", "label": "Llama 3.1 (local)"},
        {"value": "ollama/mistral", "label": "Mistral (local)"},
        {"value": "ollama/codellama", "label": "Code Llama (local, code)"},
    ],
}

PROVIDER_LABELS: dict[str, str] = {
    "anthropic": "Anthropic (Claude)",
    "openai": "OpenAI (GPT)",
    "google": "Google (Gemini)",
    "ollama": "Ollama (Local)",
}

PROVIDER_KEY_NAMES: dict[str, str] = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "google": "GOOGLE_API_KEY",
}

CHANNEL_OPTIONS = [
    {"value": "telegram", "label": "Telegram", "hint": "Requires a Bot token from @BotFather"},
    {"value": "discord", "label": "Discord", "hint": "Requires a Discord Bot token"},
    {"value": "slack", "label": "Slack", "hint": "Requires Bot and App tokens"},
    {"value": "whatsapp", "label": "WhatsApp", "hint": "Requires Baileys bridge sidecar"},
    {"value": "signal", "label": "Signal", "hint": "Requires signal-cli installation"},
]


# =============================================================================
# THE ONBOARDING FLOW
# =============================================================================

async def run_onboarding_wizard(session: WizardSession) -> None:
    """The main onboarding wizard flow.

    This is the runner function passed to WizardSession.start().
    It calls session methods to produce steps and waits for answers.
    """

    # ── Step 1: Welcome ──────────────────────────────────────────────────
    await session.show_note(
        "welcome",
        title="Welcome to OpenClaw",
        message=(
            "This wizard will help you set up OpenClaw, your personal AI assistant.\n\n"
            "OpenClaw runs locally on your machine and connects to AI providers\n"
            "(Anthropic, OpenAI, etc.) and messaging channels (Telegram, Discord, etc.).\n\n"
            "You can always change these settings later by editing the config file\n"
            "or running this wizard again."
        ),
    )

    # ── Step 2: Risk acknowledgement ─────────────────────────────────────
    accepted = await session.confirm(
        "risk_ack",
        title="Important Notice",
        message=(
            "OpenClaw gives an AI agent access to tools on your machine, including\n"
            "shell commands, file operations, and web browsing.\n\n"
            "While safety measures are in place (sandboxing, command filtering),\n"
            "please review the security documentation before production use.\n\n"
            "Do you understand and accept the risks?"
        ),
        initial_value=True,
    )

    if not accepted:
        raise WizardCancelledError("risk not accepted")

    # ── Step 3: Flow selection ───────────────────────────────────────────
    flow = await session.select(
        "flow",
        message="How would you like to set up OpenClaw?",
        options=[
            WizardStepOption(
                value="quickstart",
                label="QuickStart (recommended)",
                hint="Sensible defaults, get running in 2 minutes",
            ),
            WizardStepOption(
                value="advanced",
                label="Advanced Setup",
                hint="Configure every option manually",
            ),
        ],
        initial_value="quickstart",
    )

    is_quickstart = flow == "quickstart"

    # ── Step 4: Model provider ───────────────────────────────────────────
    provider = await session.select(
        "provider",
        message="Choose your AI provider:",
        options=[
            WizardStepOption(
                value=key,
                label=label,
                hint="Local, no API key needed" if key == "ollama" else "Requires API key",
            )
            for key, label in PROVIDER_LABELS.items()
        ],
        initial_value="anthropic",
    )

    # ── Step 5: API key (if cloud provider) ──────────────────────────────
    api_key: str | None = None
    if provider in PROVIDER_KEY_NAMES:
        import os

        env_key = PROVIDER_KEY_NAMES[provider]
        existing = os.environ.get(env_key, "")

        if existing:
            use_existing = await session.confirm(
                "use_existing_key",
                message=f"Found {env_key} in your environment. Use it?",
                initial_value=True,
            )
            if use_existing:
                api_key = existing
            else:
                api_key = await session.text(
                    "api_key",
                    message=f"Enter your {env_key}:",
                    placeholder="sk-...",
                    sensitive=True,
                )
        else:
            api_key = await session.text(
                "api_key",
                message=f"Enter your {env_key}:",
                placeholder="sk-..." if provider != "google" else "AI...",
                sensitive=True,
            )

    # ── Step 6: Default model ────────────────────────────────────────────
    models = MODEL_CATALOG.get(provider, [])
    if models:
        if is_quickstart:
            # Pick the first (best) model
            model = models[0]["value"]
        else:
            model = await session.select(
                "model",
                message="Choose your default AI model:",
                options=[
                    WizardStepOption(
                        value=m["value"],
                        label=m["label"],
                    )
                    for m in models
                ],
                initial_value=models[0]["value"],
            )
    else:
        model = f"{provider}/default"

    # ── Step 7: Gateway configuration ────────────────────────────────────
    gateway_port = 18789
    gateway_host = "127.0.0.1"

    if not is_quickstart:
        port_str = await session.text(
            "gateway_port",
            message="Gateway port:",
            placeholder="18789",
            initial_value="18789",
        )
        try:
            gateway_port = int(port_str)
        except ValueError:
            gateway_port = 18789

        bind_mode = await session.select(
            "bind_mode",
            message="Gateway bind mode:",
            options=[
                WizardStepOption(
                    value="loopback",
                    label="Loopback only (127.0.0.1)",
                    hint="Most secure — only local connections",
                ),
                WizardStepOption(
                    value="lan",
                    label="LAN access (0.0.0.0)",
                    hint="Allow connections from other devices on your network",
                ),
            ],
            initial_value="loopback",
        )
        gateway_host = "127.0.0.1" if bind_mode == "loopback" else "0.0.0.0"

    # ── Step 8: Channel setup ────────────────────────────────────────────
    enabled_channels: list[str] = []

    if not is_quickstart:
        enabled_channels = await session.multiselect(
            "channels",
            message="Which messaging channels do you want to enable?",
            options=[
                WizardStepOption(
                    value=ch["value"],
                    label=ch["label"],
                    hint=ch["hint"],
                )
                for ch in CHANNEL_OPTIONS
            ],
        )

    # Collect channel tokens
    channel_tokens: dict[str, str] = {}
    for ch in enabled_channels:
        if ch == "telegram":
            token = await session.text(
                "telegram_token",
                message="Enter your Telegram Bot token:",
                placeholder="123456:ABC-DEF...",
                sensitive=True,
            )
            channel_tokens["telegram"] = token
        elif ch == "discord":
            token = await session.text(
                "discord_token",
                message="Enter your Discord Bot token:",
                sensitive=True,
            )
            channel_tokens["discord"] = token
        elif ch == "slack":
            bot_token = await session.text(
                "slack_bot_token",
                message="Enter your Slack Bot OAuth Token (xoxb-...):",
                sensitive=True,
            )
            app_token = await session.text(
                "slack_app_token",
                message="Enter your Slack App-Level Token (xapp-...):",
                sensitive=True,
            )
            channel_tokens["slack_bot"] = bot_token
            channel_tokens["slack_app"] = app_token

    # ── Step 9: Workspace setup ──────────────────────────────────────────
    workspace_dir = "~/.openclaw-py/workspace"

    if not is_quickstart:
        workspace_dir = await session.text(
            "workspace_dir",
            message="Workspace directory (agent identity files):",
            placeholder="~/.openclaw-py/workspace",
            initial_value="~/.openclaw-py/workspace",
        )

    # ── Step 10: Finalization ────────────────────────────────────────────
    # Build the config
    config_data = _build_config(
        provider=provider,
        model=model,
        api_key=api_key,
        gateway_host=gateway_host,
        gateway_port=gateway_port,
        enabled_channels=enabled_channels,
        channel_tokens=channel_tokens,
    )

    # Save config
    from openclaw.config import save_config, ensure_dirs
    from openclaw.config.schema import OpenClawConfig

    ensure_dirs()
    config = OpenClawConfig.model_validate(config_data)
    save_config(config)

    # Set API key in environment for this session
    if api_key and provider in PROVIDER_KEY_NAMES:
        import os
        os.environ[PROVIDER_KEY_NAMES[provider]] = api_key

    # Store results for the session
    session.results["config"] = config_data
    session.results["provider"] = provider
    session.results["model"] = model
    session.results["api_key_set"] = bool(api_key)
    session.results["channels"] = enabled_channels

    # Done note
    await session.show_note(
        "done",
        title="Setup Complete!",
        message=(
            f"OpenClaw has been configured with:\n\n"
            f"  Provider: {PROVIDER_LABELS.get(provider, provider)}\n"
            f"  Model:    {model}\n"
            f"  Gateway:  {gateway_host}:{gateway_port}\n"
            f"  Channels: {', '.join(enabled_channels) or 'none (webchat only)'}\n\n"
            f"Config saved to ~/.openclaw-py/openclaw.json\n\n"
            f"Next steps:\n"
            f"  1. Start the gateway:  openclaw-py gateway\n"
            f"  2. Check health:       openclaw-py doctor\n"
            f"  3. View status:        openclaw-py status"
        ),
    )


# =============================================================================
# HELPERS
# =============================================================================

def _build_config(
    *,
    provider: str,
    model: str,
    api_key: str | None,
    gateway_host: str,
    gateway_port: int,
    enabled_channels: list[str],
    channel_tokens: dict[str, str],
) -> dict[str, Any]:
    """Build a config dictionary from wizard answers."""
    config: dict[str, Any] = {
        "gateway": {
            "port": gateway_port,
            "host": gateway_host,
        },
        "agent": {
            "model": model,
        },
        "channels": {},
    }

    # Channel configuration
    for ch in enabled_channels:
        if ch == "telegram" and "telegram" in channel_tokens:
            config["channels"]["telegram"] = {
                "enabled": True,
                "token": channel_tokens["telegram"],
            }
        elif ch == "discord" and "discord" in channel_tokens:
            config["channels"]["discord"] = {
                "enabled": True,
                "token": channel_tokens["discord"],
            }
        elif ch == "slack":
            config["channels"]["slack"] = {
                "enabled": True,
                "bot_token": channel_tokens.get("slack_bot", ""),
                "app_token": channel_tokens.get("slack_app", ""),
            }
        elif ch == "whatsapp":
            config["channels"]["whatsapp"] = {"enabled": True}
        elif ch == "signal":
            config["channels"]["signal"] = {"enabled": True}

    return config
