"""
CLI: Main Application
======================

This is the COMMAND-LINE INTERFACE — the primary way users interact with OpenClaw.

WHAT IS A CLI?
A CLI (Command-Line Interface) is a program you run in the terminal.
Instead of clicking buttons (GUI), you type commands:
    openclaw-py gateway           → Start the gateway server
    openclaw-py status            → Check if gateway is running
    openclaw-py config get        → View current configuration
    openclaw-py agent --message   → Send a message to the agent

HOW DOES TYPER WORK?
Typer turns Python functions into CLI commands. Each function becomes a command,
and function parameters become CLI arguments/options:

    @app.command()
    def gateway(port: int = 18789, verbose: bool = False):
        ...

This creates:
    openclaw-py gateway --port 18789 --verbose

Typer automatically generates:
    - Help text (openclaw-py --help)
    - Argument validation (port must be a number)
    - Error messages (if required args are missing)

HOW THIS MAPS TO THE ORIGINAL:
    reference-repo/src/entry.ts         → __main__.py (entry point)
    reference-repo/src/cli/run-main.ts  → This file (CLI setup)
    reference-repo/src/cli/program/     → The command implementations
    Commander.js (Node.js lib)          → Typer (Python lib)
"""

from __future__ import annotations

import typer
from rich.console import Console
from rich.panel import Panel

from openclaw import __version__, __app_name__

# =============================================================================
# THE APP OBJECT
# =============================================================================
# This is the root of our CLI. All commands are registered on this object.
# Think of it as the "main menu" of our program.

app = typer.Typer(
    name=__app_name__,
    help="🐾 OpenClaw — Self-hosted, local-first personal AI assistant",
    add_completion=True,  # Enable shell auto-completion
    no_args_is_help=True,  # Show help if no command is given
    rich_markup_mode="rich",  # Enable Rich formatting in help text
)

# Rich Console for beautiful terminal output
console = Console()


# =============================================================================
# VERSION CALLBACK
# =============================================================================
# When the user runs `openclaw-py --version`, show the version and exit.

def version_callback(value: bool) -> None:
    if value:
        console.print(
            Panel(
                f"[bold cyan]{__app_name__}[/bold cyan] version [bold green]{__version__}[/bold green]",
                title="🐾 OpenClaw Python",
                border_style="cyan",
            )
        )
        raise typer.Exit()


# =============================================================================
# GLOBAL OPTIONS
# =============================================================================
# These options are available on ALL commands.

@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        "-v",
        help="Show version and exit.",
        callback=version_callback,
        is_eager=True,  # Process this before other args
    ),
) -> None:
    """
    🐾 OpenClaw — Self-hosted, local-first personal AI assistant.

    An open-source, Python-based AI assistant that runs on your machine
    and connects to your favorite messaging platforms.
    """
    pass


# =============================================================================
# GATEWAY COMMAND
# =============================================================================
# `openclaw-py gateway` — Start the Gateway server.
# This is the most important command. The Gateway is the central server
# that everything connects to.

@app.command()
def gateway(
    port: int = typer.Option(
        None,
        "--port",
        "-p",
        help="Port to run the gateway on (default: from config or 18789).",
    ),
    host: str = typer.Option(
        None,
        "--host",
        help="Host to bind to (default: from config or 127.0.0.1).",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        help="Enable verbose (debug) logging.",
    ),
) -> None:
    """
    🚀 Start the OpenClaw Gateway server.

    The Gateway is the central hub that:
    • Serves the WebSocket control plane
    • Connects to messaging channels
    • Coordinates AI agent execution
    • Provides the HTTP API and Control UI
    """
    from openclaw.infra.logging_config import setup_logging, get_logger

    setup_logging(verbose=verbose)
    log = get_logger("cli")

    # Load config
    from openclaw.config import load_config, ensure_dirs
    ensure_dirs()
    config = load_config()

    # CLI args override config values
    gateway_port = port or config.gateway.port
    gateway_host = host or config.gateway.host

    console.print(
        Panel(
            f"[bold green]Starting Gateway[/bold green]\n\n"
            f"  Host: [cyan]{gateway_host}[/cyan]\n"
            f"  Port: [cyan]{gateway_port}[/cyan]\n"
            f"  Model: [cyan]{config.agent.model}[/cyan]\n"
            f"  Control UI: [cyan]http://{gateway_host}:{gateway_port}[/cyan]",
            title="🐾 OpenClaw Gateway",
            border_style="green",
        )
    )

    log.info("gateway_starting", host=gateway_host, port=gateway_port)

    # Build and start the gateway server
    try:
        import uvicorn
        from openclaw.gateway.server import GatewayServer

        server = GatewayServer(
            host=gateway_host,
            port=gateway_port,
            verbose=verbose,
        )

        uvicorn.run(
            server.app,
            host=gateway_host,
            port=gateway_port,
            log_level="debug" if verbose else "info",
        )
    except KeyboardInterrupt:
        log.info("gateway_stopped", reason="keyboard_interrupt")
        console.print("\n[yellow]Gateway stopped.[/yellow]")


# =============================================================================
# STATUS COMMAND
# =============================================================================

@app.command()
def status(
    verbose: bool = typer.Option(False, "--verbose", help="Show detailed status."),
) -> None:
    """
    📊 Check Gateway status and health.

    Shows whether the gateway is running, what channels are connected,
    and general system health.
    """
    from openclaw.config import load_config
    config = load_config()

    console.print(
        Panel(
            f"[bold]Gateway Status[/bold]\n\n"
            f"  Config: [cyan]{config.gateway.host}:{config.gateway.port}[/cyan]\n"
            f"  Model:  [cyan]{config.agent.model}[/cyan]",
            title="📊 Status",
            border_style="blue",
        )
    )

    # TODO (Phase 1): Actually probe the running gateway
    import httpx
    try:
        r = httpx.get(
            f"http://{config.gateway.host}:{config.gateway.port}/health",
            timeout=3.0,
        )
        if r.status_code == 200:
            console.print("[green]✓ Gateway is running[/green]")
        else:
            console.print(f"[yellow]⚠ Gateway returned status {r.status_code}[/yellow]")
    except httpx.ConnectError:
        console.print("[red]✗ Gateway is not running[/red]")
    except Exception as e:
        console.print(f"[red]✗ Cannot reach gateway: {e}[/red]")


# =============================================================================
# CONFIG COMMANDS
# =============================================================================

config_app = typer.Typer(
    name="config",
    help="⚙️  View and manage configuration.",
)
app.add_typer(config_app, name="config")


@config_app.command("show")
def config_show() -> None:
    """Show the current configuration."""
    from openclaw.config import load_config
    config = load_config()

    import json
    text = json.dumps(config.model_dump(exclude_none=True), indent=2)
    console.print_json(text)


@config_app.command("path")
def config_path() -> None:
    """Show the config file path."""
    from openclaw.config.paths import get_config_file, get_config_dir
    console.print(f"Config directory: [cyan]{get_config_dir()}[/cyan]")
    console.print(f"Config file:      [cyan]{get_config_file()}[/cyan]")


@config_app.command("init")
def config_init(
    force: bool = typer.Option(False, "--force", help="Overwrite existing config."),
) -> None:
    """Create a default configuration file."""
    from openclaw.config import load_config, save_config, ensure_dirs
    from openclaw.config.paths import get_config_file

    ensure_dirs()
    path = get_config_file()

    if path.exists() and not force:
        console.print(f"[yellow]Config already exists at {path}[/yellow]")
        console.print("Use --force to overwrite.")
        raise typer.Exit(1)

    config = load_config()
    save_config(config)
    console.print(f"[green]✓ Config created at {path}[/green]")


# =============================================================================
# DOCTOR COMMAND
# =============================================================================

@app.command()
def doctor() -> None:
    """
    🩺 Run diagnostics and check system health.

    Checks:
    • Python version
    • Required dependencies
    • Config file validity
    • Directory permissions
    • Gateway connectivity
    """
    import sys
    import shutil

    console.print(Panel("[bold]System Diagnostics[/bold]", title="🩺 Doctor", border_style="blue"))

    # Python version
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 11):
        console.print(f"  [green]✓[/green] Python {py_ver} (≥3.11 required)")
    else:
        console.print(f"  [red]✗[/red] Python {py_ver} (≥3.11 required)")

    # Check key dependencies
    deps = {
        "fastapi": "FastAPI (web server)",
        "uvicorn": "Uvicorn (ASGI server)",
        "pydantic": "Pydantic (validation)",
        "litellm": "LiteLLM (LLM API)",
        "typer": "Typer (CLI)",
        "structlog": "structlog (logging)",
    }
    for module, name in deps.items():
        try:
            __import__(module)
            console.print(f"  [green]✓[/green] {name}")
        except ImportError:
            console.print(f"  [red]✗[/red] {name} — not installed")

    # Check config
    from openclaw.config.paths import get_config_dir, get_config_file
    config_dir = get_config_dir()
    config_file = get_config_file()

    if config_dir.exists():
        console.print(f"  [green]✓[/green] Config dir: {config_dir}")
    else:
        console.print(f"  [yellow]⚠[/yellow] Config dir not found: {config_dir}")
        console.print("    Run [cyan]openclaw-py config init[/cyan] to create it.")

    if config_file.exists():
        console.print(f"  [green]✓[/green] Config file: {config_file}")
    else:
        console.print(f"  [yellow]⚠[/yellow] Config file not found: {config_file}")

    # Check for Docker
    if shutil.which("docker"):
        console.print("  [green]✓[/green] Docker available")
    else:
        console.print("  [yellow]⚠[/yellow] Docker not found (needed for sandboxing)")

    # Check for signal-cli
    if shutil.which("signal-cli"):
        console.print("  [green]✓[/green] signal-cli available")
    else:
        console.print("  [dim]  ℹ signal-cli not found (needed for Signal channel)[/dim]")

    # Phase 9: Enhanced doctor checks
    # Check gateway connectivity
    from openclaw.config import load_config
    config = load_config()
    import httpx
    try:
        r = httpx.get(
            f"http://{config.gateway.host}:{config.gateway.port}/health",
            timeout=3.0,
        )
        if r.status_code == 200:
            console.print(f"  [green]✓[/green] Gateway reachable at {config.gateway.host}:{config.gateway.port}")
        else:
            console.print(f"  [yellow]⚠[/yellow] Gateway returned {r.status_code}")
    except httpx.ConnectError:
        console.print(f"  [yellow]⚠[/yellow] Gateway not running at {config.gateway.host}:{config.gateway.port}")
    except Exception:
        console.print(f"  [yellow]⚠[/yellow] Cannot reach gateway")

    # Check LLM API key
    import os
    model = config.agent.model
    if "anthropic" in model.lower():
        key_name = "ANTHROPIC_API_KEY"
    elif "openai" in model.lower() or "gpt" in model.lower():
        key_name = "OPENAI_API_KEY"
    elif "gemini" in model.lower() or "google" in model.lower():
        key_name = "GOOGLE_API_KEY"
    else:
        key_name = None

    if key_name:
        if os.environ.get(key_name):
            console.print(f"  [green]✓[/green] {key_name} set (for model: {model})")
        else:
            console.print(f"  [yellow]⚠[/yellow] {key_name} not set (needed for model: {model})")
    else:
        console.print(f"  [dim]  ℹ Model: {model} (custom — key check skipped)[/dim]")

    # Check workspace
    from openclaw.config.paths import get_state_dir
    state_dir = get_state_dir()
    if state_dir.exists():
        console.print(f"  [green]✓[/green] State directory: {state_dir}")
    else:
        console.print(f"  [yellow]⚠[/yellow] State directory not found: {state_dir}")

    # Check cryptography (needed for device auth)
    try:
        __import__("cryptography")
        console.print("  [green]✓[/green] cryptography (device auth)")
    except ImportError:
        console.print("  [yellow]⚠[/yellow] cryptography not installed (needed for native app auth)")

    # Check port availability
    import socket
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(1)
        result = sock.connect_ex((config.gateway.host, config.gateway.port))
        sock.close()
        if result == 0:
            console.print(f"  [green]✓[/green] Port {config.gateway.port} in use (gateway running?)")
        else:
            console.print(f"  [green]✓[/green] Port {config.gateway.port} available")
    except Exception:
        console.print(f"  [dim]  ℹ Could not check port {config.gateway.port}[/dim]")

    # Check workspace files
    from openclaw.config.paths import get_workspace_dir
    workspace = get_workspace_dir()
    if workspace.exists():
        workspace_files = list(workspace.iterdir())
        console.print(f"  [green]✓[/green] Workspace: {workspace} ({len(workspace_files)} files)")
    else:
        console.print(f"  [yellow]⚠[/yellow] Workspace not found: {workspace}")
        console.print("    Run [cyan]openclaw-py onboard[/cyan] to set up your workspace.")

    console.print()
    console.print("[bold]Tip:[/bold] Run [cyan]openclaw-py onboard[/cyan] for guided setup.")
    console.print()


# =============================================================================
# ONBOARD COMMAND
# =============================================================================
# `openclaw-py onboard` — Interactive onboarding wizard.

@app.command()
def onboard(
    accept_risk: bool = typer.Option(
        False,
        "--accept-risk",
        help="Accept the risk acknowledgement automatically.",
    ),
    non_interactive: bool = typer.Option(
        False,
        "--non-interactive",
        help="Run in non-interactive mode (use defaults).",
    ),
    provider: str = typer.Option(
        None,
        "--provider",
        help="AI provider (anthropic, openai, google, ollama).",
    ),
    model: str = typer.Option(
        None,
        "--model",
        help="Default model (e.g. anthropic/claude-opus-4-6).",
    ),
    port: int = typer.Option(
        None,
        "--port",
        help="Gateway port.",
    ),
    api_key: str = typer.Option(
        None,
        "--api-key",
        help="API key for the chosen provider.",
    ),
) -> None:
    """
    🧙 Interactive setup wizard for first-time configuration.

    Guides you through:
    • Choosing an AI provider and model
    • Setting up API keys
    • Configuring the gateway
    • Enabling messaging channels

    For non-interactive setup, use --non-interactive with explicit flags:
        openclaw-py onboard --non-interactive --provider anthropic --api-key sk-...
    """
    if non_interactive:
        _run_non_interactive_onboard(
            provider=provider or "anthropic",
            model=model,
            port=port or 18789,
            api_key=api_key,
            accept_risk=accept_risk,
        )
        return

    _run_interactive_onboard()


def _run_interactive_onboard() -> None:
    """Run the interactive onboarding wizard in the terminal."""
    from rich.prompt import Prompt, Confirm
    from rich.table import Table

    from openclaw.wizard.onboarding import (
        MODEL_CATALOG,
        PROVIDER_LABELS,
        PROVIDER_KEY_NAMES,
        CHANNEL_OPTIONS,
    )

    console.print(
        Panel(
            "[bold cyan]Welcome to OpenClaw Setup Wizard[/bold cyan]\n\n"
            "This wizard will guide you through the initial configuration.\n"
            "You can always change settings later by editing the config file\n"
            "or running [cyan]openclaw-py onboard[/cyan] again.",
            title="🧙 Onboarding Wizard",
            border_style="cyan",
        )
    )

    # Risk acknowledgement
    console.print()
    console.print("[yellow]Important:[/yellow] OpenClaw gives an AI agent access to tools on your machine.")
    console.print("Please review the security docs before production use.")
    if not Confirm.ask("Do you understand and accept the risks?", default=True):
        console.print("[red]Setup cancelled.[/red]")
        raise typer.Exit(1)

    # Flow selection
    console.print()
    flow = Prompt.ask(
        "Setup mode",
        choices=["quickstart", "advanced"],
        default="quickstart",
    )
    is_quickstart = flow == "quickstart"

    # Provider selection
    console.print()
    console.print("[bold]AI Provider[/bold]")
    for i, (key, label) in enumerate(PROVIDER_LABELS.items(), 1):
        hint = "local, no API key" if key == "ollama" else "requires API key"
        console.print(f"  {i}. {label} ({hint})")

    provider_keys = list(PROVIDER_LABELS.keys())
    provider_choice = Prompt.ask(
        "Choose provider",
        choices=provider_keys,
        default="anthropic",
    )

    # API key
    import os

    api_key_value: str | None = None
    if provider_choice in PROVIDER_KEY_NAMES:
        env_key = PROVIDER_KEY_NAMES[provider_choice]
        existing = os.environ.get(env_key, "")

        if existing:
            console.print(f"\n[green]Found {env_key} in environment.[/green]")
            if Confirm.ask("Use existing key?", default=True):
                api_key_value = existing
            else:
                api_key_value = Prompt.ask(f"Enter {env_key}", password=True)
        else:
            api_key_value = Prompt.ask(f"Enter {env_key}", password=True)

    # Model selection
    models = MODEL_CATALOG.get(provider_choice, [])
    if is_quickstart and models:
        chosen_model = models[0]["value"]
        console.print(f"\n[dim]Using default model: {models[0]['label']}[/dim]")
    elif models:
        console.print("\n[bold]Model Selection[/bold]")
        model_values = []
        for m in models:
            console.print(f"  - {m['value']} ({m['label']})")
            model_values.append(m["value"])
        chosen_model = Prompt.ask(
            "Choose model",
            choices=model_values,
            default=model_values[0],
        )
    else:
        chosen_model = f"{provider_choice}/default"

    # Gateway config
    gw_port = 18789
    gw_host = "127.0.0.1"

    if not is_quickstart:
        console.print("\n[bold]Gateway Configuration[/bold]")
        port_str = Prompt.ask("Gateway port", default="18789")
        try:
            gw_port = int(port_str)
        except ValueError:
            gw_port = 18789

        bind = Prompt.ask(
            "Bind mode",
            choices=["loopback", "lan"],
            default="loopback",
        )
        gw_host = "127.0.0.1" if bind == "loopback" else "0.0.0.0"

    # Channel setup (advanced only)
    enabled_channels: list[str] = []
    channel_tokens: dict[str, str] = {}

    if not is_quickstart:
        console.print("\n[bold]Channels[/bold]")
        for ch in CHANNEL_OPTIONS:
            if Confirm.ask(f"Enable {ch['label']}? ({ch['hint']})", default=False):
                enabled_channels.append(ch["value"])

                if ch["value"] == "telegram":
                    channel_tokens["telegram"] = Prompt.ask("Telegram Bot token", password=True)
                elif ch["value"] == "discord":
                    channel_tokens["discord"] = Prompt.ask("Discord Bot token", password=True)
                elif ch["value"] == "slack":
                    channel_tokens["slack_bot"] = Prompt.ask("Slack Bot token (xoxb-...)", password=True)
                    channel_tokens["slack_app"] = Prompt.ask("Slack App token (xapp-...)", password=True)

    # Build & save config
    console.print()
    from openclaw.wizard.onboarding import _build_config
    from openclaw.config import save_config, ensure_dirs
    from openclaw.config.schema import OpenClawConfig
    from openclaw.config.io import reset_config

    ensure_dirs()
    config_data = _build_config(
        provider=provider_choice,
        model=chosen_model,
        api_key=api_key_value,
        gateway_host=gw_host,
        gateway_port=gw_port,
        enabled_channels=enabled_channels,
        channel_tokens=channel_tokens,
    )

    reset_config()  # Clear cached config
    config = OpenClawConfig.model_validate(config_data)
    save_config(config)

    # Set API key in environment
    if api_key_value and provider_choice in PROVIDER_KEY_NAMES:
        os.environ[PROVIDER_KEY_NAMES[provider_choice]] = api_key_value

    # Summary
    console.print(
        Panel(
            f"[bold green]Setup Complete![/bold green]\n\n"
            f"  Provider: [cyan]{PROVIDER_LABELS.get(provider_choice, provider_choice)}[/cyan]\n"
            f"  Model:    [cyan]{chosen_model}[/cyan]\n"
            f"  Gateway:  [cyan]{gw_host}:{gw_port}[/cyan]\n"
            f"  Channels: [cyan]{', '.join(enabled_channels) or 'none (webchat only)'}[/cyan]\n\n"
            f"[bold]Next steps:[/bold]\n"
            f"  1. Start the gateway:  [cyan]openclaw-py gateway[/cyan]\n"
            f"  2. Check health:       [cyan]openclaw-py doctor[/cyan]\n"
            f"  3. View status:        [cyan]openclaw-py status[/cyan]",
            title="🧙 Wizard Complete",
            border_style="green",
        )
    )


def _run_non_interactive_onboard(
    *,
    provider: str,
    model: str | None,
    port: int,
    api_key: str | None,
    accept_risk: bool,
) -> None:
    """Run onboarding in non-interactive mode with explicit flags."""
    import os

    from openclaw.wizard.onboarding import (
        MODEL_CATALOG,
        PROVIDER_LABELS,
        PROVIDER_KEY_NAMES,
    )
    from openclaw.config import save_config, ensure_dirs
    from openclaw.config.schema import OpenClawConfig
    from openclaw.config.io import reset_config
    from openclaw.wizard.onboarding import _build_config

    if provider not in PROVIDER_LABELS:
        console.print(f"[red]Unknown provider: {provider}[/red]")
        console.print(f"Valid providers: {', '.join(PROVIDER_LABELS.keys())}")
        raise typer.Exit(1)

    # Resolve model
    if not model:
        models = MODEL_CATALOG.get(provider, [])
        model = models[0]["value"] if models else f"{provider}/default"

    # API key
    if api_key and provider in PROVIDER_KEY_NAMES:
        os.environ[PROVIDER_KEY_NAMES[provider]] = api_key

    ensure_dirs()
    reset_config()

    config_data = _build_config(
        provider=provider,
        model=model,
        api_key=api_key,
        gateway_host="127.0.0.1",
        gateway_port=port,
        enabled_channels=[],
        channel_tokens={},
    )

    config = OpenClawConfig.model_validate(config_data)
    save_config(config)

    console.print(f"[green]✓[/green] Config saved (model: {model}, port: {port})")


# =============================================================================
# SESSIONS COMMANDS
# =============================================================================
# `openclaw-py sessions` — Manage conversation sessions.

sessions_app = typer.Typer(
    name="sessions",
    help="💬 View and manage conversation sessions.",
)
app.add_typer(sessions_app, name="sessions")


@sessions_app.command("list")
def sessions_list(
    limit: int = typer.Option(20, "--limit", "-n", help="Max sessions to show."),
    search: str = typer.Option(None, "--search", "-s", help="Search sessions by keyword."),
    agent: str = typer.Option(None, "--agent", "-a", help="Filter by agent ID."),
    verbose: bool = typer.Option(False, "--verbose", help="Show full details."),
) -> None:
    """List conversation sessions."""
    from rich.table import Table
    from openclaw.session.manager import SessionManager
    from datetime import datetime, timezone

    mgr = SessionManager()
    result = mgr.list_sessions(
        limit=limit,
        search=search,
        agent_id=agent,
        include_last_message=verbose,
    )

    if result.count == 0:
        console.print("[dim]No sessions found.[/dim]")
        return

    table = Table(title=f"Sessions ({result.count})")
    table.add_column("Key", style="cyan", max_width=40)
    table.add_column("Title", style="white", max_width=30)
    table.add_column("Channel", style="green")
    table.add_column("Messages", justify="right")
    table.add_column("Updated", style="dim")

    if verbose:
        table.add_column("Model", style="yellow")
        table.add_column("Tokens", justify="right", style="dim")

    for row in result.sessions:
        updated = ""
        if row.updated_at:
            dt = datetime.fromtimestamp(row.updated_at / 1000, tz=timezone.utc)
            updated = dt.strftime("%Y-%m-%d %H:%M")

        cols = [
            row.key[:40],
            (row.derived_title or row.display_name or "—")[:30],
            row.channel or "—",
            str(row.message_count),
            updated,
        ]
        if verbose:
            cols.extend([
                row.model or "—",
                str(row.total_tokens),
            ])

        table.add_row(*cols)

    console.print(table)


@sessions_app.command("delete")
def sessions_delete(
    key: str = typer.Argument(..., help="Session key to delete."),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation."),
) -> None:
    """Delete a session and its transcript."""
    from rich.prompt import Confirm
    from openclaw.session.manager import SessionManager

    if not force:
        if not Confirm.ask(f"Delete session [cyan]{key}[/cyan]?", default=False):
            console.print("[dim]Cancelled.[/dim]")
            raise typer.Exit()

    mgr = SessionManager()
    if mgr.delete_session(key):
        console.print(f"[green]✓[/green] Session [cyan]{key}[/cyan] deleted.")
    else:
        console.print(f"[yellow]Session not found: {key}[/yellow]")
        raise typer.Exit(1)


@sessions_app.command("reset")
def sessions_reset(
    key: str = typer.Argument(..., help="Session key to reset."),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation."),
) -> None:
    """Reset a session (clear transcript, keep metadata)."""
    from rich.prompt import Confirm
    from openclaw.session.manager import SessionManager

    if not force:
        if not Confirm.ask(f"Reset session [cyan]{key}[/cyan]? (transcript will be deleted)", default=False):
            console.print("[dim]Cancelled.[/dim]")
            raise typer.Exit()

    mgr = SessionManager()
    if mgr.reset_session(key):
        console.print(f"[green]✓[/green] Session [cyan]{key}[/cyan] reset.")
    else:
        console.print(f"[yellow]Session not found: {key}[/yellow]")
        raise typer.Exit(1)


@sessions_app.command("info")
def sessions_info(
    key: str = typer.Argument(..., help="Session key to inspect."),
) -> None:
    """Show detailed info about a session."""
    from openclaw.session.manager import SessionManager
    from datetime import datetime, timezone

    mgr = SessionManager()
    entry = mgr.load_session(key)

    if not entry:
        console.print(f"[yellow]Session not found: {key}[/yellow]")
        raise typer.Exit(1)

    created = ""
    updated = ""
    if entry.created_at:
        created = datetime.fromtimestamp(entry.created_at / 1000, tz=timezone.utc).isoformat()
    if entry.updated_at:
        updated = datetime.fromtimestamp(entry.updated_at / 1000, tz=timezone.utc).isoformat()

    messages = mgr.load_messages(key)

    console.print(
        Panel(
            f"  Key:       [cyan]{key}[/cyan]\n"
            f"  ID:        [dim]{entry.session_id}[/dim]\n"
            f"  Channel:   {entry.channel or '—'}\n"
            f"  Type:      {entry.chat_type or '—'}\n"
            f"  Name:      {entry.display_name or '—'}\n"
            f"  Model:     {entry.model or '—'}\n"
            f"  Provider:  {entry.model_provider or '—'}\n"
            f"  Created:   {created}\n"
            f"  Updated:   {updated}\n"
            f"  Messages:  {len(messages)}\n"
            f"  Tokens:    {entry.total_tokens} (in: {entry.input_tokens}, out: {entry.output_tokens})",
            title="Session Info",
            border_style="blue",
        )
    )


# =============================================================================
# UPDATE COMMAND
# =============================================================================
# `openclaw-py update` — Self-update mechanism.

@app.command()
def update(
    check_only: bool = typer.Option(
        False,
        "--check",
        help="Only check for updates, don't install.",
    ),
) -> None:
    """
    🔄 Check for and install updates.

    Checks the current installation and updates to the latest version.
    Supports both pip/uv and git-based installations.
    """
    import subprocess
    import shutil
    from pathlib import Path

    from openclaw import __version__

    console.print(
        Panel(
            f"[bold]OpenClaw Update[/bold]\n\n"
            f"  Current version: [cyan]{__version__}[/cyan]",
            title="🔄 Update",
            border_style="blue",
        )
    )

    # Detect installation method
    install_kind = _detect_install_kind()
    console.print(f"  Install method:  [cyan]{install_kind}[/cyan]")

    if check_only:
        if install_kind == "git":
            _check_git_updates()
        elif install_kind in ("pip", "uv"):
            console.print("  [dim]Run without --check to install updates.[/dim]")
        else:
            console.print("  [dim]Unknown install method — manual update required.[/dim]")
        return

    # Perform update
    if install_kind == "git":
        _update_via_git()
    elif install_kind == "uv":
        _update_via_uv()
    elif install_kind == "pip":
        _update_via_pip()
    else:
        console.print("[yellow]Cannot determine install method.[/yellow]")
        console.print("Please update manually:")
        console.print("  [cyan]pip install --upgrade openclaw-py[/cyan]")
        console.print("  or")
        console.print("  [cyan]uv pip install --upgrade openclaw-py[/cyan]")


def _detect_install_kind() -> str:
    """Detect how OpenClaw was installed."""
    import shutil
    from pathlib import Path

    # Check if we're in a git repo
    package_dir = Path(__file__).resolve().parent.parent
    if (package_dir / ".git").exists() or (package_dir.parent / ".git").exists():
        return "git"

    # Check for uv
    if shutil.which("uv"):
        return "uv"

    return "pip"


def _check_git_updates() -> None:
    """Check for git updates."""
    import subprocess

    try:
        result = subprocess.run(
            ["git", "fetch", "--dry-run"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if result.returncode == 0:
            console.print("  [green]✓[/green] Git remote reachable")
        else:
            console.print("  [yellow]⚠[/yellow] Could not reach git remote")
    except Exception:
        console.print("  [yellow]⚠[/yellow] Git not available")


def _update_via_git() -> None:
    """Update via git pull."""
    import subprocess

    console.print("\n[dim]Updating via git...[/dim]")
    try:
        result = subprocess.run(
            ["git", "pull", "--rebase"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode == 0:
            console.print(f"  [green]✓[/green] Git updated")
            if result.stdout.strip():
                console.print(f"  [dim]{result.stdout.strip()}[/dim]")

            # Reinstall dependencies
            console.print("  [dim]Reinstalling dependencies...[/dim]")
            subprocess.run(
                ["pip", "install", "-e", "."],
                capture_output=True,
                timeout=120,
            )
            console.print("  [green]✓[/green] Dependencies updated")
        else:
            console.print(f"  [red]✗[/red] Git pull failed: {result.stderr.strip()}")
    except Exception as e:
        console.print(f"  [red]✗[/red] Update failed: {e}")


def _update_via_uv() -> None:
    """Update via uv."""
    import subprocess

    console.print("\n[dim]Updating via uv...[/dim]")
    try:
        result = subprocess.run(
            ["uv", "pip", "install", "--upgrade", "openclaw-py"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode == 0:
            console.print("  [green]✓[/green] Updated successfully")
        else:
            console.print(f"  [yellow]⚠[/yellow] {result.stderr.strip()}")
    except Exception as e:
        console.print(f"  [red]✗[/red] Update failed: {e}")


def _update_via_pip() -> None:
    """Update via pip."""
    import subprocess

    console.print("\n[dim]Updating via pip...[/dim]")
    try:
        result = subprocess.run(
            ["pip", "install", "--upgrade", "openclaw-py"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode == 0:
            console.print("  [green]✓[/green] Updated successfully")
        else:
            console.print(f"  [yellow]⚠[/yellow] {result.stderr.strip()}")
    except Exception as e:
        console.print(f"  [red]✗[/red] Update failed: {e}")
