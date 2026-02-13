"""
Config: Schema definitions using Pydantic
==========================================

WHAT IS A SCHEMA?
A schema is a "blueprint" for data. It defines:
- What fields exist
- What types they are (string, number, etc.)
- What default values they have
- What values are valid

WHY USE PYDANTIC?
In TypeScript, OpenClaw uses Zod for validation:
    const ConfigSchema = z.object({
        gateway: z.object({
            port: z.number().default(18789),
        }),
    });

In Python, Pydantic does the same thing but better:
    class GatewayConfig(BaseModel):
        port: int = 18789

Pydantic gives us:
1. Type validation — port="abc" raises an error automatically
2. JSON serialization — config.model_dump_json() → valid JSON
3. Default values — port defaults to 18789 if not specified
4. Environment variable loading — via pydantic-settings
5. Documentation — each field can have a description

HOW THIS MAPS TO THE ORIGINAL:
    reference-repo/src/config/schema.ts          → This file
    reference-repo/src/config/defaults.ts         → Default values (inline here)
    reference-repo/src/config/zod-schema.core.ts  → Zod validation (replaced by Pydantic)

The config is stored as JSON5 at ~/.openclaw-py/openclaw.json
Example config file:
    {
        // Gateway settings
        "gateway": {
            "port": 18789,
            "auth": {
                "password": "my-secret-password"
            }
        },
        // Default AI model
        "agent": {
            "model": "anthropic/claude-opus-4-6"
        },
        // Channel configurations
        "channels": {
            "telegram": {
                "enabled": true,
                "token": "123456:ABC..."
            }
        }
    }
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


# =============================================================================
# GATEWAY CONFIG
# =============================================================================
# The Gateway is the central server. These settings control how it runs.
# Reference: src/config/types.gateway.ts

class GatewayAuthConfig(BaseModel):
    """Authentication settings for the Gateway."""

    # Password for WebSocket connections. If empty, no auth required.
    password: str = Field(
        default="",
        description="Password required to connect to the gateway. Empty = no auth.",
    )

    # Whether to allow connections without auth in development
    allow_unauthenticated: bool = Field(
        default=True,
        description="Allow connections without authentication (dev mode).",
    )


class GatewayConfig(BaseModel):
    """
    Gateway server configuration.

    The Gateway is the "brain" — it runs the WebSocket server,
    connects to channels, and coordinates the agent.
    """

    # Which port to listen on. 18789 is OpenClaw's default.
    port: int = Field(
        default=18789,
        ge=1,       # ge = "greater than or equal" (min value)
        le=65535,   # le = "less than or equal" (max value)
        description="Port for the gateway WebSocket/HTTP server.",
    )

    # Which network interface to bind to.
    # "127.0.0.1" = only local connections (safe)
    # "0.0.0.0" = all interfaces (needed for Docker/remote access)
    host: str = Field(
        default="127.0.0.1",
        description="Host to bind the gateway server to.",
    )

    auth: GatewayAuthConfig = Field(
        default_factory=GatewayAuthConfig,
        description="Authentication settings.",
    )

    # Whether to serve the Control UI web interface
    control_ui: bool = Field(
        default=True,
        description="Enable the Control UI web interface.",
    )


# =============================================================================
# AGENT CONFIG
# =============================================================================
# These settings control the AI agent itself.
# Reference: src/config/types.agent-defaults.ts

class AgentConfig(BaseModel):
    """
    Agent (AI assistant) configuration.

    Controls which LLM model to use, how it behaves, and its capabilities.
    """

    # The AI model to use. Format: "provider/model-name"
    # Examples:
    #   "anthropic/claude-opus-4-6"     — Claude Opus 4.6 (Anthropic)
    #   "openai/gpt-4o"         — GPT-4o (OpenAI)
    #   "ollama/llama3.1"       — Llama 3.1 (local, via Ollama)
    model: str = Field(
        default="anthropic/claude-opus-4-6",
        description="Default LLM model in provider/model format.",
    )

    # Fallback model if the primary model fails
    fallback_model: str = Field(
        default="openai/gpt-4o",
        description="Fallback model if primary fails.",
    )

    # Maximum tokens in the response
    max_tokens: int = Field(
        default=16384,
        ge=1,
        description="Maximum tokens in the LLM response.",
    )

    # Temperature: controls randomness (0 = deterministic, 1 = creative)
    temperature: float = Field(
        default=0.0,
        ge=0.0,
        le=2.0,
        description="LLM temperature (0=deterministic, 1=creative).",
    )

    # Maximum number of tool call rounds before stopping
    max_tool_rounds: int = Field(
        default=50,
        ge=1,
        description="Maximum tool call rounds per message.",
    )


# =============================================================================
# CHANNEL CONFIGS
# =============================================================================
# Each channel (Telegram, Discord, etc.) has its own config section.
# Reference: src/config/types.telegram.ts, types.discord.ts, etc.

class TelegramConfig(BaseModel):
    """Telegram bot configuration."""
    enabled: bool = False
    token: str = Field(default="", description="Bot token from @BotFather.")
    # Allowlist of Telegram user IDs or usernames that can talk to the bot
    allow_from: list[str] = Field(
        default_factory=list,
        description="Allowed Telegram user IDs or @usernames.",
    )
    # Webhook mode settings (if webhook_url is set, uses webhook instead of polling)
    webhook_url: str = Field(
        default="",
        description="Public URL for Telegram webhook (e.g., https://yourdomain.com). Empty = use polling.",
    )
    webhook_port: int = Field(
        default=8443,
        description="Local port for the webhook HTTP server.",
    )
    webhook_path: str = Field(
        default="/webhook/telegram",
        description="Path for the webhook endpoint.",
    )
    webhook_secret: str = Field(
        default="",
        description="Secret token for webhook request validation.",
    )


class DiscordConfig(BaseModel):
    """Discord bot configuration.

    Reference: reference-repo/extensions/discord/src/channel.ts
    """
    enabled: bool = False
    token: str = Field(default="", description="Discord bot token.")
    guild_ids: list[str] = Field(
        default_factory=list,
        description="Guild (server) IDs to operate in. Empty = all guilds.",
    )
    require_mention: bool = Field(
        default=True,
        description="Require @mention in guild channels to respond.",
    )
    allow_from: list[str] = Field(
        default_factory=list,
        description="Allowed Discord user IDs.",
    )


class SlackConfig(BaseModel):
    """Slack app configuration.

    Requires both bot_token and app_token for Socket Mode.
    Optionally supports user_token for enhanced read access.

    Reference: reference-repo/extensions/slack/src/channel.ts
    """
    enabled: bool = False
    bot_token: str = Field(default="", description="Slack Bot OAuth Token (xoxb-...).")
    app_token: str = Field(default="", description="Slack App-Level Token (xapp-...) for Socket Mode.")
    user_token: str = Field(default="", description="Optional Slack User OAuth Token (xoxp-...) for reads.")
    require_mention: bool = Field(
        default=True,
        description="Require @mention in channels to respond.",
    )
    allow_from: list[str] = Field(
        default_factory=list,
        description="Allowed Slack user IDs.",
    )


class WhatsAppConfig(BaseModel):
    """WhatsApp configuration via Meta Cloud API.

    The official Cloud API requires a Meta Business account and
    provides production-grade WhatsApp Business messaging.

    Alternatively, set bridge_url for Baileys Node.js sidecar compatibility.

    Reference: reference-repo/extensions/whatsapp/src/channel.ts
    """
    enabled: bool = False
    # Meta Cloud API settings
    api_token: str = Field(default="", description="Meta Cloud API access token.")
    phone_number_id: str = Field(default="", description="WhatsApp phone number ID from Meta dashboard.")
    verify_token: str = Field(default="", description="Webhook verification token.")
    # Legacy Baileys bridge fallback
    bridge_url: str = Field(
        default="",
        description="URL of the Baileys bridge sidecar (legacy).",
    )
    allow_from: list[str] = Field(
        default_factory=list,
        description="Allowed WhatsApp phone numbers.",
    )


class SignalConfig(BaseModel):
    """Signal configuration via signal-cli REST API.

    Requires signal-cli REST API daemon running (typically at localhost:8080).

    Reference: reference-repo/extensions/signal/src/channel.ts
    """
    enabled: bool = False
    phone_number: str = Field(default="", description="Signal account phone number.")
    api_url: str = Field(
        default="http://localhost:8080",
        description="URL of the signal-cli REST API daemon.",
    )
    allow_from: list[str] = Field(
        default_factory=list,
        description="Allowed Signal phone numbers.",
    )


class IMessageConfig(BaseModel):
    """iMessage configuration.

    Supports two backends:
      1. imsg CLI (cli_path) — local macOS, direct Messages DB access
      2. BlueBubbles (server_url + password) — remote macOS companion app

    Reference:
        reference-repo/extensions/imessage/src/channel.ts
        reference-repo/extensions/bluebubbles/src/channel.ts
    """
    enabled: bool = False
    # imsg CLI settings
    cli_path: str = Field(
        default="",
        description="Path to the imsg CLI binary (for local macOS).",
    )
    db_path: str = Field(
        default="",
        description="Path to iMessage database (default: system Messages DB).",
    )
    service: str = Field(
        default="auto",
        description="Default service: 'imessage', 'sms', or 'auto'.",
    )
    region: str = Field(default="US", description="Default region code.")
    include_attachments: bool = Field(
        default=True,
        description="Include media attachments in inbound messages.",
    )
    # BlueBubbles settings
    server_url: str = Field(
        default="",
        description="BlueBubbles server URL (e.g., http://192.168.1.100:1234).",
    )
    password: str = Field(
        default="",
        description="BlueBubbles server password.",
    )
    # Common settings
    allow_from: list[str] = Field(
        default_factory=list,
        description="Allowed iMessage handles (phone numbers, emails).",
    )


class MSTeamsConfig(BaseModel):
    """Microsoft Teams configuration via Bot Framework.

    Requires an Azure Bot registration with app_id and app_password.
    Optionally configure a tenant for single-org bots.

    Reference: reference-repo/extensions/msteams/src/channel.ts
    """
    enabled: bool = False
    app_id: str = Field(default="", description="Azure Bot App ID (Microsoft App ID).")
    app_password: str = Field(default="", description="Azure Bot App Password (Client Secret).")
    tenant_id: str = Field(default="", description="Azure AD Tenant ID (optional; empty = multi-tenant).")
    webhook_port: int = Field(default=3978, description="Port for the Bot Framework webhook server.")
    webhook_path: str = Field(default="/api/messages", description="Path for the Bot Framework messages endpoint.")
    allow_from: list[str] = Field(
        default_factory=list,
        description="Allowed Teams user IDs or AAD Object IDs.",
    )


class WebChatConfig(BaseModel):
    """WebChat (Control UI chat) configuration."""
    enabled: bool = True


class ChannelsConfig(BaseModel):
    """Container for all channel configurations."""
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    discord: DiscordConfig = Field(default_factory=DiscordConfig)
    slack: SlackConfig = Field(default_factory=SlackConfig)
    whatsapp: WhatsAppConfig = Field(default_factory=WhatsAppConfig)
    signal: SignalConfig = Field(default_factory=SignalConfig)
    imessage: IMessageConfig = Field(default_factory=IMessageConfig)
    msteams: MSTeamsConfig = Field(default_factory=MSTeamsConfig)
    webchat: WebChatConfig = Field(default_factory=WebChatConfig)


# =============================================================================
# TOOLS CONFIG
# =============================================================================
# Controls what tools the agent can use.
# Reference: src/config/types.tools.ts

class ToolsConfig(BaseModel):
    """Tool access configuration."""

    # Allow the agent to execute shell commands
    allow_exec: bool = Field(
        default=True,
        description="Allow the agent to execute shell commands.",
    )

    # Allow the agent to read files
    allow_read: bool = Field(
        default=True,
        description="Allow the agent to read files.",
    )

    # Allow the agent to write/edit files
    allow_write: bool = Field(
        default=True,
        description="Allow the agent to write/edit files.",
    )

    # Directories the agent can access (empty = no restrictions)
    allowed_directories: list[str] = Field(
        default_factory=list,
        description="Directories the agent is restricted to. Empty = no restriction.",
    )

    # Shell commands that are always blocked
    blocked_commands: list[str] = Field(
        default_factory=lambda: ["rm -rf /", "mkfs", "dd if=", ":(){:|:&};:"],
        description="Shell commands that are always blocked.",
    )


# =============================================================================
# BROWSER CONFIG
# =============================================================================
# Reference: src/config/types.browser.ts

class BrowserConfig(BaseModel):
    """Browser automation configuration."""
    enabled: bool = Field(default=False, description="Enable browser control.")
    headless: bool = Field(default=True, description="Run browser in headless mode.")


# =============================================================================
# SANDBOX CONFIG
# =============================================================================
# Reference: src/config/types.sandbox.ts

class SandboxConfig(BaseModel):
    """Docker sandbox configuration."""
    enabled: bool = Field(default=False, description="Enable Docker sandboxing.")
    image: str = Field(
        default="openclaw-sandbox:latest",
        description="Docker image for sandboxed execution.",
    )


# =============================================================================
# ROOT CONFIG — THE TOP LEVEL
# =============================================================================

class OpenClawConfig(BaseModel):
    """
    Root configuration for OpenClaw Python.

    This is the top-level model that contains ALL configuration sections.
    When loaded from ~/.openclaw-py/openclaw.json, the entire file is
    parsed into this model.

    Example JSON:
    {
        "gateway": {"port": 18789},
        "agent": {"model": "anthropic/claude-opus-4-6"},
        "channels": {
            "telegram": {"enabled": true, "token": "..."}
        }
    }
    """

    gateway: GatewayConfig = Field(default_factory=GatewayConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    channels: ChannelsConfig = Field(default_factory=ChannelsConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)

    # Extra fields that don't fit neatly into categories
    # model_config is a Pydantic v2 setting that allows extra fields
    # so we don't reject unknown config keys (forward compatibility)
    model_config = {"extra": "allow"}
