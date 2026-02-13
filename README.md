# 🐾 OpenClaw Python

**Self-hosted, local-first personal AI assistant — Python implementation**

A Python replication of [OpenClaw](https://github.com/openclaw/openclaw), providing a personal AI assistant that runs locally on your machine and connects to your favorite messaging platforms.

## Features (Planned)

- 🤖 **AI Agent** — Powered by Claude, GPT-4, Gemini, or local models via Ollama
- 💬 **Multi-Channel** — Telegram, Discord, Slack, Signal, WhatsApp, WebChat
- 🛠️ **System Access** — Shell commands, file read/write, browser automation
- 🧠 **Persistent Memory** — Vector-based semantic search across conversations
- 🔌 **Skills/Plugins** — Extensible with custom skills
- 🔒 **Local-First** — Your data stays on your machine
- 📱 **Native Apps** — Compatible with existing OpenClaw macOS/iOS/Android apps

## Quick Start

```bash
# Clone and enter the project
git clone <this-repo>
cd OpenClaw-Python

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install in development mode
pip install -e ".[dev]"

# Initialize config
openclaw-py config init

# Start the gateway
openclaw-py gateway --verbose
```

## Project Status

🚧 **Under active development** — Currently in Phase 0 (scaffolding).

See [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for the full development roadmap.

## Architecture

```
┌─────────────────────────────────────────────┐
│                  Gateway                      │
│         (FastAPI + WebSocket Server)          │
│                                               │
│  ┌─────────┐  ┌──────────┐  ┌────────────┐  │
│  │  Config  │  │ Sessions │  │   Agent    │  │
│  │(Pydantic)│  │ (JSONL)  │  │ (LiteLLM) │  │
│  └─────────┘  └──────────┘  └────────────┘  │
│                                               │
│  ┌─────────────────────────────────────────┐ │
│  │              Channels                    │ │
│  │  Telegram │ Discord │ Slack │ WhatsApp  │ │
│  └─────────────────────────────────────────┘ │
│                                               │
│  ┌─────────────────────────────────────────┐ │
│  │               Tools                      │ │
│  │  Exec │ Read │ Write │ Browser │ Memory │ │
│  └─────────────────────────────────────────┘ │
└─────────────────────────────────────────────┘
```

## License

MIT — Same as the original OpenClaw project.
